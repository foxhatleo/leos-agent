# leos-agent

Portable GitHub PR review, per-PR review watching, session handoffs,
and local usage diagnostics across **Antigravity, Claude Code, Codex, Cursor,
OpenCode, Hermes, and Pi**.

`leos-agent` v13 ships skills and stdlib Python helpers with zero always-loaded
policy prose, zero lifecycle hooks, and zero tier-routing overhead.

## Quickstart

Install only the harness you use; [Install and upgrade](#install-and-upgrade)
covers OpenCode setup, v12 cleanup, and per-harness capability differences.

| Harness | Install | Notes |
|---|---|---|
| **Antigravity** | `git clone https://github.com/foxhatleo/leos-agent ~/.local/share/leos-agent`<br>`agy plugin install ~/.local/share/leos-agent` | Skills + `watch-review` reactive inbox (`wait` mode) |
| **Claude Code** | `claude plugin marketplace add foxhatleo/leos-agent`<br>`claude plugin install leos-agent@leos-agent --scope user` | Includes `leo-reviewer`/`leo-lens`, `Monitor` watcher, and `attach-pr` |
| **Codex** | `codex plugin marketplace add foxhatleo/leos-agent`<br>`codex plugin add leos-agent@leos-agent` | Portable skills; `allow_implicit_invocation` policies included |
| **Cursor** | Clone to `~/.cursor/plugins/local/leos-agent` and enable in Customize | Portable skills via `.cursor-plugin/plugin.json` |
| **OpenCode** | `git clone https://github.com/foxhatleo/leos-agent ~/.local/share/leos-agent`<br>`python3 ~/.local/share/leos-agent/scripts/leo-install.py opencode` | Registers plugin URI + copies skills on OpenCode 1 |
| **Hermes** | `hermes plugins install foxhatleo/leos-agent --enable` | Registers portable skills as `/leos-agent:leo-<name>` |
| **Pi** | `pi install git:github.com/foxhatleo/leos-agent` | Discovers `./skills` via package metadata |

## Workflows

| Skill | Availability | Purpose |
|---|---|---|
| `review-pr` | All 7 harnesses | Review a GitHub PR at a pinned full head SHA and stage pending comments/replies. |
| `watch-review` | All 7 (zero-idle-token hub on Claude Code & Antigravity) | Watch GitHub review requests and followed PRs without idle LLM spend, routing each PR to its own subsession (or single-thread fallback) and archiving on merge/close. |
| `review-blacklist` | All 7 harnesses | Show or edit the global list of authors whose PRs `watch-review` skips unless `/review-pr` watched them. |
| `handoff` | All 7 harnesses | Write a concise cross-harness session handoff under `~/.leos-agent-local/handoffs/`. |
| `handon` | All 7 harnesses | Resume from a saved handoff after verifying cwd/branch/HEAD drift. |
| `review-usage` | All 7 harnesses | Scan local Claude/Codex/OpenCode/ccusage transcripts for token and reference-cost breakdowns. |
| `attach-pr` | Claude Code Desktop | Attach the current Desktop session to an existing PR card without creating or pushing a PR. |

### PR review (`review-pr`)

- Pins the full `headRefOid` and reads PR code only at that SHA via
  `scripts/ghreview.py` (`map`, `extract`, `show`) and detached read-only
  worktrees (`scripts/review_worktree.py`), never from a local working tree.
- Keeps new reviews and replies **pending**; replaces only unchanged owned
  pending drafts (verified by SHA-256 ownership receipts) and saves recovery
  data. Resolves only verified fixes to the authenticated user's root threads
  with SHA-bound evidence.
- Nothing goes public without asking per PR (`submit.md`): `review-pr` shows
  one structured plan per PR (author, round header, findings, CI, proposed
  actions), takes a fresh snapshot, and runs `recheck` before submitting.
- On **Claude Code**, substantial reviews delegate to `leos-agent:leo-reviewer`,
  which can dispatch read-only `leos-agent:leo-lens` workers (Edit/Write/Agent
  removed). On other harnesses (**Antigravity** `self`, **Codex**
  `spawn_agent` with `fork_turns="none"`, etc.), fresh subagents are briefed
  with `reference/lenses.md` read-only rules, passing a cheaper model via the
  dispatch tool's `model` field for routine lenses where supported.
- Before staging a `blocking` finding or `seriously-problematic` verdict,
  validates every blocking finding in one fresh-context pass
  (`reference/validation.md`).
- Harvests data-only suppression/downgrade learnings from staged reviews you
  later edit and submit (`~/.leos-agent-local/review-learnings/<owner>__<repo>.json`).
- Supports an optional cross-model lens (`review_peer.py`, off by default),
  disclosing when the pinned diff goes to a second provider CLI.

### Review watcher (`watch-review`)

`scripts/watch_review.py` runs GitHub discovery in pure Python (one GraphQL
search plus one batched query for followed PRs, zero model tokens while idle)
and manages cross-process claims, 120s settle windows, 3-attempt retry bounds,
base-merge `ready-to-merge` carry or `re-approve` (when approval freshness is
strict), follow-up replies, author blacklisting, per-PR session bindings
(`watch_review.py session`), `merged`/`closed` lifecycle events, and head
parking (`block`):

- **Claude Code:** Uses Claude's `Monitor` tool streaming stdout from
  `watch_review.py monitor -C <repo> --interval 60`. Where Desktop session
  tools are available, the watch thread acts as a hub routing each PR to its
  own subsession and archiving it on merge/close; otherwise it uses a
  single-thread inbox.
- **Antigravity:** Uses a non-daemon background `run_command` running
  `watch_review.py wait -C <repo> --interval 60 --initial` (omitting `--initial`
  on re-arms). Idle polling spends 0 tokens; when `ConversationService` is
  available, the watch hub spawns per-PR conversations and archives them on
  merge/close (otherwise it runs in one dedicated PR-inbox thread). Note: the
  background task keeps the watch hub thread showing as active while waiting,
  and an Antigravity server restart stops background tasks (the skill re-arms
  on any restart notice).
- **Other harnesses:** `state`, `forget`, `unblock`, `blacklist`, `config`, and
  one-shot `wait` work everywhere; zero-idle-token in-session watching requires
  Claude Code or Antigravity.

### Local usage diagnostics (`review-usage`)

```sh
python3 scripts/usage_scan.py --since 7d --json
python3 scripts/usage_bundle.py --since 7d --out usage.zip
```

- Parses local transcripts for **Claude Code** (including `workflow-run`
  subagents and advisor `usage.iterations`), **Codex**, **OpenCode**, and
  `ccusage` (for Hermes/Pi when installed). Reports **Antigravity** (SQLite
  `.db`) and **Cursor** as unsupported schemas explicitly.
- Prices disjoint token categories against OpenRouter reference rates
  (`payload/model-prices.json` plus bounded on-demand `pricing.refresh()`,
  disabled with `LEOS_AGENT_PRICE_REFRESH=off`). Reference costs are public list
  estimates, not invoices.

## Install and upgrade

Requires macOS or Linux, Python 3.9+, and `gh` (for PR skills).

- **Antigravity:** Clone the repository (or use an existing checkout) and run
  `agy plugin install <path-to-leos-agent>`. Antigravity auto-discovers
  `skills/` and `scripts/` via `.antigravity-plugin/plugin.json`. Note that
  Antigravity does not honor `disable-model-invocation: true`, so explicit-only
  skills (`handoff`, `watch-review`, `review-blacklist`, `review-usage`)
  remain visible to the model with explicit-request descriptions.
- **OpenCode (1.4+ & 2.x):** Run `python3 <root>/scripts/leo-install.py opencode`
  (supports `--dry-run`, `--check`, `--rollback`, `--uninstall`, `--force`, and
  `--force-path`). OpenCode 1 receives skill copies with `<root>` baked in;
  OpenCode 2 registers skills via `index.js` (`ctx.skill.transform`) and removes
  unchanged earlier copies while keeping user-edited ones.
- **Claude Code, Codex, Cursor, Hermes, Pi:** Use each harness's native plugin
  or package manager; no post-install script is needed for v13.

### Upgrading from v12

v13 removes the always-loaded delegation policy, lifecycle hooks, 4-tier agent
profiles, Claude's status line, and the `tune-routing` / `doctor` / `install`
skills. Because plugin managers update files before an old uninstaller can run,
v13 bundles a frozen v12 snapshot under `legacy/v12/` so you can safely remove
v12 artifacts without touching user-edited files:

```sh
# Check for leftover v12 artifacts on any harness:
python3 scripts/leo-install.py <harness> --cleanup-v12 --check

# Remove owned v12 harness files (claude, codex, cursor, opencode, hermes, pi):
python3 scripts/leo-install.py <harness> --cleanup-v12

# Also remove orphaned v12 state (routing.json, dispatch.jsonl, bin/statusline):
python3 scripts/leo-install.py claude --cleanup-v12 --purge-state
```

`--purge-state` preserves `~/.leos-agent-local/handoffs/`, `reviews/`,
`review-learnings/`, `review-watcher*.json`, `review-blacklist.json`, and
`model-prices.*`.

## Development and releases

Run the four repository gates before pushing:

```sh
LEOS_AGENT_PRICE_REFRESH=off PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
node --test tests/js/*.test.js
python3 scripts/check.py
python3 scripts/measure_context.py --check
```

Every push to `main` triggers `.github/workflows/release.yml`, which bumps
versions to `13.YYYYMMDDXX.0` (UTC date, daily serial) via `scripts/bump.py`,
validates the bumped tree, pushes the release commit and tag atomically, and
publishes to npm via trusted publishing.
