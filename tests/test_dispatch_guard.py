#!/usr/bin/env python3
"""Behavioral and security properties for the dispatch guard."""
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
CLAUDE_SUBAGENT_SETTINGS = ("CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dispatch_event(agent="general-purpose", prompt="do a thing", model=None, tool="Agent", **extra):
    args = {"prompt": prompt}
    if agent is not None:
        args["subagent_type"] = agent
    if model:
        args["model"] = model
    args.update(extra)
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": args}


class GuardCase(unittest.TestCase):
    def setUp(self):
        self.guard = load("dispatch_guard_test", "dispatch_guard.py")
        self.log = load("dispatch_log_test", "dispatch_log.py")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()

    def env(self, **extra):
        base = {k: v for k, v in os.environ.items() if k not in CLAUDE_SUBAGENT_SETTINGS}
        base.update({"LEOS_AGENT_LOCAL_PATH": str(self.data)}, **extra)
        return mock.patch.dict(os.environ, base, clear=True)

    def write_routing(self, payload):
        (self.data / "routing.json").write_text(json.dumps(payload), encoding="utf-8")

    def run_cli(self, event, **envvars):
        raw = event if isinstance(event, (bytes, str)) else json.dumps(event)
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        out, err = io.StringIO(), io.StringIO()
        stdin = io.TextIOWrapper(io.BytesIO(raw))
        with self.env(**envvars), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            code = self.guard.main([])
        return code, out.getvalue(), err.getvalue()

    def with_parent(self, event, model="claude-opus-5-5"):
        transcript = Path(self.tmp.name) / "parent.jsonl"
        transcript.write_text(json.dumps({"type": "assistant", "message": {"model": model}}) + "\n", encoding="utf-8")
        return dict(event, transcript_path=str(transcript))

    def log_lines(self):
        path = self.data / "dispatch.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class TestShape(GuardCase):
    def test_ordinary_tools_are_not_dispatches(self):
        for tool, args in (
            ("Read", {"file_path": "/tmp/x"}),
            ("Bash", {"command": "ls", "description": "list"}),
            ("Grep", {"pattern": "foo", "path": "."}),
            ("Edit", {"file_path": "a.py", "old_string": "x", "new_string": "y"}),
        ):
            with self.subTest(tool=tool):
                self.assertIsNone(self.guard.normalize({"tool_name": tool, "tool_input": args}))

    def test_a_prompt_without_an_agent_is_not_a_dispatch_for_non_dispatch_tools(self):
        event = {"tool_name": "spawn_task", "tool_input": {
            "prompt": "Fix the stale badge", "title": "Fix badge", "tldr": "noticed in passing"}}
        self.assertIsNone(self.guard.normalize(event))

    def test_claude_agent_without_subagent_type_still_normalizes(self):
        for tool in ("Agent", "Task"):
            with self.subTest(tool=tool):
                dispatch = self.guard.normalize({"tool_name": tool, "tool_input": {"prompt": "Investigate"}})
                self.assertIsNotNone(dispatch)
                self.assertEqual((dispatch.tool, dispatch.agent), (tool, tool))

    def test_harness_does_not_misclassify_codex_or_cursor_cwd_without_transcript_path(self):
        with self.env():
            self.assertEqual(self.guard.harness({"cwd": "/Users/leo/workspace/codex/app"}), "claude")
            self.assertEqual(self.guard.harness({"cwd": "/Users/leo/workspace/cursor/plugin"}), "claude")
            self.assertEqual(self.guard.harness({"transcript_path": "/Users/leo/.codex/sessions/r.jsonl"}), "codex")

    def test_a_garbage_model_does_not_count_as_naming_one(self):
        for junk in ([], {}, 0, None, "   "):
            with self.subTest(junk=repr(junk)):
                event = {"tool_name": None, "tool_input": {"agent": "a", "prompt": "p", "model": junk}}
                dispatch = self.guard.normalize(event)
                self.assertIsNotNone(dispatch)
                self.assertIsNone(dispatch.model)

    def test_mcp_tools_are_never_guarded(self):
        self.assertIsNone(self.guard.normalize(dispatch_event(tool="mcp__vendor__spawn_agent")))

    def test_every_key_alias_normalizes_the_same(self):
        for agent_key in self.guard.AGENT_KEYS:
            for prompt_key in self.guard.PROMPT_KEYS:
                with self.subTest(agent=agent_key, prompt=prompt_key):
                    event = {"tool_name": "Agent", "tool_input": {agent_key: "explorer", prompt_key: "go"}}
                    dispatch = self.guard.normalize(event)
                    self.assertIsNotNone(dispatch)
                    self.assertEqual(dispatch.agent, "explorer")

    def test_every_envelope_alias_resolves(self):
        for envelope in self.guard.INPUT_KEYS:
            with self.subTest(envelope=envelope):
                event = {"tool_name": "Agent", envelope: {"agent": "x", "brief": "y"}}
                self.assertIsNotNone(self.guard.normalize(event))

    def test_malformed_envelopes_never_raise(self):
        for event in ({}, None, [], "string", 7, {"tool_name": "Agent"}, {"tool_name": "Agent", "tool_input": []}):
            with self.subTest(event=repr(event)[:40]):
                self.assertIsNone(self.guard.normalize(event))


class TestProtocol(GuardCase):
    def test_codex_block_exits_2_with_the_reason_on_stderr(self):
        event = {"tool_name": "spawn_agent", "tool_input": {"message": "Investigate"}, "model": "gpt-6-astra"}
        code, out, err = self.run_cli(event, LEOS_AGENT_HARNESS="codex")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("BLOCKED", err)

    def test_claude_correction_does_not_grant_permission(self):
        code, out, err = self.run_cli(self.with_parent(dispatch_event(model="opus"), "claude-sonnet-5-5"))
        self.assertEqual((code, err), (0, ""))
        response = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(response["updatedInput"]["model"], "sonnet")
        self.assertNotIn("permissionDecision", response)

    def test_a_reviewers_lens_is_priced_against_the_reviewer_not_the_root(self):
        root = Path(self.tmp.name) / "root.jsonl"
        root.write_text(json.dumps({"type": "assistant", "message": {"model": "claude-opus-5-5"}}) + "\n", encoding="utf-8")
        reviewer = Path(self.tmp.name) / "root" / "subagents" / "agent-rev1.jsonl"
        reviewer.parent.mkdir(parents=True)
        reviewer.write_text(json.dumps({"type": "assistant", "message": {"model": "claude-sonnet-5-5"}}) + "\n",
                            encoding="utf-8")

        def lens(model=None):
            event = dispatch_event(agent="leos-agent:leo-lens", prompt="Lens: the auth paths at SHA", model=model)
            return dict(event, transcript_path=str(root), agent_id="rev1", session_id="s")

        self.assertEqual(self.run_cli(lens("haiku")), (0, "", ""))
        self.assertEqual(self.run_cli(lens(None)), (0, "", ""))
        code, out, err = self.run_cli(lens("opus"))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["updatedInput"]["model"], "sonnet")
        rows = self.log_lines()
        self.assertEqual([(r["agent"], r["decision"]) for r in rows],
                         [("leos-agent:leo-lens", "allow"), ("leos-agent:leo-lens", "allow"),
                          ("leos-agent:leo-lens", "correct")])

    def test_a_compliant_dispatch_exits_0(self):
        code, _out, err = self.run_cli(dispatch_event(agent="leo-runner"))
        self.assertEqual((code, err), (0, ""))

    def test_unreadable_stdin_fails_open(self):
        for raw in (b"", b"   ", b"not json at all", b"\xff\xfe\x00garbage", b'"a string"', b"[1,2,3]"):
            with self.subTest(raw=raw[:12]):
                code, _out, _err = self.run_cli(raw)
                self.assertEqual(code, 0)

    def test_off_disables_the_guard_entirely(self):
        code, _out, _err = self.run_cli(dispatch_event(), LEOS_AGENT_DISPATCH_GUARD="off")
        self.assertEqual(code, 0)
        self.assertEqual(self.log_lines(), [])

    def test_warn_records_the_block_without_blocking(self):
        code, _out, err = self.run_cli(self.with_parent(dispatch_event(model="opus"), "claude-sonnet-5-5"),
                                       LEOS_AGENT_DISPATCH_GUARD="warn")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([r["decision"] for r in self.log_lines()], ["warn"])

    def test_a_log_failure_never_changes_the_decision(self):
        with self.env(), mock.patch.object(self.guard, "_log", side_effect=lambda entry: None):
            result = self.guard.process(self.with_parent(dispatch_event(model="opus"), "claude-sonnet-5-5"), "claude")
        self.assertEqual(result["action"], "correct")


class TestLog(GuardCase):
    def test_records_round_trip(self):
        with self.env():
            self.log.append({"v": 3, "decision": "allow"})
            self.log.append({"v": 3, "decision": "block"})
            self.assertEqual([r["decision"] for r in self.log.read()], ["allow", "block"])

    def test_prompt_text_never_reaches_disk(self):
        secret = "CLIENT_SECRET_MARKER_do_not_log"
        code, _out, _err = self.run_cli(dispatch_event(prompt="Investigate %s in prod" % secret))
        self.assertEqual(code, 0)
        raw = (self.data / "dispatch.jsonl").read_bytes()
        self.assertNotIn(secret.encode(), raw)
        self.assertNotIn(b"prompt_text", raw)

    def test_a_spawn_mod_failure_is_an_error_row_with_a_name_shaped_type_only(self):
        for given, kept in (("SyntaxError", "SyntaxError"), ("Error: /Users/me/secret", "other"), (None, "other")):
            with self.subTest(given=given), self.env():
                (self.data / "dispatch.jsonl").unlink(missing_ok=True)
                with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b""))):
                    argv = ["--spawn-mod-failed"] + ([given] if given else [])
                    self.assertEqual(self.guard.main(argv), 0)
                row, = self.log_lines()
                self.assertEqual((row["decision"], row["reason"], row["harness"], row["error_type"]),
                                 ("error", "spawn-mod-failed", "claude", kept))

    def test_the_working_directory_is_hashed_not_stored(self):
        cwd = "/Users/someone/clients/acme-secret-project"
        self.run_cli(dict(dispatch_event(), cwd=cwd))
        raw = (self.data / "dispatch.jsonl").read_bytes()
        self.assertNotIn(b"acme-secret-project", raw)

    def test_the_log_is_not_world_readable(self):
        with self.env():
            self.log.append({"v": 3, "decision": "allow"})
        mode = stat.S_IMODE(os.stat(self.data / "dispatch.jsonl").st_mode)
        self.assertEqual(mode & 0o077, 0, "log is readable beyond its owner (%o)" % mode)

    def test_rotation_bounds_the_file(self):
        with self.env(), mock.patch.object(self.log, "MAX_BYTES", 400):
            for n in range(40):
                self.log.append({"v": 3, "decision": "allow", "n": n, "pad": "x" * 40})
            self.assertTrue((self.data / "dispatch.jsonl.1").is_file())
            self.assertLess((self.data / "dispatch.jsonl").stat().st_size, 4000)
            self.assertTrue(self.log.read())

    def test_a_truncated_final_line_does_not_break_reading(self):
        with self.env():
            self.log.append({"v": 3, "decision": "allow"})
            with open(self.data / "dispatch.jsonl", "a") as fh:
                fh.write('{"v": 3, "decision": "blo')
            rows = self.log.read()
        self.assertEqual([r["decision"] for r in rows], ["allow"])

    def test_concurrent_appends_do_not_interleave(self):
        def writer(n):
            with self.env():
                self.log.append({"v": 3, "decision": "allow", "n": n, "pad": "y" * 200})

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        with self.env():
            rows = self.log.read()
        self.assertEqual(len(rows), 12)
        self.assertEqual(sorted(r["n"] for r in rows), list(range(12)))


class TestLensTier(GuardCase):
    def lens(self, model=None, parent="claude-sonnet-5-5"):
        event = dispatch_event(agent="leos-agent:leo-lens", prompt="Lens: the auth paths at SHA", model=model)
        return dict(event, parent_model=parent, session_id="s")

    def logged(self):
        return [(r["harness"], r["decision"], r["effective_model"], r["tier"]) for r in self.log_lines()]

    def test_on_claude_the_call_and_the_cap_decide_it(self):
        with self.env():
            for model in ("haiku", "sonnet", "opus", None):
                self.guard.process(self.lens(model), "claude")
            self.guard.process(self.lens("sonnet", parent="claude-haiku-5-5"), "claude")
        self.assertEqual(self.logged(), [
            ("claude", "allow", "haiku", "cheap"), ("claude", "allow", "sonnet", "standard"),
            ("claude", "correct", "claude-sonnet-5-5", "standard"),
            ("claude", "allow", "claude-sonnet-5-5", "standard"),
            ("claude", "correct", "claude-haiku-5-5", "cheap")])

    def test_the_configured_cheap_tier_is_the_one_compared(self):
        self.write_routing({"claude": {"cheap": "sonnet", "standard": "opus"}})
        with self.env():
            self.guard.process(self.lens("sonnet"), "claude")
            self.guard.process(self.lens("haiku"), "claude")
        self.assertEqual([r["tier"] for r in self.log_lines()], ["cheap", "standard"])

    def test_a_warning_corrects_nothing_so_the_call_decides_it(self):
        with self.env(LEOS_AGENT_DISPATCH_GUARD="warn"):
            self.guard.process(self.lens("sonnet", parent="claude-haiku-5-5"), "claude")
            self.guard.process(self.lens(None, parent="claude-haiku-5-5"), "claude")
        self.assertEqual([(r["decision"], r.get("proposed_action"), r["tier"]) for r in self.log_lines()],
                         [("warn", "correct", "standard"), ("allow", None, "cheap")])

    def test_a_forced_setting_decides_it_whatever_the_call_names(self):
        with self.env(CLAUDE_CODE_SUBAGENT_MODEL_FORCE="1", CLAUDE_CODE_SUBAGENT_MODEL="claude-haiku-5-5"):
            self.guard.process(self.lens("sonnet"), "claude")
        with self.env(LEOS_AGENT_DISPATCH_GUARD="warn", CLAUDE_CODE_SUBAGENT_MODEL_FORCE="1",
                      CLAUDE_CODE_SUBAGENT_MODEL="claude-sonnet-5-5"):
            self.guard.process(self.lens("haiku", parent="claude-haiku-5-5"), "claude")
        self.assertEqual([(r["decision"], r["reason"], r["tier"]) for r in self.log_lines()],
                         [("allow", "forced-model-setting", "cheap"), ("warn", "forced-model-over-ceiling", "standard")])


class TestReport(GuardCase):
    def test_an_unreadable_log_is_an_error_to_callers_and_an_exit_only_in_the_cli(self):
        import contextlib
        with self.env():
            os.makedirs(self.log.path())
            with self.assertRaises(OSError):
                self.log.read()
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    self.log.main(["report"])

    def test_guard_errors_are_distinct_from_allows(self):
        with self.env():
            self.log.append({"v": 3, "decision": "error", "reason": "boom"})
            self.log.append({"v": 3, "decision": "allow"})
            summary = self.log.summarise(self.log.read())
        self.assertEqual(summary["errors"], 1)
        self.assertIn("guard error", self.log.render(summary))


if __name__ == "__main__":
    unittest.main()
