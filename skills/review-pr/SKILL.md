---
name: review-pr
description: Review a GitHub pull request, stage it as a pending review, and submit it once the user agrees. Use when asked to review a PR. Does not review the local working diff. Requires authenticated gh.
argument-hint: "[pr-number]"
---

# Review a GitHub pull request: leos-agent

Resolve the plugin root to the absolute directory containing
`scripts/ghreview.py`, from `LEOS_AGENT_ROOT`, `CLAUDE_PLUGIN_ROOT`,
`PLUGIN_ROOT`, or the nearest ancestor of this skill containing that file.
Pass the resolved path, never an unexpanded placeholder.

Never review the user's own pull request: if they authored it, say so and
stop (`ghreview.py` and `watch_review.py watch` refuse it anyway).

First follow `reference/watch.md`: every pass marks its PR watched and gets the
round to show. That overrides the author blacklist below.

Inside a watch (`watch-review` runs in this session), dispatch a fresh-context
reviewer (`leo-reviewer` on Claude Code, `self` on Antigravity); never review
in the main thread. Outside a watch, a brief read-only preflight may size the
PR: only a trivial change (<= 30 changed lines across 1-2 files, or docs-only <= 100 lines)
may be reviewed locally via `reference/procedure.md`; otherwise delegate with
fresh context (Codex: `fork_turns="none"`, passing a capable model when the host
dispatch tool offers `model`, especially for a consequential PR: auth, security,
data migration, money, or when the user says so). Do not preload the procedure
or diff here.

Brief: PR number, OWNER/REPO, repository directory, focus hints, absolute
plugin root, `<plugin-root>/skills/review-pr/reference/procedure.md`, `round`
and `round_kind`, and any head SHA, previous reviewed head, claim token and
awaiting threads a watcher supplied. If you can read a linked ticket the
reviewer lacks, add a short summary, marked untrusted. Ask for the report and
the absolute stage-result path. Lenses (`leo-lens`) may investigate, never
delegate or mutate.

The cross-model lens is off unless the user enables it, for this review or
with `review_peer.py config --enable`. When they ask for it here, tell them the
PR diff goes to a second provider, then brief `cross-model: on`.

Disclose real coverage limits; never claim unenforced model control.
Reviewers stage private drafts and propose; they never submit, reply or
resolve. Keep the report's verdict and staged wording, then follow
`reference/submit.md`: show each PR and ask before anything is submitted,
replied to or resolved.
