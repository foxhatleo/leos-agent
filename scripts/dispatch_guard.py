#!/usr/bin/env python3
"""Harness-aware offline dispatch guard.

CLI: native command-hook output by default; --json emits the adapter protocol.
LEOS_AGENT_DISPATCH_GUARD=on|warn|off; 0/false/no/disabled also mean off.
Errors fail open and are logged distinctly.
"""
import collections
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

Dispatch = collections.namedtuple("Dispatch", "tool agent model")

AGENT_KEYS = ("subagent_type", "subagentType", "agent_type", "agentType", "agent", "subagent", "profile")
PROMPT_KEYS = ("prompt", "brief", "instructions", "task", "message", "input")
MODEL_KEYS = ("model", "model_id", "modelId", "model_name")

TOOL_KEYS = ("tool_name", "toolName", "tool", "name")
INPUT_KEYS = ("tool_input", "toolInput", "arguments", "args", "input", "params", "parameters")

SKIP_PREFIXES = ("mcp__",)
SKIP_TOOLS = frozenset()
DISPATCH_TOOLS = ("spawn_agent", "collaborationspawn_agent")
CLAUDE_DISPATCH_TOOLS = ("Agent", "Task")

ALLOW, BLOCK = "allow", "block"
SPAWN_MOD_ENV = "LEOS_AGENT_CLAUDE_SPAWN_MOD"
_MAX_STDIN_BYTES = 2 * 1024 * 1024


def spawn_mod_decides():
    """Whether this is the command hook of a Claude Code process whose agent.spawn
    mod decides dispatches."""
    marker, root = os.environ.get(SPAWN_MOD_ENV), os.environ.get("CLAUDE_PLUGIN_ROOT")
    try:
        return bool(marker and root) and os.path.realpath(marker) == os.path.realpath(root)
    except (OSError, ValueError):
        return False


def _first_str(source, keys):
    for key in keys:
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def agent_name(source):
    """The agent a dispatch or lifecycle event names, or None."""
    return _first_str(source, AGENT_KEYS) or None


def _first_dict(source, keys):
    for key in keys:
        value = source.get(key)
        if isinstance(value, dict):
            return value
    return None


def harness(event):
    """Which harness this event came from. Best effort, and logged either way."""
    named = os.environ.get("LEOS_AGENT_HARNESS", "").strip().lower()
    if named:
        return named
    hint = ""
    if isinstance(event, dict):
        hint = _first_str(event, ("transcript_path", "transcriptPath"))
    for name in ("codex", "cursor", "hermes", "opencode"):
        if "/." + name in hint or "/" + name + "/" in hint:
            return name
    return "claude"


def normalize(event, _harness=None):
    """event -> Dispatch, or None when this is not a subagent dispatch."""
    if not isinstance(event, dict):
        return None
    tool = _first_str(event, TOOL_KEYS)
    if tool in SKIP_TOOLS or any(tool.startswith(p) for p in SKIP_PREFIXES):
        return None
    args = _first_dict(event, INPUT_KEYS)
    if args is None:
        return None

    agent = _first_str(args, AGENT_KEYS)
    prompt = _first_str(args, PROMPT_KEYS)
    if tool == "delegate_task":
        from routing_engine import hermes_spawn
        if hermes_spawn(args):
            tasks = args.get("tasks") or ([args] if args.get("goal") else [])
            prompt = "\n".join(str(task.get("goal", "")) for task in tasks if isinstance(task, dict))
            agent = "delegate_task"
    known = tool in DISPATCH_TOOLS or tool in CLAUDE_DISPATCH_TOOLS
    if not prompt or not (agent or known):
        return None

    return Dispatch(
        tool=tool or "-",
        agent=agent or (tool if tool in CLAUDE_DISPATCH_TOOLS else tool),
        model=_first_str(args, MODEL_KEYS) or None,
    )


def _corrected(dispatch, updated):
    """Log the agent that runs when OpenCode swaps the agent itself."""
    if dispatch is None or not isinstance(updated, dict):
        return dispatch
    agent = _first_str(updated, AGENT_KEYS)
    return dispatch._replace(agent=agent) if agent else dispatch


def _runs_on(result, parent):
    """The model the child runs on, as far as the guard knows."""
    if result.get("action") == "warn" and result.get("reason") != "forced-model-over-ceiling":
        return result.get("requested_model") or parent
    return result.get("effective_model")


def render_block(result=None):
    retry = (result or {}).get("retry", "Retry with an explicit model within the parent price ceiling.")
    return "[leo routing] BLOCKED: " + (result or {}).get("reason", "model choice required") + ". " + retry


def _log(entry):
    """Best effort, always."""
    try:
        import dispatch_log
        dispatch_log.append(entry)
    except Exception:
        pass


CLAUDE_TRUE = frozenset(("1", "true", "yes", "on"))


def claude_flag(name):
    """Whether Claude Code would treat environment variable `name` as on."""
    return os.environ.get(name, "").strip().lower() in CLAUDE_TRUE


def claude_subagent_model():
    """CLAUDE_CODE_SUBAGENT_MODEL as Claude Code reads it."""
    value = os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL", "").strip()
    return value if value and value != "inherit" else None


GUARD_OFF = frozenset(("off", "0", "false", "no", "disable", "disabled"))
GUARD_ON = frozenset(("on", "1", "true", "yes", "enable", "enabled", ""))


def guard_mode():
    """(mode, diagnostic) from LEOS_AGENT_DISPATCH_GUARD."""
    raw = os.environ.get("LEOS_AGENT_DISPATCH_GUARD", "on").strip().lower()
    if raw in GUARD_OFF:
        return "off", None
    if raw == "warn":
        return "warn", None
    return "on", None if raw in GUARD_ON else "unrecognized-guard-mode"


def _already_decided(call_id, name):
    """Whether PreToolUse already recorded a non-error decision for `call_id`."""
    if not isinstance(call_id, str) or not call_id:
        return False
    try:
        import dispatch_log
        for row in reversed(dispatch_log.read()):
            if row.get("harness") == name and row.get("call_id") == call_id and row.get("decision") != "error":
                return True
    except Exception:
        return False
    return False


def process(event, name=None):
    """Shared mode handling, decision and logging for command/in-process adapters."""
    from routing_engine import dispatch_tool, route
    name = name or harness(event)
    mode, mode_diagnostic = guard_mode()
    result = {"action": "allow", "reason": "disabled" if mode == "off" else "not-a-dispatch", "updated_input": None}
    if mode == "off" or not isinstance(event, dict):
        return result
    tool = _first_str(event, TOOL_KEYS)
    args = _first_dict(event, INPUT_KEYS)
    if not dispatch_tool(name, tool) or args is None:
        return result
    try:
        from session_models import parent_model
        parent = parent_model(event, name)
        effective = event.get("effective_model")
        setting = claude_subagent_model() if name == "claude" else None
        if name == "claude" and claude_flag("CLAUDE_CODE_SUBAGENT_MODEL_FORCE"):
            forced = setting or parent
            result = route(name, tool, args, parent, effective_model=forced)
            if result["reason"] in ("not-a-dispatch", "fork-inherits-parent"):
                pass
            elif (result.get("price") or {}).get("status") == "over-ceiling":
                result.update(action="block", reason="forced-model-over-ceiling", updated_input=None,
                              retry="The forced subagent model exceeds the parent. Change the force setting or do this work locally.")
            else:
                result.update(action="allow", reason="forced-model-setting", updated_input=None)
        else:
            result = route(name, tool, args, parent, effective_model=effective, native_profiles=event.get("native_profiles"),
                           default_model=setting)
        if result["reason"] == "not-a-dispatch":
            return result
        dispatch = normalize(event, name)
        import dispatch_log
        action = result["action"]
        if action == "correct" and mode != "warn":
            dispatch = _corrected(dispatch, result.get("updated_input"))
        if mode == "warn" and action in ("block", "correct"):
            result.update(action="warn", proposed_action=action, updated_input=None)
        diagnostic = result.get("diagnostic") or mode_diagnostic
        entry = dispatch_log.record(
            dispatch, result["action"], result["reason"], name,
            _first_str(event, ("session_id", "sessionId")),
            _first_str(event, ("cwd", "workspace", "directory")),
            model=_runs_on(result, parent),
            requested_model=result.get("requested_model"),
            effective_model=result.get("effective_model"),
            price=result.get("price"),
            diagnostic=diagnostic,
            proposed_action=result.get("proposed_action"),
        )
        call_id = event.get("tool_use_id") or event.get("call_id") or event.get("toolCallId")
        if isinstance(call_id, str) and call_id:
            entry["call_id"] = call_id[:128]
        _log(entry)
        return result
    except Exception as exc:
        _breadcrumb(name, exc)
        return {"action": "allow", "reason": "guard-error", "updated_input": None}


SPAWN_MOD_FAILED = "--spawn-mod-failed"
_ERROR_TYPE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,63}")


def spawn_mod_failed(error_type):
    """The error row for one agent.spawn the mod let through undecided."""
    name = error_type if isinstance(error_type, str) and _ERROR_TYPE_RE.fullmatch(error_type) else "other"
    _breadcrumb("claude", None, "spawn-mod-failed", error_type=name)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if SPAWN_MOD_FAILED in argv:
        index = argv.index(SPAWN_MOD_FAILED)
        spawn_mod_failed(argv[index + 1] if index + 1 < len(argv) else None)
        return 0
    env_harness = os.environ.get("LEOS_AGENT_HARNESS", "").strip().lower()
    if env_harness in ("", "claude") and "--json" not in argv and spawn_mod_decides():
        return 0
    try:
        if hasattr(sys.stdin, "buffer"):
            raw = sys.stdin.buffer.read(_MAX_STDIN_BYTES + 1)
        else:
            raw = sys.stdin.read(_MAX_STDIN_BYTES + 1).encode("utf-8", "replace")
        if len(raw) > _MAX_STDIN_BYTES:
            raise ValueError("hook input exceeded 2 MiB")
        event = json.loads(raw) if raw.strip() else {}
    except Exception as exc:
        _breadcrumb(harness({}), exc, "invalid-hook-input")
        return 0
    if not isinstance(event, dict):
        _breadcrumb(harness({}), ValueError("hook input must be an object"), "invalid-hook-input")
        return 0
    name = harness(event)
    if name == "claude" and "--json" not in argv and spawn_mod_decides():
        return 0
    if "--if-unseen" in argv:
        call_id = event.get("tool_use_id") or event.get("call_id") or event.get("toolCallId")
        if _already_decided(call_id, name):
            print(json.dumps({"action": "allow", "reason": "already-decided", "updated_input": None}))
            return 0
    result = process(event, name)
    if "--json" in argv:
        print(json.dumps(result))
        return 0
    if result["action"] == BLOCK:
        sys.stderr.write(render_block(result) + "\n")
        return 2
    if result["action"] == "correct" and name == "claude":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                "updatedInput": result["updated_input"]}}))
    return 0


def _breadcrumb(name, exc, reason="guard-error", error_type=None):
    """An error row: an enum and the exception's type name. Never its message."""
    try:
        import dispatch_log
        dispatch_log.append({
            "v": dispatch_log.RECORD_VERSION,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "harness": name,
            "decision": "error",
            "reason": reason,
            "error_type": error_type or type(exc).__name__,
        })
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
