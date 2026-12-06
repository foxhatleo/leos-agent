#!/usr/bin/env python3
"""The Claude dispatch guard as Claude Code drives it."""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pricing  # noqa: E402
import routing_engine  # noqa: E402
import session_models  # noqa: E402
from test_dispatch_guard import GuardCase, dispatch_event  # noqa: E402

CLAUDE_TOOLS = (
    "Agent", "Task", "TaskCreate", "TaskGet", "TaskList", "TaskUpdate", "TaskStop", "TaskOutput",
    "TodoWrite", "SendMessage", "ListAgents", "SubagentHandback", "Workflow", "Bash", "Read", "Skill",
    "ToolSearch", "EnterWorktree", "mcp__claude-code-remote__create_session",
    "mcp__ccd_session__spawn_task", "mcp__vendor__delegate_task", "mcp__vendor__dispatch_agent",
)
_EXACT = re.compile(r"[A-Za-z0-9_\- ,|]*")


def claude_matches(matcher, tool):
    if matcher in ("", "*"):
        return True
    if _EXACT.fullmatch(matcher):
        return tool in {part.strip() for part in re.split(r"[|,]", matcher)}
    return re.search(matcher, tool) is not None


class ClaudeCase(GuardCase):
    def env(self, **extra):
        home = Path(self.tmp.name) / "home"
        base = {k: v for k, v in os.environ.items()
                if k not in ("CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE",
                             "LEOS_AGENT_DISPATCH_GUARD", "LEOS_AGENT_HARNESS", "CLAUDE_CONFIG_DIR", "CODEX_HOME",
                             "HERMES_HOME", "PI_CODING_AGENT_DIR", "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG",
                             "XDG_CONFIG_HOME")}
        base.update({"HOME": str(home), "LEOS_AGENT_LOCAL_PATH": str(self.data), "LEOS_AGENT_PRICE_REFRESH": "off"})
        base.update(extra)
        return mock.patch.dict(os.environ, base, clear=True)


class TestMatcher(unittest.TestCase):
    def matchers(self):
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        return [entry["matcher"] for entry in hooks
                if any("dispatch_guard.py" in hook.get("command", "") for hook in entry.get("hooks", []))]

    def test_the_guard_wakes_only_for_the_dispatch_tool(self):
        matched = {tool for tool in CLAUDE_TOOLS for matcher in self.matchers() if claude_matches(matcher, tool)}
        self.assertEqual(matched, {"Agent", "Task"})

    def test_every_tool_the_engine_routes_reaches_the_guard(self):
        for tool in routing_engine.CAPABILITIES["claude"]["tools"]:
            with self.subTest(tool=tool):
                self.assertTrue(any(claude_matches(m, tool) for m in self.matchers()))


class TestToolCheckOrder(ClaudeCase):
    def test_a_non_dispatch_tool_never_reads_the_transcript(self):
        for tool, args in (("TaskCreate", {"subject": "x", "description": "y"}),
                           ("mcp__vendor__spawn_agent", {"subagent_type": "a", "prompt": "b"}),
                           ("SubagentHandback", {"message": "done", "agent": "x"})):
            with self.subTest(tool=tool), self.env(), \
                    mock.patch.object(session_models, "transcript_model", side_effect=AssertionError("read")):
                result = self.guard.process(self.with_parent({"tool_name": tool, "tool_input": args}), "claude")
                self.assertEqual(result["reason"], "not-a-dispatch")
        self.assertEqual(self.log_lines(), [])


class TestGuardMode(ClaudeCase):
    def test_common_falsy_spellings_turn_the_guard_off(self):
        for value in ("off", "0", "false", "False", "no", "disabled", " OFF "):
            with self.subTest(value=value):
                code, out, err = self.run_cli(self.with_parent(dispatch_event(model="opus"), "claude-sonnet-5-5"),
                                              LEOS_AGENT_DISPATCH_GUARD=value)
                self.assertEqual((code, out, err), (0, "", ""))
        self.assertEqual(self.log_lines(), [])

    def test_truthy_spellings_keep_it_on_without_a_diagnostic(self):
        for value in ("on", "1", "true", "yes", "enabled", ""):
            with self.subTest(value=value):
                _code, out, _err = self.run_cli(self.with_parent(dispatch_event(model="opus"), "claude-sonnet-5-5"),
                                                LEOS_AGENT_DISPATCH_GUARD=value)
                self.assertIn("updatedInput", out)
        self.assertFalse([row for row in self.log_lines() if "diagnostic" in row])

    def test_an_unknown_value_keeps_the_guard_on_and_says_so(self):
        _code, out, _err = self.run_cli(self.with_parent(dispatch_event(model="opus"), "claude-sonnet-5-5"),
                                        LEOS_AGENT_DISPATCH_GUARD="strict")
        self.assertIn("updatedInput", out)
        self.assertEqual(self.log_lines()[-1]["diagnostic"], "unrecognized-guard-mode")


class TestForks(ClaudeCase):
    def test_a_fork_is_left_alone_and_logged_on_the_parent(self):
        code, out, err = self.run_cli(self.with_parent(dispatch_event(agent="fork"), "claude-opus-5-5"))
        self.assertEqual((code, out, err), (0, "", ""))
        row = self.log_lines()[-1]
        self.assertEqual((row["decision"], row["reason"], row["effective_model"]),
                         ("allow", "fork-inherits-parent", "claude-opus-5-5"))


class TestForcedModel(ClaudeCase):
    def forced(self, event, force="1", **env):
        with self.env(CLAUDE_CODE_SUBAGENT_MODEL_FORCE=force, **env):
            return self.guard.process(event, "claude")

    def test_a_forced_setting_never_logs_a_non_dispatch(self):
        for tool, args in (("TaskCreate", {"subject": "x", "description": "y"}),
                           ("mcp__vendor__spawn", {"subagent_type": "a", "prompt": "b"}),
                           ("Agent", "not an object")):
            with self.subTest(tool=tool):
                self.assertEqual(self.forced(self.with_parent({"tool_name": tool, "tool_input": args}))["reason"],
                                 "not-a-dispatch")
        self.assertEqual(self.log_lines(), [])

    def test_force_is_read_the_way_claude_reads_a_boolean(self):
        event = self.with_parent(dispatch_event(), "claude-opus-5-5")
        for value in ("1", "true", "TRUE", " yes ", "On"):
            with self.subTest(value=value):
                result = self.forced(event, value, CLAUDE_CODE_SUBAGENT_MODEL="haiku")
                self.assertEqual((result["action"], result["reason"]), ("allow", "forced-model-setting"))
        for value in ("0", "false", "off", "", "2", "enabled"):
            with self.subTest(value=value):
                result = self.forced(event, value, CLAUDE_CODE_SUBAGENT_MODEL="haiku")
                self.assertEqual((result["action"], result["reason"]), ("allow", "subagent-model-setting"))

    def test_forced_models_are_checked_against_the_parent(self):
        event = self.with_parent(dispatch_event(), "claude-sonnet-5-5")
        self.assertEqual(self.forced(event, CLAUDE_CODE_SUBAGENT_MODEL="haiku")["reason"], "forced-model-setting")
        over = self.forced(event, CLAUDE_CODE_SUBAGENT_MODEL="opus")
        self.assertEqual((over["action"], over["reason"]), ("block", "forced-model-over-ceiling"))

    def test_a_fork_stays_on_the_parent_whatever_is_forced(self):
        result = self.forced(self.with_parent(dispatch_event(agent="fork"), "claude-sonnet-5-5"),
                             CLAUDE_CODE_SUBAGENT_MODEL="opus")
        self.assertEqual((result["action"], result["reason"]), ("allow", "fork-inherits-parent"))


class TestSubagentModelSetting(ClaudeCase):
    def hook(self, event, **env):
        before = len(self.log_lines())
        code, out, _err = self.run_cli(event, **env)
        sent = json.loads(out)["hookSpecificOutput"]["updatedInput"].get("model") if out else None
        rows = self.log_lines()
        self.assertEqual(len(rows), before + 1)
        return code, sent, rows[-1]

    def test_an_unforced_setting_runs_unpinned_agents(self):
        for agent in ("general-purpose", "claude", None):
            with self.subTest(agent=agent):
                event = dispatch_event(agent=agent)
                code, sent, row = self.hook(self.with_parent(event, "claude-opus-5-5"), CLAUDE_CODE_SUBAGENT_MODEL="haiku")
                self.assertEqual((code, sent), (0, None))
                self.assertEqual((row["decision"], row["reason"], row["effective_model"]),
                                 ("allow", "subagent-model-setting", "haiku"))

    def test_definitions_outrank_an_unforced_setting(self):
        for agent in ("Explore", "Plan", "leos-agent:leo-cheap", "leos-agent:leo-standard"):
            with self.subTest(agent=agent):
                _code, model, row = self.hook(self.with_parent(dispatch_event(agent=agent), "claude-opus-5-5"),
                                              CLAUDE_CODE_SUBAGENT_MODEL="opus")
                self.assertIsNone(model)
                self.assertIn(row["reason"], ("inherits-parent", "within-ceiling"))

    def test_a_call_model_outranks_an_unforced_setting(self):
        _code, model, row = self.hook(self.with_parent(dispatch_event(model="haiku"), "claude-opus-5-5"),
                                      CLAUDE_CODE_SUBAGENT_MODEL="opus")
        self.assertEqual((model, row["reason"], row["effective_model"]), (None, "within-ceiling", "haiku"))

    def test_an_unforced_setting_over_the_parent_is_capped_at_the_parent(self):
        for parent, alias in (("claude-sonnet-5-5", "sonnet"), ("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "sonnet"),
                              ("claude-haiku-4-5@20251001", "haiku")):
            with self.subTest(parent=parent):
                code, model, row = self.hook(self.with_parent(dispatch_event(), parent), CLAUDE_CODE_SUBAGENT_MODEL="opus")
                self.assertEqual((code, model), (0, alias))
                self.assertEqual((row["decision"], row["reason"], row["effective_model"]),
                                 ("correct", "over-ceiling", parent))

    def test_the_setting_is_read_the_way_claude_reads_it(self):
        event = self.with_parent(dispatch_event(), "claude-opus-5-5")
        _code, model, row = self.hook(event, CLAUDE_CODE_SUBAGENT_MODEL="  haiku \n")
        self.assertEqual((model, row["reason"], row["effective_model"]), (None, "subagent-model-setting", "haiku"))
        for value in ("", "   ", "inherit", " inherit "):
            with self.subTest(value=value):
                _code, model, row = self.hook(event, CLAUDE_CODE_SUBAGENT_MODEL=value)
                self.assertEqual((model, row["reason"]), (None, "inherits-parent"))

    def test_an_unknown_parent_still_runs_on_the_setting(self):
        _code, model, row = self.hook(dispatch_event(), CLAUDE_CODE_SUBAGENT_MODEL="haiku")
        self.assertEqual((model, row["reason"], row["effective_model"], row["price"]),
                         (None, "subagent-model-setting", "haiku", None))

    def test_force_still_overrides_every_source(self):
        for agent in ("general-purpose", "Explore", "leos-agent:leo-cheap"):
            with self.subTest(agent=agent):
                code, model, row = self.hook(self.with_parent(dispatch_event(agent=agent), "claude-opus-5-5"),
                                             CLAUDE_CODE_SUBAGENT_MODEL="haiku", CLAUDE_CODE_SUBAGENT_MODEL_FORCE="1")
                self.assertEqual((code, model, row["reason"], row["effective_model"]),
                                 (0, None, "forced-model-setting", "haiku"))
        code, _model, row = self.hook(self.with_parent(dispatch_event(), "claude-sonnet-5-5"),
                                      CLAUDE_CODE_SUBAGENT_MODEL="opus", CLAUDE_CODE_SUBAGENT_MODEL_FORCE="1")
        self.assertEqual((code, row["reason"]), (2, "forced-model-over-ceiling"))


class TestLensUnderAnAliaslessParent(ClaudeCase):
    def setUp(self):
        super().setUp()
        catalog = json.loads(pricing.BUNDLED.read_text(encoding="utf-8"))
        priced = pricing.snapshot({"data": catalog["models"] + [
            {"id": "anthropic/claude-mythos-preview", "pricing": {"prompt": "0.000001", "completion": "0.000005"}}]})
        (self.data / "model-prices.json").write_text(json.dumps(priced), encoding="utf-8")

    def lens(self, model=None, parent="claude-mythos-preview"):
        return self.with_parent(dispatch_event(agent="leos-agent:leo-lens", prompt="Lens: the auth paths", model=model),
                                parent)

    def test_an_over_ceiling_lens_model_is_dropped_whatever_the_setting(self):
        for setting in ({}, {"CLAUDE_CODE_SUBAGENT_MODEL": "opus"}):
            with self.subTest(setting=setting):
                code, out, err = self.run_cli(self.lens("opus"), **setting)
                self.assertEqual((code, err), (0, ""))
                sent = json.loads(out)["hookSpecificOutput"]["updatedInput"]
                self.assertEqual(sent, {"subagent_type": "leos-agent:leo-lens", "prompt": "Lens: the auth paths"})
                row = self.log_lines()[-1]
                self.assertEqual((row["decision"], row["reason"], row["effective_model"]),
                                 ("correct", "over-ceiling", "claude-mythos-preview"))
                self.assertEqual(self.run_cli(self.lens(), **setting), (0, "", ""))
                self.assertEqual(self.log_lines()[-1]["reason"], "inherits-parent")

    def test_a_forced_setting_over_the_parent_never_points_a_lens_at_leo_parent(self):
        code, out, err = self.run_cli(self.lens(parent="claude-sonnet-5-5"),
                                      CLAUDE_CODE_SUBAGENT_MODEL="opus", CLAUDE_CODE_SUBAGENT_MODEL_FORCE="1")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("forced-model-over-ceiling", err)
        self.assertNotIn("leo-parent", err)


class TestErrorRows(ClaudeCase):
    def test_an_exception_is_logged_as_an_enum_and_a_type_name(self):
        secret = "/Users/someone/clients/acme-secret/routing.json"
        with mock.patch.object(routing_engine, "route", side_effect=OSError(secret)):
            code, out, _err = self.run_cli(self.with_parent(dispatch_event()))
        self.assertEqual((code, out), (0, ""))
        row = self.log_lines()[-1]
        self.assertEqual((row["decision"], row["reason"], row["error_type"]), ("error", "guard-error", "OSError"))
        self.assertNotIn(b"acme-secret", (self.data / "dispatch.jsonl").read_bytes())

    def test_unreadable_input_is_its_own_enum(self):
        code, _out, _err = self.run_cli(b'{"tool_name": "Agent", "tool_input": ')
        self.assertEqual(code, 0)
        row = self.log_lines()[-1]
        self.assertEqual((row["decision"], row["reason"], row["error_type"]),
                         ("error", "invalid-hook-input", "JSONDecodeError"))


if __name__ == "__main__":
    unittest.main()
