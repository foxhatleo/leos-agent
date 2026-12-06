---
name: install
disable-model-invocation: true
description: Install or upgrade leos-agent's native profiles and owned configuration entries for this harness, preserving unrelated settings. Supports preview, check, uninstall, and rollback.
---

# Install leos-agent's native integration

Use only the harness the user requested, or the current harness if unspecified:
claude, codex, cursor, hermes, pi, or opencode. Resolve the absolute plugin root
from `LEOS_AGENT_ROOT`, `CLAUDE_PLUGIN_ROOT`, `PLUGIN_ROOT`, or the nearest
ancestor containing `rules/preferences.md`.

```
python3 "<plugin-root>/scripts/leo-install.py" <harness>
```

Native plugin installation enables discovery; this helper maintains artifacts
that need machine-specific paths or models. It does not install other harnesses
or silently approve hook trust. What it does per harness:

- Codex: install the cheap, standard, premium, reviewer, and read-only review
  lens TOMLs; remove a legacy global policy block. Review hook trust in
  `/hooks` afterward (also required after upgrading hook definitions). Rerun
  after upgrading the plugin.
- Cursor: remove obsolete `leos-agent-routing.mdc` and generated `~/.cursor/agents/leo-*.md`
  copies left by earlier releases when unchanged; current releases rely on
  Cursor's native rule (`rules/preferences.md`) and portable skills directly
  from the plugin without hooks or copied agents.
- OpenCode: register the plugin and one rendered instruction in the active
  JSON/JSONC config while preserving comments/unrelated entries; install the
  five native agents and skill/reference copies (none on OpenCode 2, whose
  plugin registers the skills; edited copies stay); remove unchanged old
  command wrappers. The instruction is a rendered copy of the policy: rerun after an
  upgrade, a routing change, or a source/cache path change, then restart
  OpenCode. OpenCode 2 ignores the instruction; there the plugin adds the
  policy to each request. OpenCode 1 needs 1.4 or later.
- Claude, Hermes and Pi: remove any policy block an older release left in the
  global instruction file; on Claude, also migrate away any obsolete
  leos-agent `statusLine`, launcher shim, and handback markers recorded from an
  earlier release. Their plugin or extension supplies everything else, so on a
  clean machine there is nothing to do.

Codex and OpenCode also remove unchanged copies of the retired `leo-runner`,
`leo-executor`, and `leo-parent` profiles. Except for Cursor retirement, the
target harness config directory must already exist; the helper never creates one.

The helper stages and validates changes before applying them, backs up affected
files under `~/.leos-agent-local/install-backups`, and restores earlier writes
on a handled failure. It honors native config-directory overrides. A file is
ours only while its bytes match the install receipt or a known release copy:
an edited copy or a foreign file is a conflict (a failed install, not a partial
upgrade), and an edited pre-v12 copy is reported `preserved` while the rest
continues.

Modes:

- `--dry-run`: preview with diffs; writes nothing.
- `--check`: read-only; exit 1 if artifacts differ or a check fails, 3 if
  only preserved copies keep an older payload. It cannot prove the plugin is
  active in a running session.
- `--rollback`: undo the last install or uninstall only where current bytes
  still match the applied or original state. Refuse intervening user edits.
- `--uninstall`: remove owned artifacts and registrations; files that are not
  provably ours are `preserved`, even with `--force`. Keep routing config,
  handoffs, and user data. Run before removing the native plugin/source.

Report changed, preserved, and failed targets accurately. Use
`--force-path PATH` (repeatable) only for a specific conflicting file or
preserved older copy the user explicitly wants replaced; `--force` replaces
every conflict, but not a preserved copy. Never work around a conflict by
directly overwriting the file. Successful install/update
starts a bounded background price refresh unless LEOS_AGENT_PRICE_REFRESH=off;
a network failure preserves the last catalog and does not invalidate installed
files.
