---
name: doctor
disable-model-invocation: true
description: Read-only diagnosis of this harness's installation, routing capability, model-price matches, hook activation, and prompt overhead. Does not launch live model tests.
---

# Diagnose leos-agent

Inspect only the harness the user named or the one currently running. Do not
infer the harness from repository configuration files or install other ones.
Resolve the absolute plugin root from `LEOS_AGENT_ROOT`, `CLAUDE_PLUGIN_ROOT`,
`PLUGIN_ROOT`, or, when those are unset in the shell, the nearest ancestor of
this skill file containing `rules/preferences.md`.

```
python3 "<plugin-root>/scripts/doctor.py" --harness <harness> --json
```

Exit codes: 1 means issues were found and the JSON is still the report; 0
means clean; 2 means the run itself failed.

The helper checks installed artifacts, routing.json as the guard loads it
(invalid sections are reported ignored), the effective dispatch-guard mode,
policy rendering, tier references, and price freshness of the catalog actually
in use, with any hand amendments. Its `tier_ladder` notes, which are not
issues, name a tier with no reference price, adjacent tiers on one model
(escalating between them changes only the label), and a lower tier priced
above the next. It reads settings key-scoped to report forced
subagent models, the advisor and any legacy leos-agent `statusLine` on Claude,
Bash-rewriting output compressors such as rtk on every harness, with how they
interact with dispatch, and the cross-model review lens: whether it is enabled,
its peer CLI, and whether that CLI is on PATH. It also checks `$HERMES_HOME/config.yaml`
so a global Hermes `delegation.model` priced above its main model is flagged. Its login is checked only when a review runs the lens. These
are disk checks, **not proof of runtime activation**.
A named model can still be unavailable to the user's provider or organization.
A configured native agent can be shadowed by a higher-priority project agent.

Verify runtime evidence available in this session:

- Claude: enabled plugin, SessionStart output, native hook diagnostics, and
  any forced model or legacy `statusLine` setting.
- Codex: enabled plugin, its separate hooks-codex.json, and trusted current
  definitions in `/hooks`. Native profile model precedence overrides spawn
  choices; do not confuse successful rendering with hook execution.
- Cursor: native `rules/preferences.md` rule and portable skills from the
  plugin (best-effort; no hooks or generated user agent copies). No global
  `~/.cursor/rules` folder is assumed to load.
- OpenCode: live plugin entry and rendered instruction registered in the
  active JSON/JSONC config; installed native agents and copied skill paths.
  On OpenCode 2, `opencode.policy_delivery` names the plugin's context hook:
  `instructions` entries are not loaded. OpenCode 1 before 1.4 cannot load it.
- Hermes: registered skills, injected policy section, and static
  `delegation.model` reference-price check against `config.yaml`.
- Pi: loaded extension, one skills discovery source, and cached policy body;
  subagent model control depends on the installed subagent extension.

Explicit-only skills may be available through slash invocation without appearing
in an implicit skill listing. Absence from that listing alone is not a failure.
Likewise, no guard records can mean no relevant calls, log rotation, or another
data directory. Do not assert a broken hook from silence alone.

For overhead, run:

```
python3 "<plugin-root>/scripts/measure_context.py" --json
```

This measures repository-controlled components, not all harness wrappers or
actual billed input. Inspect nearby user instructions for duplicates or
contradictions only when relevant; do not dump all memory into this task.
On a development checkout, `scripts/check.py` validates repository invariants.

Report concrete issues, evidence, and the smallest useful fix. Disclose what
could not be verified. Change nothing and run no paid smoke test unless the
user authorized it. Installation conflicts and malformed files need resolution,
not a blind `--force` retry. Never approve native hook trust on the user's behalf.
