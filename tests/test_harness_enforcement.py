"""Dispatch enforcement as each host actually delivers it."""
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import pricing  # noqa: E402
import routing  # noqa: E402
import routing_engine as engine  # noqa: E402

CONFIG_ENV = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME", "PI_CODING_AGENT_DIR",
              "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG", "XDG_CONFIG_HOME")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Sandboxed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "local"
        self.data.mkdir()
        env = {"HOME": str(self.home), "LEOS_AGENT_LOCAL_PATH": str(self.data),
               "LEOS_AGENT_PRICE_REFRESH": "off", "LEOS_AGENT_DISPATCH_GUARD": "on"}
        env.update({name: str(self.home / name.lower()) for name in CONFIG_ENV})
        self.env = env
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("LEOS_AGENT_HARNESS", "CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE"):
            os.environ.pop(name, None)
        self.guard = load("dispatch_guard_enforcement", "scripts/dispatch_guard.py")
        self.catalog = json.loads(pricing.BUNDLED.read_text())

    def rows(self):
        path = self.data / "dispatch.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def write_routing(self, text):
        (self.data / "routing.json").write_text(text, encoding="utf-8")

    def run_guard(self, event, harness):
        out, err = io.StringIO(), io.StringIO()
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode()))
        with mock.patch.dict(os.environ, {"LEOS_AGENT_HARNESS": harness}), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            code = self.guard.main([])
        return code, out.getvalue(), err.getvalue()


def codex_matches(pattern, name):
    if pattern in ("", "*"):
        return True
    if re.fullmatch(r"[A-Za-z0-9_|]+", pattern):
        return name in pattern.split("|")
    return re.search(pattern, name) is not None


class CodexHookNames(Sandboxed):
    V2 = "collaborationspawn_agent"

    def manifest(self):
        return json.loads((ROOT / "hooks" / "hooks-codex.json").read_text())["hooks"]

    def test_the_manifest_routes_every_spawn_name_and_nothing_else_to_the_guard(self):
        (entry,) = self.manifest()["PreToolUse"]
        for name in ("spawn_agent", self.V2):
            with self.subTest(name=name):
                self.assertTrue(codex_matches(entry["matcher"], name))
        for name in ("Agent", "collaborationsend_message", "collaborationwait_agent", "mcp__vendor__spawn_agent", "spawn_agents"):
            with self.subTest(name=name):
                self.assertFalse(codex_matches(entry["matcher"], name))
        self.assertNotIn("SubagentStop", self.manifest())

    def test_every_name_the_manifest_routes_is_one_the_guard_enforces(self):
        (entry,) = self.manifest()["PreToolUse"]
        for name in ("spawn_agent", self.V2):
            self.assertTrue(codex_matches(entry["matcher"], name))
            with self.subTest(name=name):
                result = engine.route("codex", name, {"task_name": "t", "message": "x"}, "gpt-6-astra",
                                      config={}, catalog=self.catalog)
                self.assertNotEqual(result["reason"], "not-a-dispatch")

    def test_pre_compact_fires_for_both_triggers_and_only_on_codex(self):
        (entry,) = self.manifest()["PreCompact"]
        for trigger in ("manual", "auto"):
            with self.subTest(trigger=trigger):
                self.assertTrue(codex_matches(entry["matcher"], trigger))
        (hook,) = entry["hooks"]
        self.assertIn("scripts/compact_nudge.py", hook["command"])
        claude = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
        self.assertNotIn("PreCompact", claude)

    def test_session_start_covers_every_source_codex_sends(self):
        (entry,) = self.manifest()["SessionStart"]
        for source in ("startup", "resume", "clear", "compact", "fork"):
            with self.subTest(source=source):
                self.assertTrue(codex_matches(entry["matcher"], source))

    def test_a_v2_spawn_without_a_model_is_blocked(self):
        event = {"hook_event_name": "PreToolUse", "tool_name": self.V2, "model": "gpt-6-astra",
                 "tool_input": {"task_name": "audit", "message": "encrypted", "fork_turns": "none"}}
        code, out, err = self.run_guard(event, "codex")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("BLOCKED", err)
        self.assertEqual(self.rows()[-1]["decision"], "block")

    def test_a_v2_tier_spawn_reads_agent_type_model_and_effort(self):
        self.write_routing(json.dumps({"codex": {"cheap": {"model": "gpt-6-luna", "effort": "low"}}}))
        args = {"task_name": "scan", "message": "opaque", "fork_turns": "none", "agent_type": "leo-cheap",
                "model": "gpt-6-luna"}
        event = {"hook_event_name": "PreToolUse", "tool_name": self.V2, "model": "gpt-6-astra", "tool_input": args}
        code, _out, err = self.run_guard(event, "codex")
        self.assertEqual(code, 2)
        self.assertIn("reasoning_effort='low'", err)
        code, _out, err = self.run_guard(dict(event, tool_input=dict(args, reasoning_effort="low")), "codex")
        self.assertEqual((code, err), (0, ""))
        row = self.rows()[-1]
        self.assertEqual((row["tool"], row["agent"], row["tier"]), (self.V2, "leo-cheap", "cheap"))


class InvalidRoutingConfig(Sandboxed):
    TYPO = json.dumps({"claude": {"standrad": "sonnet"}, "codex": {"cheap": "gpt-6-luna-custom"}})

    def test_a_typo_still_routes_with_defaults_and_names_the_cause(self):
        self.write_routing(self.TYPO)
        event = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "parent_model": "sonnet",
                 "tool_input": {"subagent_type": "general-purpose", "model": "opus", "prompt": "Investigate"}}
        code, out, _err = self.run_guard(event, "claude")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["updatedInput"]["model"], "sonnet")
        row = self.rows()[-1]
        self.assertEqual((row["decision"], row["diagnostic"]), ("correct", "routing-config-invalid"))

    def test_sections_that_still_validate_are_kept(self):
        self.write_routing(self.TYPO)
        result = engine.route("codex", "spawn_agent", {"agent_type": "leo-cheap", "message": "x"}, "gpt-6-astra",
                              catalog=self.catalog)
        self.assertEqual((result["action"], result["diagnostic"]), ("block", "routing-config-invalid"))
        self.assertIn("gpt-6-luna-custom", result["retry"])

    def test_unparseable_json_routes_with_defaults(self):
        self.write_routing("{not json")
        result = engine.route("claude", "Agent", {"subagent_type": "leo-cheap", "model": "opus", "prompt": "x"}, "opus",
                              catalog=self.catalog)
        self.assertEqual((result["updated_input"]["model"], result["diagnostic"]), ("haiku", "routing-config-invalid"))

    def test_a_valid_config_carries_no_diagnostic(self):
        self.write_routing(json.dumps({"claude": {"cheap": "haiku"}}))
        event = {"hook_event_name": "PreToolUse", "tool_name": "Agent", "parent_model": "opus",
                 "tool_input": {"subagent_type": "leo-cheap", "prompt": "Investigate"}}
        self.run_guard(event, "claude")
        self.assertNotIn("diagnostic", self.rows()[-1])

    def test_the_policy_is_still_emitted_and_the_cause_logged(self):
        self.write_routing(self.TYPO)
        env = dict(os.environ, LEOS_AGENT_ROOT=str(ROOT))
        kept = routing.validate({"codex": json.loads(self.TYPO)["codex"]})
        for harness, config in (("claude", {}), ("codex", kept)):
            with self.subTest(harness=harness):
                result = subprocess.run([sys.executable, str(ROOT / "scripts" / "emit_payload.py")], input="",
                                        capture_output=True, text=True, env=dict(env, LEOS_AGENT_HARNESS=harness))
                self.assertEqual(result.returncode, 0)
                self.assertIn(routing.stanza(harness, config), result.stdout)
        log = (self.data / "emit-payload.log").read_text(encoding="utf-8")
        self.assertIn("routing-config-invalid", log)


class OpenCodeCorrectionRow(Sandboxed):
    PROFILES = {"leo-standard": {"model": "openai/gpt-5.6-luna"}}

    def event(self):
        return {"tool_name": "task", "parent_model": "openai/gpt-5.6-sol", "session_id": "s", "call_id": "c",
                "tool_input": {"subagent_type": "general", "prompt": "Investigate", "description": "d"},
                "native_profiles": self.PROFILES}

    def test_the_row_names_the_agent_that_runs(self):
        result = self.guard.process(self.event(), "opencode")
        self.assertEqual(result["action"], "correct")
        row = self.rows()[-1]
        self.assertEqual((row["agent"], row["tier"]), (result["updated_input"]["subagent_type"], "standard"))

    def test_warn_mode_keeps_the_requested_agent(self):
        with mock.patch.dict(os.environ, {"LEOS_AGENT_DISPATCH_GUARD": "warn"}):
            self.guard.process(self.event(), "opencode")
        row = self.rows()[-1]
        self.assertEqual((row["decision"], row["agent"], row["tier"]), ("warn", "general", None))


if __name__ == "__main__":
    unittest.main()
