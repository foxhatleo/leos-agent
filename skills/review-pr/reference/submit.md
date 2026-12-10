# Presenting and submitting a review: leos-agent

Read this once a review is staged. Reviewers only stage and propose; you
show the plan, ask, and publish. Nothing goes public without the user's
answer for that PR.

## Show it

Always output the full block below (including `---`, author, rundown, and
clickable PR URL) in visible text BEFORE calling `AskUserQuestion` /
`ask_question`. One block per PR (in a watch, prepend the watch banner right
under `---` per `watch-review`'s skill):

```
---
## Alice Chen (@alice) | [ABC-123] Fix pagination for empty pages
[owner/repo#N](https://github.com/owner/repo/pull/N) at `1a2b3c4` (+42/-18, 4 files) | Round #2: New commit

**Rundown:**
- Purpose: fixes off-by-one page slicing when `total % size == 0` in the pagination helper and adds boundary tests.
- Prior round: Round 1 was COMMENT with 1 major finding on empty-page slicing and 1 thread at `:30`.
- Since round 1: two commits fix the page size calculation and add tests in `api/page.test.ts`.
- Verified: traced callers in `api/` via worktree; CI unit tests green.

| Where | Severity | Comment |
|---|---|---|
| `api/page.ts:48` | major | The last page is dropped when total % size == 0. |

**Others:** Copilot's null deref at `api/page.ts:12` can't happen (guarded at :9).
**CI:** e2e failed, flaky and unrelated.
**Plan:** submit COMMENT "One edge case left on the last page."; resolve your thread on :30 (fixed).
```

- Delimiter: start every PR block with `---` (and the watch banner below it when
  in a watch).
- Heading: the PR author's display name and `@login` (`ghreview.py snapshot`
  and the report's `Author:` both provide `author`, `title`, `url`, and size);
  when there is no display name, show `@login` alone (never `login (@login)`).
  Then the report's ticket key in brackets (else `owner/repo#N`), then the full
  PR title.
- URL + scope + round line: clickable `[owner/repo#N](<url>)` at `<short SHA>`
  (`+X/-Y, Z files`) followed by `Round #K: <label>` (`initial` `Initial review`,
  `commit` `New commit`, `comment` `Comment response`, `commit+comment`
  `New commit + Comment response`, `merge-only` `New commit (base merge only)`).
- **Rundown**: never assume the user remembers an earlier round in the thread:
  - Round 1: 2-4 bullets (what it changes, why, key areas touched, what was verified).
  - Round 2+: Bullet 1 reminds what the PR does overall; Bullet 2 states the
    prior round using `snapshot`'s `my_reviews` and `watch_review.py state`
    (write `Prior round: not on record.` if neither has it; never invent it);
    Bullet 3+ covers what changed since then and what was verified.
  - `re-approve`: `---`, heading, clickable URL, 1-sentence reminder of what
    the PR does, and why re-approval is needed.
- Findings, **Worth a human look (not staged)** (include only when any exist:
  medium-confidence 60-79 items, notable `filtered` items, and coverage caveats
  like no worktree, failed lens, or unread ticket), what others said (bots,
  tools, people; verified or not), CI notes, `Exercise:` if any, and the plan.

## Ask

Take a fresh snapshot of what the plan rests on every time you ask,
including again after "Run checks first", an edit or a re-dispatch
(`$SCRATCH` is an absolute temporary directory outside the repository):

```
python3 "<plugin-root>/scripts/ghreview.py" snapshot -R OWNER/REPO -n N --commit SHA --out "$SCRATCH/snap-N.json"
```

In a watch, the claim was `await`ed when the reviewer's report joined the
sign-off queue (watch-review's skill), not at its turn.

Ask about one PR per call: a blocking `AskUserQuestion` / `ask_question`,
header `#N RK` (e.g. `#1234 R2`, 12 characters at most where supported; fall back
to `#N` if longer); without the tool, ask in plain text and wait. Make the
question text self-contained so the modal always identifies whose PR it is,
which round, and what is planned (use `@<login>` alone when no display name):
`"<Author> (@<login>) | owner/repo#N (Round #K): <title> | <Verdict/Plan>. How would you like to proceed?"`
Options:
"Do the plan (Recommended)", one or two real alternatives (such as "Submit as
COMMENT" or "Approve without the nits"), "Run checks first" only when the
report has `Exercise:` and the PR is not a fork, and "Leave pending". Anything
else the user writes is an edit: restage or rewrite, show it again, ask again.

## Do it

The answer can come long after the question: proceed only where safe.

1. `python3 "<plugin-root>/scripts/ghreview.py" recheck -R OWNER/REPO -n N --snapshot "$SCRATCH/snap-N.json"`.
2. Apply the answer to what `valid` still allows, in `reference/followup.md`'s order:
   - `valid.submit`: `python3 "<plugin-root>/scripts/ghreview.py" submit -R OWNER/REPO -n N --commit SHA --event EVENT --body-file "$SCRATCH/body.txt" --expect-draft FP`,
     with FP the snapshot's `draft.fingerprint`, or `none` without a draft. Exit 3
     means the user edited the draft or it changed: it is theirs to submit.
   - each reply the plan posts (not one staged into the draft, which goes out
     with the submission), only if its thread is in `valid.replies`:
     `reply ... --post --expect-latest ID`, ID being that thread's entry in
     the snapshot's `threads`.
   - each thread in `valid.resolves`: `python3 "<plugin-root>/scripts/ghreview.py" resolve-thread -R OWNER/REPO -n N --thread-id PRRT_… --commit SHA --evidence-file FILE --expect-latest ID`.
   - `valid.comments`: `comment ... --body-file FILE --expect-latest ID|none [--in-reply-to ID]`,
     ID being the snapshot's `latest_conversation`.
3. What drifted (a moved head, a changed draft, a newer comment, or a staged
   reply whose thread moved, `stale_staged_replies`): dispatch a reviewer for
   just that, refreshing the draft first, then ask again.
4. A merge or close, or the user's own GitHub actions (`my_new_reviews`): one
   line, "Since you were asked: ...", and skip what it overtook.
5. Outside a watch, remove the review worktree:
   `python3 "<plugin-root>/scripts/review_worktree.py" remove -R OWNER/REPO -n N --all-heads`.
6. Report what was posted (with the review URL) in a 1-line closure naming the
   PR and author: `Done with owner/repo#N (<Author>): <action> - <review URL>.`
   (In a watch, append the next-PR or queue-empty look-ahead per
   `watch-review`.) Never call a pending review submitted. Then move to the
   next PR.

"Run checks first": run each proposed command through
`review_worktree.py run ... --approved "<their words>" -- CMD...` as
`reference/execution.md` says, hand `exit`, `tail` and `log` to a reviewer to
judge, then show the updated block and ask again.

"Leave pending" runs only `ghreview.py leave-pending -R OWNER/REPO -n N`, so
a later pass asks before replacing the draft, then prints step 6's 1-line
closure.

## Approvals

The event follows the verdict: ready-to-merge APPROVE, neutral COMMENT,
seriously-problematic REQUEST_CHANGES. An event the verdict does not map to,
other than COMMENT, needs `--user-decision "<the user's words>"`.

- APPROVE may be bare (no `--body-file`) or carry one short, specific line,
  never "LGTM". Use judgment: a note helps on a first look at a substantial
  change; a trivial change or a later round rarely needs one. Minor findings
  and concrete test gaps may ride on it as minor or `nit:`.
- The user's approval still stands (`gh pr view N -R OWNER/REPO --json latestReviews`)
  or was dismissed, and a new head with real changes reviewed clean:
  re-approve, bare unless a line adds something.
- A `re-approve` event: no re-review. Offer it bare or with a ready line such
  as "Re-approving after the base merge, diff unchanged." and submit on a yes.
