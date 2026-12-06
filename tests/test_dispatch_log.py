"""The guard-action audit log: sanitization, rotation-safe reads, and legacy-row ignoring."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import dispatch_log


def row(ts, agent="leo-cheap", decision="allow", reason="within-ceiling", harness="claude", **extra):
    out = {"v": 3, "ts": ts, "harness": harness, "session": "s", "project": "p",
           "tool": "Agent", "agent": agent, "tier": "cheap", "decision": decision, "reason": reason,
           "requested_model": None, "effective_model": "haiku", "price": None}
    out.update(extra)
    return out


class AuditLog(unittest.TestCase):
    def test_ignores_legacy_completion_and_link_rows(self):
        summary = dispatch_log.summarise([
            row("2026-10-01T10:00:00Z", "leos-agent:leo-cheap", decision="allow"),
            {"v": 3, "ts": "2026-10-01T10:00:10Z", "harness": "claude", "decision": "completed", "agent": "leo-cheap"},
            {"v": 3, "ts": "2026-10-01T10:00:11Z", "harness": "claude", "decision": "executed", "agent": "leo-cheap"},
            {"v": 3, "ts": "2026-10-01T10:00:12Z", "harness": "claude", "decision": "linked", "agent_id": "a1"},
            row("2026-10-01T10:01:00Z", "general-purpose", decision="block", reason="over-ceiling", tier=None,
                requested_model="opus", effective_model="sonnet"),
        ])
        self.assertEqual(summary["records"], 2)
        self.assertEqual(summary["ignored_legacy"], 3)
        self.assertEqual(summary["dispatch_attempts"], 2)
        self.assertEqual(summary["blocked"], 1)
        self.assertEqual(summary["decisions"], {"allow": 1, "block": 1})
        self.assertEqual(summary["tiers"], {"leos-agent:leo-cheap": 1})

    def test_free_text_fields_are_sanitized_and_capped(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LEOS_AGENT_LOCAL_PATH": tmp}):
            huge = "model-" + ("x" * 300) + "\nINJECTED"
            dispatch_log.append({
                "v": 3, "ts": "2026-10-01T10:00:00Z", "harness": "claude",
                "decision": "allow", "reason": "within-ceiling",
                "agent": "agent\nname\r\t" + ("y" * 200),
                "requested_model": huge,
                "effective_model": "eff\nline",
            })
            saved = dispatch_log.read()[0]
            self.assertNotIn("\n", saved["agent"])
            self.assertNotIn("\n", saved["requested_model"])
            self.assertNotIn("\n", saved["effective_model"])
            self.assertLessEqual(len(saved["agent"]), 128)
            self.assertLessEqual(len(saved["requested_model"]), 128)
            summary = dispatch_log.summarise([{"decision": "allow", "agent": "a\nb", "effective_model": "m\nc"}])
            rendered = dispatch_log.render(summary)
            self.assertNotIn("a\nb", rendered)
            self.assertIn("a b @ m c", rendered)

    def test_diagnostic_reasons_and_error_types_never_echo_free_text(self):
        summary = dispatch_log.summarise([
            row("2026-10-01T10:00:00Z", diagnostic="routing-config-invalid"),
            row("2026-10-01T10:00:01Z", diagnostic="PRIVATE /home/leo"),
            {"v": 3, "ts": "2026-10-01T10:00:02Z", "harness": "claude", "decision": "error",
             "reason": "ValueError: PRIVATE /home/leo", "error_type": "not valid PRIVATE"},
            {"v": 3, "ts": "2026-10-01T10:00:03Z", "harness": "claude", "decision": "error",
             "reason": "guard-error", "error_type": "KeyError"},
        ])
        self.assertEqual(summary["diagnostics"], {"other": 1, "routing-config-invalid": 1})
        self.assertEqual(summary["error_types"], {"KeyError": 1, "other": 1})
        text = dispatch_log.render(summary)
        self.assertNotIn("PRIVATE", text + json.dumps(summary))

    def test_read_retries_when_rotation_lands_mid_read(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LEOS_AGENT_LOCAL_PATH": tmp}):
            dispatch_log.append({"v": 3, "decision": "allow", "n": 1})
            current = dispatch_log.path()
            real_identity = dispatch_log._identity
            calls = {"n": 0}

            def flaky_identity(candidate):
                calls["n"] += 1
                if candidate == current and calls["n"] == 2:
                    return (999, 999)
                return real_identity(candidate)

            with mock.patch.object(dispatch_log, "_identity", side_effect=flaky_identity):
                rows = dispatch_log.read()
            self.assertEqual([r["n"] for r in rows], [1])
            self.assertGreaterEqual(calls["n"], 4)


LENS = "leos-agent:leo-lens"


class LensTiers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"LEOS_AGENT_LOCAL_PATH": tmp.name})
        env.start(); self.addCleanup(env.stop)
        import routing_engine
        self.run_tier = routing_engine.run_tier

    def test_the_cheap_family_is_cheap_whether_named_by_alias_or_by_id(self):
        for model in ("haiku", "claude-haiku-5-5", "claude-haiku-4-5-20251001",
                      "us.anthropic.claude-haiku-4-5-20251001-v1:0", "claude-haiku-4-5@20251001"):
            with self.subTest(model=model):
                self.assertEqual(self.run_tier(LENS, "claude", model), "cheap")
                self.assertEqual(self.run_tier("leo-lens", "claude", model), "cheap")
        for model in ("sonnet", "claude-sonnet-5-5", "opus", "claude-opus-5-5[1m]", "inherit", "private-local-model", "", None):
            with self.subTest(model=model):
                self.assertEqual(self.run_tier(LENS, "claude", model), "standard")

    def test_the_configured_cheap_tier_decides_not_a_model_name(self):
        (self.data / "routing.json").write_text(json.dumps({"claude": {"cheap": "sonnet", "standard": "opus"}}))
        self.assertEqual(self.run_tier(LENS, "claude", "claude-sonnet-5-5"), "cheap")
        self.assertEqual(self.run_tier(LENS, "claude", "haiku"), "standard")
        same = {"claude": {"standard": {"model": "haiku", "effort": None}}}
        self.assertEqual(self.run_tier(LENS, "claude", "haiku", same), "standard")
        (self.data / "routing.json").write_text("{not json")
        self.assertEqual(self.run_tier(LENS, "claude", "haiku"), "cheap")

    def test_other_profiles_and_other_harnesses_keep_their_own_tier(self):
        for agent, tier in (("leos-agent:leo-cheap", "cheap"), ("leo-standard", "standard"), ("leo-reviewer", "standard"),
                            ("leo-premium", "premium"), ("general-purpose", None), ("other-plugin:leo-lens", None)):
            with self.subTest(agent=agent):
                self.assertEqual(self.run_tier(agent, "claude", "haiku"), tier)
                self.assertEqual(self.run_tier(agent, "claude", "opus"), tier)
        for harness, model in (("codex", "gpt-6-luna"), ("opencode", "anthropic/claude-haiku-4-5"),
                               ("cursor", "claude-haiku-4-5"), ("hermes", "haiku"), ("pi", "haiku")):
            with self.subTest(harness=harness):
                self.assertEqual(self.run_tier("leo-lens", harness, model), "standard")
