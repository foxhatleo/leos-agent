# Native model mapping — leos-agent

Use account-visible native model IDs. Read-only model lists/pickers are useful;
none proves that a future child request will succeed under organization rules.

| Harness | Selection and application |
|---|---|
| Claude | Agent accepts haiku, sonnet, opus, or fable aliases; configure these aliases, not full transcript model IDs. The guard enforces the parent reference-price ceiling and explicit `routing.json` overrides without silently modifying built-in agents unless overridden there. Forced settings and provider substitution need actual-model checks. |
| Codex | Native model picker and active config. Installer writes model-free user agent TOMLs. The guard requires the selected tier model and configured effort at spawn, with a parent-price ceiling. Other/customized profiles may override spawn settings. Native hook trust remains required. |
| Cursor | Native `rules/preferences.md` rule and portable skills from the plugin (best-effort; no runtime hooks or installed agent copies). Model choice is advisory prose only. |
| OpenCode | Native model list/provider config; installer writes native agents and one instruction entry. On OpenCode 1, task selects a subagent_type; the adapter checks known ceilings before launching. OpenCode 2's subagent tool takes a model, which the guard sets to the parent's when the child would run over it. |
| Hermes | Active profile's delegation.model is global to child work. Separate per-task cheap/standard/premium selection is unavailable. `doctor.py` checks `config.yaml` statically when delegation.model exceeds the main model's reference price (no runtime hook). |
| Pi | Native model listing plus the installed subagent extension's documented schema. Advisory policy + skills only; no runtime dispatch guard. Report unsupported routing honestly. |

Claude defaults: cheap Haiku, standard Sonnet, premium Opus. Codex defaults:
cheap GPT-6 Luna, standard GPT-6.1 Sol, premium GPT-6 Astra. Reasoning effort
is optional configuration; routing does not set a default effort. These are
capability defaults, not guaranteed price rankings. The current parent is
always the price ceiling where comparison is known, so Astra can be clamped to
Sol when Sol is the parent. Never raise a cheap parent's child deliberately.

Other harnesses require explicit available model mappings for native profiles.
Rerun the installer after changes, then start/reload the native harness.
Configured labels on an unsupported interface remain advisory; do not write a
fictional API field to make a test appear to pass.

Price lookup preserves requested IDs. Exact/alias/estimated/unknown status and
catalog age belong in diagnostics. Paid probes need explicit authorization and
a budget; fixture tests and registration checks do not call models.
