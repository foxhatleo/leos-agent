# Native hook adapters

| File | Harness | Loading |
|---|---|---|
| hooks.json | Claude Code | Auto-discovered; do not also declare the default file in its manifest. |
| claude-spawn.js | Claude Code | Hooks module (mod) that hooks.json names under `modules`. |
| hooks-codex.json | Codex | Explicit manifest override replaces default discovery. |

Claude/Codex commands set `LEOS_AGENT_HARNESS` explicitly. Their SessionStart
hooks emit the compact deterministic policy; both also cover fork starts.
Cursor loads `rules/preferences.md` directly and ships no hooks or installed
user agent copies.

Codex PreCompact (`scripts/compact_nudge.py`) answers a top-level compaction
with only a `systemMessage`, which Codex shows as a UI warning naming
`$leos-agent:handoff`; plain stdout would be ignored. It never sets
`continue: false`, writes nothing, and stays silent for a subagent's
compaction or unreadable input. Claude Code discards a PreCompact
`systemMessage`, so Claude has no such hook.

Claude PreToolUse can supply `updatedInput` without granting tool permission;
the guard corrects an over-ceiling child or applies an explicit `routing.json`
tier override that way. A fresh session's first dispatch can precede the parent
transcript and takes the unknown-parent path (see README.md). PostModelSwitch
updates Claude's local parent-model cache in `scripts/session_models.py`.

Codex's documented rewrite format requires an allow decision; this cost guard
uses rejection with a precise retry instead of granting permission. Native
profile precedence must also be respected. These are cost guardrails, not a
sandbox or proof that every specialized tool path is intercepted. Codex hook
input names a multi-agent v2 spawn `collaborationspawn_agent` (namespace and
tool joined with no separator); the matcher and guard accept it alongside
`spawn_agent`. A custom `features.multi_agent_v2.tool_namespace` is not matched.

All `dispatch_guard.py` calls share `scripts/routing_engine.py`, log guard
decisions (enums, booleans, model tokens, no prompt/reply text) via
`scripts/dispatch_log.py`, and use `scripts/pricing.py` for local reference
price comparisons. Hook input is bounded; errors fail open with local
diagnostics. An invalid `routing.json` keeps its valid harness sections, uses
defaults for the rest, and is recorded as `routing-config-invalid` in logs. No
ordinary dispatch makes a network or model call; price refresh runs separately
in a bounded background process. Codex hook changes require the user's native
`/hooks` trust review; installation does not silently approve them.

Hermes uses Python callback `on_session_start` in `__init__.py` and Pi uses its
JavaScript extension in `pi-extension.js` to deliver the session-start policy and
portable skills cleanly; neither harness installs a runtime dispatch guard or
writes dispatch-log rows (`doctor.py` statically checks Hermes's
`delegation.model` vs main model in `config.yaml`). OpenCode uses its native
JavaScript plugin API in `index.js`, sharing `routing_engine.py`,
`dispatch_guard.py`, `dispatch_log.py`, and `pricing.py`:

- OpenCode 2 runs whatever `input` its `execute.before` event holds, so an
  over-ceiling `subagent` model is moved onto the parent's model. OpenCode 1
  executes `args` in place on `task`: if an explicit profile exceeds the
  parent ceiling, the guard switches to an in-ceiling `leo-*` profile if one
  matches and otherwise blocks the task (an over-ceiling `leo-lens` is always
  refused so review-pr never drops read-only enforcement).

References:

- [Claude hooks](https://code.claude.com/docs/en/hooks)
- [Codex hooks and plugin overrides](https://learn.chatgpt.com/docs/hooks)
- [Cursor plugin format](https://cursor.com/docs/reference/plugins)

Claude live verification established that Agent accepts the aliases `haiku`,
`sonnet`, `opus`, and `fable`, rather than full transcript model IDs. The guard
caps a child with the parent's family alias, which Claude runs on the parent's
exact model. Bedrock IDs (`us.anthropic.claude-sonnet-4-5-20250929-v1:0`, with
or without a cross-region prefix) and Agent Platform (Vertex AI) IDs
(`claude-sonnet-4-5@20250929`) name their family and price like the first-party
ID. When the parent's ID names no family, an inheriting agent gets no `model`
and so runs on the parent. Built-in Claude agents (`general-purpose`, `claude`,
`Explore`, `Plan`) keep their native model unless explicitly overridden in
`routing.json` or priced above the parent. `leo-lens` is defined as `inherit`
and runs at `model` when given (capped to the parent ceiling) or inherits the
parent's model otherwise. Forks and other plugins' agents keep their own model.

Claude Code takes a child's model from the call's `model`, then the agent
definition, then `CLAUDE_CODE_SUBAGENT_MODEL`, then the parent. The guard reads
that setting from its environment (including settings file `env`): with
`CLAUDE_CODE_SUBAGENT_MODEL_FORCE` off, an over-ceiling setting on an
inheriting built-in is capped with the parent's alias (or blocked under a
non-alias parent); with `FORCE` on (`1`, `true`, `yes`, or `on`), the guard
changes nothing, logs `forced-model-setting`, and blocks an over-ceiling
setting.

Fresh-session PreToolUse may run before the first assistant response is written:
the parent is then unavailable, only explicit `leo-*` tier overrides are filled
in, and dispatch is allowed with a diagnostic.

## Claude agent.spawn mod

Claude Code raises `agent.spawn` after PreToolUse, just before a subagent or
teammate starts, with the resolved agent type, the requested model, and the
parent's effective model, so no transcript lookup is needed for the ceiling.
`claude-spawn.js` hands that to `dispatch_guard.py --json` (same decision and
single log row as the command guard), then sets the child's model, clears it
where the guard drops `model`, or refuses the spawn with the guard's text. It
grants no permission and fails open: if the guard cannot run or answers with
something unreadable, the spawn proceeds, a `spawn-mod-failed` row is logged
when Python still runs, and the module clears `LEOS_AGENT_CLAUDE_SPAWN_MOD` so
the command guard decides later dispatches.

One side decides each dispatch. On Claude Code 2.1.289 and later, where
`agent.spawn` also covers teammates, the module's `session.start` sets
`LEOS_AGENT_CLAUDE_SPAWN_MOD` to the plugin root in the Claude Code process.
Claude Code starts this plugin's command hooks with `CLAUDE_PLUGIN_ROOT` set to
the same root; when the two agree, the PreToolUse command guard passes Claude
dispatches through without correcting or logging them. Processes the Bash tool
starts inherit the variable but not `CLAUDE_PLUGIN_ROOT`, so tests and manual
runs inside a session still decide. On earlier builds the module clears the
variable, and wherever mods do not load (`disableAllHooks`,
`allowManagedModsOnly`, `--safe-mode`) nothing sets it, so the command guard
decides. Forks, resumed agents (which keep the model they started on),
workflow agents and other plugins' own `$.agent.spawn` calls pass through
untouched. Claude Code 2.1.250 and older reject this hooks file outright, so
none of its hooks load there.

`claude plugin validate .` lists what the module hooks and calls;
`claude plugin test .` runs `tests/claude/` against Claude Code's own engine.
