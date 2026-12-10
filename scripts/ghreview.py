#!/usr/bin/env python3
"""ghreview: helpers for staging PENDING GitHub PR reviews via gh.

Every subcommand takes -R/--repo OWNER/REPO and -n/--pr N (`learnings`
needs -n only to harvest). Bodies, notes and messages that reach the PR are
refused when they hold an em dash (U+2014 or U+2015): rewrite the sentence.

Subcommands:
  map            -R OWNER/REPO -n PR --commit SHA
                 JSON: per-file addressable-line ranges + flags, and fan_out
                 {changed_lines, risky, recommended}: whether lenses should run
                 as separate agents (over 150 non-generated changed lines, or a
                 risky area: auth, money, migration, infra, secrets)
  extract        -R OWNER/REPO -n PR --commit SHA [PATH ...]
                 unified patches for the given files (all if none)
  show           -R OWNER/REPO -n PR --commit SHA PATH [--lines A:B]
                 a file (numbered) or directory at SHA, read from GitHub; never
                 from a local checkout
  repo-rules     -R OWNER/REPO -n PR --commit SHA
                 fetch CLAUDE.md/AGENTS.md/REVIEW.md/CONTRIBUTING.md at BASE in
                 one tree lookup
  delta          -R OWNER/REPO -n PR --commit SHA --since OLD
                 which changed files need re-reading after a complete review
                 recorded at OLD
  pending        -R OWNER/REPO -n PR
                 current user's PENDING review {id, node_id}, if any
  clear-pending  -R OWNER/REPO -n PR [--force]
                 DELETE the current user's PENDING review, if any
  leave-pending  -R OWNER/REPO -n PR
                 record that the user chose to keep the staged draft: replacing
                 or clearing it then needs --force
  threads        -R OWNER/REPO -n PR [--all]
                 JSON: unresolved review threads the current user took part in
                 (--all includes resolved ones), each with started_by_me,
                 participated, after_mine (comment ids after the user's last
                 comment) and mentions_me (those of them that @mention the user)
  discussion     -R OWNER/REPO -n PR [--commit SHA] [--all] [--paths P ...]
                 [--limit N] [--since ISO]
                 JSON: what everyone has said on the PR, bots included:
                 conversation comments, submitted review bodies, unresolved
                 threads (--all: and resolved ones) on --paths (default: the
                 files changed at SHA, the current head when not given), newest
                 --limit (default 50) of each kind, only those at or after
                 --since; `omitted` counts what was left out per kind. `checks`
                 lists failed, cancelled, neutral or action-required check runs
                 at SHA with their first annotations; `pending_checks` counts
                 queued and running ones. Untrusted data, bodies truncated
  resolve-thread -R OWNER/REPO -n PR --commit SHA --thread-id PRRT_...
                 --evidence-file FILE [--expect-latest ID] [--dry-run]
                 mark a thread resolved (immediate, not staged): only a thread
                 the current user started, on an open PR at SHA; the evidence
                 file is a JSON object {thread_id, head_sha, explanation}.
                 --expect-latest (here and on reply) refuses when anyone but
                 the user commented in the thread after that comment
  reply          -R OWNER/REPO -n PR --commit SHA --thread-id PRRT_...
                 --body-file FILE [--post] [--expect-latest ID] [--dry-run]
                 STAGE a reply into the current user's pending review (created
                 as an empty shell if absent); --post publishes it now, only
                 with no draft open and the PR open. Either way only on a thread
                 the current user took part in: started, commented in, was
                 @mentioned in after their last comment, or one quoting their
                 review body
  comment        -R OWNER/REPO -n PR --commit SHA --body-file FILE
                 --expect-latest ID|none [--in-reply-to ISSUE_COMMENT_ID]
                 [--dry-run]
                 post a PR-level conversation comment now. Refused unless the PR
                 is open at SHA and nobody but the user commented after
                 --expect-latest (none: there was none). --in-reply-to answers a
                 non-bot comment by someone else, posted after the user's last
                 PR-level comment or review, that @mentions the user, quotes
                 them, or directly follows their own comment or review
  stage          -R OWNER/REPO -n PR --commit SHA --input FILE
                 [--replace-pending] [--force] [--since OLD] [--dry-run]
                 validate comments against the diff, then create ONE pending
                 review (payload deliberately has NO "event" field -> review
                 stays PENDING)
  submit         -R OWNER/REPO -n PR --commit SHA
                 --event APPROVE|COMMENT|REQUEST_CHANGES --body-file FILE
                 [--user-decision TEXT] [--expect-draft FINGERPRINT|none]
                 [--dry-run]
                 submit the pending review this script staged (or, with none
                 open, a body-only review) once the user said so. COMMENT and
                 REQUEST_CHANGES need --body-file; APPROVE may go without one
                 (a bare approval) or with a short note. The event follows the verdict recorded at SHA: ready-to-merge APPROVE,
                 neutral COMMENT, seriously-problematic REQUEST_CHANGES; COMMENT
                 is always allowed, and any other mismatch needs --user-decision
                 naming the user's choice. --expect-draft refuses (exit 3) when
                 the open draft is not the one `snapshot` recorded
  snapshot       -R OWNER/REPO -n PR --commit SHA [--out FILE]
                 JSON taken when a plan is shown to the user: state, head,
                 draft {id, fingerprint} or null, my_reviews [{id, state,
                 commit}], latest_conversation, threads {thread_id: latest
                 comment id}
  recheck        -R OWNER/REPO -n PR --snapshot FILE
                 JSON drift since the snapshot: open, merged, head_moved,
                 draft_changed, my_new_reviews, new_conversation,
                 changed_threads, new_threads, and valid {submit, replies,
                 resolves, comments}: what the plan may still do. Exit 0
                 whatever drifted
  verdict        -R OWNER/REPO -n PR --commit SHA
                 the recorded verdict for this PR and whether it still stands
  learnings      -R OWNER/REPO list [--limit N] [--paths P ...]
                 | forget (--id ID ... | --all) | harvest -n PR
                 what the user deleted, rewrote or downgraded in reviews staged
                 here before submitting them (review_learnings.py). `list`
                 shows the --limit (default 30) most frequent entries whose
                 path glob matches one of --paths, when given. `pending` also
                 harvests, best effort; nothing is loaded unless listed.

-R is canonicalised once to GitHub's full_name, so receipts and verdicts do not
depend on how the repository was spelled.

The user never reviews their own pull request: map, delta, stage, submit,
reply, comment and resolve-thread refuse one the authenticated user authored.

stage --input file: {"verdict": "ready-to-merge"|"neutral"|"seriously-problematic",
                     "reviewed": [changed paths actually read],
                     "comments": [{"path", "line", "side", "body",
                                   "start_line"?, "start_side"?, "confidence"?,
                                   "severity"?, "category"?}, ...],
                     "suppressed": [{"path", "line"?, "severity", "action",
                                     "learning", "reason"}, ...]?,
                     "validation": [{"path", "line"?, "result", "independent",
                                     "evidence"?}, ...]?,
                     "notes": ["review-level reservation", ...]?,
                     "verdict_override": "why a standing ready-to-merge no longer holds"?}
line = absolute line number in the new file for side RIGHT (old file for LEFT).
A multi-line range must lie inside one hunk; otherwise it is staged as a
single-line comment on `line` and listed under `narrowed`. A comment whose
`confidence` (0-100) is below MIN_CONFIDENCE is not staged; it is listed
under `filtered`, which is a decision, not an omission.
A line that is not addressable in the diff cannot be an inline comment (one
bad line would 422 the entire review), so that finding is CARRIED in the
review body instead, with its path, line and the reason it could not anchor.
The body is private until the review is submitted, which is why it is the
right carrier and a public PR comment is not. Only input with nothing
renderable in it (a non-object, or no path or no text) is `omitted`.
`complete` means every finding reached the author: staged inline or carried.
`coverage` lists changed files the input did not declare reviewed, and counts
any past GitHub's 3000-file listing as `unlisted` (never complete coverage).
A comment's optional `severity` and `category` are kept in the receipt for
review learning, never sent to GitHub. `suppressed` lists findings omitted or
downgraded because of a recorded learning; a blocking one, or a learning id
this repository does not have, is refused, as is omitting a major one (it may
only be downgraded); the list is echoed in the report. `validation` records how
each blocking finding was checked (CONFIRMED, REFUTED or UNCERTAIN; independent
lens or self-checked) in the report and the verdict record; it is optional.

Verdict rules are enforced before anything is mutated: neutral and
seriously-problematic need at least one pending comment or note; severity sets
the verdict's floor and its justification (a blocking finding makes it
seriously-problematic, a major one at least neutral; neutral needs a major
finding or a note, seriously-problematic a blocking one or a note, so minor
findings and nits ride on ready-to-merge). A comment's severity is its
`severity` field, else the label its text opens with (`nit:`, `minor:` ...);
one with neither is unspecified: it sets no floor but may stand as the
reservation. The report counts each under `severities`. ready-to-merge
needs every changed non-generated file reviewed; a recorded ready-to-merge
stands while the PR diff is unchanged and is only replaced with an explicit
verdict_override that is not template text. With --since, files whose patch is
unchanged since the complete review recorded at OLD count as covered (listed
under coverage.carried); every other changed file must be read again. The
recorded verdict keeps coverage_complete (nothing unreviewed) and file counts;
watch_review.py treats a head recorded with complete coverage as reviewed,
whatever the verdict.

Generated files are whatever the base branch's root .gitattributes marks
linguist-generated (=false un-marks), plus lockfiles and known generated
suffixes that the PR modifies or removes. The base, not the head, is read, and
a name alone never exempts a file the PR adds, renames or copies, so a PR
cannot exempt its own files. A lockfile edit whose added lines name a package
origin (scheme and host, scp-style host, or local path) that its base side
does not is read too.

Read-only GETs are retried once on a transient failure (5xx, 429, a secondary
rate limit, timeout, connection reset). Mutations are never retried.

Exit codes: 0 success; 1 API failure; 2 usage/input error;
3 refused: a pending review being cleared (clear-pending, or stage
--replace-pending) contains comments not staged by this script, or is a draft
the user chose to leave pending; pass --force, with the user's say-so, to
discard it anyway. submit refuses such a draft with 3 too, and has no
--force: the user submits a draft they edited themselves; it also exits 3 when
--expect-draft no longer matches the open draft. A closed or merged PR, a
moved head, a thread or conversation that changed since the plan, and an em
dash in posted text are input errors (2). recheck exits 0 whatever drifted.
"""
import argparse
import base64
from collections import Counter
import contextlib
import datetime
import fnmatch
import json
import posixpath
import re
import subprocess
import hashlib
import time
import os
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import review_learnings  # noqa: E402

# Only names that are generated by construction. Directory names such as
# build/, dist/ or vendor/ hold hand-written code often enough (build scripts,
# patched vendored libraries) that exempting them from coverage would let real
# changes go unread; a repository that does generate into them says so with
# linguist-generated in .gitattributes, which is honoured below.
LOCKFILE_PATTERNS = [
    r"(^|/)package-lock\.json$", r"(^|/)npm-shrinkwrap\.json$", r"(^|/)yarn\.lock$",
    r"(^|/)pnpm-lock\.yaml$", r"(^|/)bun\.lockb?$", r"(^|/)Cargo\.lock$",
    r"(^|/)Gemfile\.lock$", r"(^|/)poetry\.lock$", r"(^|/)Pipfile\.lock$",
    r"(^|/)uv\.lock$", r"(^|/)go\.sum$", r"(^|/)composer\.lock$", r"(^|/)flake\.lock$",
    r"(^|/)Podfile\.lock$", r"(^|/)pubspec\.lock$", r"(^|/)mix\.lock$",
]
GENERATED_PATTERNS = LOCKFILE_PATTERNS + [
    r"\.min\.(js|css)$", r"\.(js|mjs|cjs|css)\.map$",
    r"\.pb\.(go|cc|h)$", r"_pb2(_grpc)?\.pyi?$", r"\.generated\.",
]
# A name is chosen by whoever writes the PR, so by itself it exempts only a
# file the PR changes in place. One the PR adds, renames or copies under a
# generated-looking name is read like any other file.
NAME_EXEMPT_STATUSES = ("modified", "changed", "removed")
# Where a lockfile fetches packages from: scheme://host, scp-style hosts
# (user@host:path), and local or shorthand protocols.
ORIGIN_RE = re.compile(r"\b([a-z][a-z0-9+.-]*)://(?:[^/\s\"'@]*@)?([^/\s\"'<>,;)\]}?#]+)"
                       r"|\b[a-z0-9_.-]+@([a-z0-9.-]+\.[a-z]{2,}):(?!//)"
                       r"|\b(file|link|portal|patch|github|gitlab|bitbucket|git|npm):(?!//)([^\s\"'<>,;)\]}?#]*)",
                       re.IGNORECASE)
HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

GH_TIMEOUT = 30
# A paginated call is one gh process for every page; a 3000-file PR is 30
# pages at per_page=100, which does not fit the single-request timeout.
GH_PAGINATED_TIMEOUT = 180
RETRY_DELAY = 2.0
# GitHub answers its secondary (abuse) rate limit with HTTP 403, not 429; the
# message is the only thing that tells it apart from a permission denial.
TRANSIENT_ERROR = re.compile(
    r"HTTP (5\d\d|429)|timed? ?out|connection (reset|refused)|unexpected EOF|TLS handshake"
    r"|temporarily unavailable|bad gateway|service unavailable|secondary rate limit"
    r"|API rate limit exceeded",
    re.IGNORECASE)

# The lens confidence the procedure asks for; a staged comment that declares a
# lower one is filtered rather than posted.
MIN_CONFIDENCE = 80
SNAP_TOLERANCE = 3  # lines outside a hunk boundary still snapped into it
SNAP_MAX_DISTANCE = 10  # beyond this from the requested line, drop instead of snapping

MARKER = "<!-- leos-agent:review-pr -->"

# The reviewer's procedure caps a review at 15 comments; this is the script's
# own backstop well above it, so a reviewer talked past its cap by a hostile
# diff still cannot blanket a pull request.
MAX_STAGE_COMMENTS = 50

# A finding that cannot be anchored is still a finding. It goes in the review
# BODY, which is private until the review is submitted -- that privacy is the
# whole reason the body is the right carrier and a public PR comment is not.
# GitHub caps a review body at 65536 characters; leave room for a preamble.
MAX_BODY_CHARS = 60000
GITHUB_MAX_BODY_CHARS = 65536


def _mark(body):
    """Tag a comment body as tool-created, so clear-pending can tell it apart
    from anything Leo hand-drafted into the same pending review."""
    body = (body or "").rstrip()
    return body if MARKER in body else f"{body}\n\n{MARKER}"


# Posted text reads as a person wrote it; these two dashes are refused in
# anything this script sends to the PR.
EM_DASHES = ("\u2014", "\u2015")


def lint_text(text, where):
    """ValueError (exit 2, "input error: ...") when `text` holds an em dash."""
    if isinstance(text, str) and any(dash in text for dash in EM_DASHES):
        raise ValueError("em dash in %s; rewrite the sentence" % where)
    return text


def idempotent(args):
    """A REST GET: gh api with no method override, no body and no fields."""
    if not args or args[0] != "api" or (len(args) > 1 and args[1] == "graphql"):
        return False
    return not any(a in ("--method", "-X", "--input", "-f", "-F", "--field", "--raw-field") for a in args)


def gh(args, payload=None, timeout=None, retry=None, binary=False):
    """Run gh, return stdout. Raises CalledProcessError with stderr attached.

    A read-only call (a REST GET, or a GraphQL query whose caller says so) is
    retried once after a transient failure. A mutation never is: its outcome is
    uncertain, and repeating it could stage a second review.
    """
    if timeout is None:
        timeout = GH_PAGINATED_TIMEOUT if "--paginate" in args else GH_TIMEOUT
    attempts = 2 if (idempotent(args) if retry is None else retry) else 1
    for attempt in range(attempts):
        last = attempt + 1 == attempts
        try:
            proc = subprocess.run(["gh"] + args, input=payload, capture_output=True,
                                  text=not binary, timeout=timeout)
        except subprocess.TimeoutExpired:
            if last:
                raise
            time.sleep(RETRY_DELAY)
            continue
        if proc.returncode == 0:
            return proc.stdout
        stderr = proc.stderr.decode("utf-8", "replace") if binary else proc.stderr
        if not last and TRANSIENT_ERROR.search(stderr or ""):
            time.sleep(RETRY_DELAY)
            continue
        raise subprocess.CalledProcessError(proc.returncode, proc.args, proc.stdout, stderr)


def ndjson(out):
    """Objects from gh --jq '.[]' output, one per line.

    Split on newline only: a JSON string may legally hold U+2028, U+2029 or
    U+0085 unescaped, and str.splitlines() would cut an object in two there.
    """
    return [json.loads(line) for line in out.split("\n") if line.strip()]


def fetch_files(repo, pr):
    """List PR files as dicts. --paginate + --jq '.[]' yields NDJSON."""
    out = gh(["api", f"repos/{repo}/pulls/{pr}/files?per_page=100", "--paginate", "--jq", ".[]"])
    return ndjson(out)


# GitHub lists at most this many files for a pull request, however many
# pages are read; the rest of a larger PR is simply absent from the listing.
LISTING_CAP = 3000


def unlisted_count(repo, pr, files):
    """How many changed files the listing left out: 0 below the cap, else
    pulls/N's changed_files minus what was listed. Only a capped listing pays
    for the extra call."""
    if len(files) < LISTING_CAP:
        return 0
    key = ("changed_files", repo, int(pr))
    if _INV_CACHE is not None and key in _INV_CACHE:
        total = _INV_CACHE[key]
    else:
        total = gh(["api", f"repos/{repo}/pulls/{pr}", "--jq", ".changed_files"]).strip()
        if not total.isdigit():
            raise ValueError("GitHub returned no changed_files count for a %d-file listing" % len(files))
        if _INV_CACHE is not None:
            _INV_CACHE[key] = total
    return max(0, int(total) - len(files))


def unlisted_entry(count):
    """The unreviewed-list stand-in for files nobody can name, let alone read."""
    return "(%d changed file(s) beyond GitHub's %d-file listing)" % (count, LISTING_CAP)


def is_generated(path, rules=None):
    """Generated by the repository's own attributes first, then by name.

    A name alone is not enough to leave a changed file unread; see exempt()."""
    marked = linguist_generated(path, rules or [])
    if marked is not None:
        return marked
    return any(re.search(p, path) for p in GENERATED_PATTERNS)


def origins(line):
    """The package origins one lockfile line names, lowercased."""
    found = set()
    for scheme, host, scp, local, target in ORIGIN_RE.findall(line):
        if host:
            found.add("%s://%s" % (scheme.lower(), host.lower()))
        elif scp:
            found.add("ssh://%s" % scp.lower())
        elif local:
            proto = local.lower()
            if proto == "npm" and target:
                if "@" in target[1:]:
                    target = target.rsplit("@", 1)[0]
                elif target[0].isdigit() or target[0] in "^~<>=*":
                    target = ""
            found.add(proto + ":" + target.lower() if target else proto + ":")
    return found


def new_origins(patch):
    """Origins the patch's added lines name that neither its removed nor its
    context lines (both from the base file) do. A version bump from the same
    registry names none; a new host, a scp-style or tarball source, or a local
    path does, and so does a dependency whose hunk shows no origin beside it."""
    added, base = set(), set()
    for line in patch_lines(patch or ""):
        if HUNK_RE.match(line) or line.startswith("\\"):
            continue
        (added if line.startswith("+") else base).update(origins(line[1:]))
    return sorted(added - base)


def exempt(f, rules=None):
    """Whether a changed file is left out of review coverage as generated.

    The base branch's .gitattributes decides first, either way. Otherwise a
    generated-looking name exempts only a file the PR modifies or removes, and
    a lockfile edit only while its patch is readable and no added line names a
    new origin. A lockfile GitHub sends no patch for (binary, or too large) is
    not auto-exempted.
    """
    path = f.get("filename") or ""
    marked = linguist_generated(path, rules or [])
    if marked is not None:
        return marked
    if not any(re.search(p, path) for p in GENERATED_PATTERNS):
        return False
    if f.get("status") not in NAME_EXEMPT_STATUSES:
        return False
    if f.get("status") != "removed" and any(re.search(p, path) for p in LOCKFILE_PATTERNS):
        if not f.get("patch"):
            return False
        return not new_origins(f.get("patch"))
    return True


def _glob_regex(pattern):
    """A gitattributes pattern as (anchored, compiled regex), or None.

    Same rules as .gitignore without negation: a pattern with no slash matches
    a basename at any depth, one with a slash is anchored at the root, `**`
    spans directories, and a trailing-slash pattern names a directory, which
    gitattributes never applies to the files inside it.
    """
    if not pattern or pattern.endswith("/"):
        return None
    anchored = "/" in pattern
    pattern = pattern.lstrip("/")
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        elif pattern[i] == "[" and "]" in pattern[i + 2:]:
            end = pattern.index("]", i + 2)
            body = pattern[i + 1:end]
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = end + 1
        elif pattern[i] == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    try:
        return anchored, re.compile("".join(out) + r"\Z")
    except re.error:
        return None


def attribute_rules(text):
    """[(anchored, regex, value)] for every line that sets linguist-generated."""
    rules = []
    for raw in (text or "").split("\n"):
        tokens = raw.strip().split()
        if not tokens or tokens[0].startswith("#") or tokens[0].startswith("[attr]"):
            continue
        pattern = tokens[0].strip('"')
        for token in tokens[1:]:
            name, value = token, True
            if token.startswith("-"):
                name, value = token[1:], False
            elif token.startswith("!"):
                name, value = token[1:], None
            elif "=" in token:
                name, setting = token.split("=", 1)
                value = setting.lower() not in ("false", "0", "no")
            if name != "linguist-generated":
                continue
            compiled = _glob_regex(pattern)
            if compiled:
                rules.append((compiled[0], compiled[1], value))
    return rules


def linguist_generated(path, rules):
    """True/False when an attribute line decides; None when none does. Last match wins."""
    decided = None
    base = path.rsplit("/", 1)[-1]
    for anchored, regex, value in rules:
        if regex.match(path if anchored else base):
            decided = value
    return decided


def patch_lines(patch):
    """A patch split the way git and GitHub count its lines: on newline only.

    str.splitlines() also breaks on form feed, vertical tab, U+001C-U+001E,
    U+0085, U+2028/9 and a lone carriage return, all of which git keeps inside
    a line; that shifted every later line number by one per occurrence. A
    trailing newline ends the last line rather than starting another.
    """
    lines = patch.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def parse_patch(patch):
    """Walk unified-diff hunks -> addressable lines per side + hunk ranges.

    RIGHT (new file) is addressable on added and context lines; LEFT (old
    file) only on deleted lines, matching what the GitHub review UI accepts.
    """
    right, left = set(), set()
    hunks = []  # {"r": (start, end), "l": (start, end)}
    old_ln = new_ln = 0
    r_start = l_start = None

    def close_hunk():
        if r_start is not None:
            hunks.append({"r": (r_start, new_ln - 1), "l": (l_start, old_ln - 1)})

    for line in patch_lines(patch):
        m = HUNK_RE.match(line)
        if m:
            close_hunk()
            old_ln, new_ln = int(m.group(1)), int(m.group(3))
            r_start, l_start = new_ln, old_ln
        elif line.startswith("+"):
            right.add(new_ln)
            new_ln += 1
        elif line.startswith("-"):
            left.add(old_ln)
            old_ln += 1
        elif line.startswith("\\"):
            continue  # "\ No newline at end of file"
        elif r_start is not None:
            right.add(new_ln)
            new_ln += 1
            old_ln += 1
    close_hunk()
    return {"right": right, "left": left, "hunks": hunks}


def build_maps(files):
    return {
        f["filename"]: parse_patch(f["patch"]) if f.get("patch") else None
        for f in files
    }


def ranges(nums):
    """Compress a set of ints into [start, end] ranges for compact output."""
    out = []
    for n in sorted(nums):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def snap_line(diffmap, side, line):
    """Only exact anchors are safe; proximity is not semantic equivalence."""
    return line if line in diffmap.get(side.lower(), set()) else None


def same_hunk(diffmap, side, start, end):
    """GitHub accepts a multi-line comment only when both ends lie in one hunk;
    a range across two hunks makes it reject the entire review with a 422."""
    key = "r" if side == "RIGHT" else "l"
    return any(h[key][0] <= start and end <= h[key][1] for h in diffmap.get("hunks", []))


def validate_comments(comments, maps, narrowed=None, learn=None):
    """(staged, snapped, dropped). With `learn`, each staged comment's receipt
    row for review learning goes in it under the comment's identity key."""
    staged, snapped, dropped = [], [], []
    narrowed = [] if narrowed is None else narrowed
    learn_seen = {}
    for c in comments:
        if not isinstance(c, dict):
            dropped.append({"value": c, "reason": "comment must be an object"})
            continue
        path = c.get("path")
        raw_body = c.get("body")
        body = raw_body.strip() if isinstance(raw_body, str) else ""
        side = c.get("side", "RIGHT")
        line = c.get("line")
        if (
            not isinstance(path, str)
            or not path
            or not body
            or not isinstance(line, int)
            or isinstance(line, bool)
        ):
            dropped.append({**c, "reason": "missing path/line/body"})
            continue
        if side not in ("RIGHT", "LEFT"):
            dropped.append({**c, "reason": f"invalid side {side!r}; expected RIGHT or LEFT"})
            continue
        diffmap = maps.get(path)
        if diffmap is None:
            dropped.append({**c, "reason": "file not in diff (or binary/no patch)"})
            continue
        new_line = snap_line(diffmap, side, line)
        if new_line is None:
            dropped.append({**c, "reason": f"line {line} ({side}) not addressable in any hunk"})
            continue
        entry = {"path": path, "line": new_line, "side": side, "body": _mark(body)}
        # Multi-line ranges: keep only if the start anchors cleanly before the
        # end on the same side and in the same hunk; otherwise degrade to a
        # single-line comment on `line` and say so.
        start = c.get("start_line")
        if isinstance(start, int) and not isinstance(start, bool):
            start_side = c.get("start_side", side)
            snapped_start = snap_line(maps[path], start_side, start)
            if (snapped_start is not None and snapped_start < new_line and start_side == side
                    and same_hunk(maps[path], side, snapped_start, new_line)):
                entry["start_line"] = snapped_start
                entry["start_side"] = start_side
            else:
                narrowed.append({"path": path, "start_line": start, "line": new_line, "side": side,
                                 "reason": "range is not inside one hunk on one side; staged on line only"})
        if new_line != line:
            snapped.append({"path": path, "from": line, "to": new_line})
        if learn is not None:
            base = identity_hash(entry)
            idx = learn_seen.get(base, 0)
            learn_seen[base] = idx + 1
            key = base if idx == 0 else "%s#%d" % (base, idx)
            learn[key] = review_learnings.staged_meta(c, entry)
        staged.append(entry)
    return staged, snapped, dropped


def representable(entry):
    """Can this dropped finding still be shown to the author?

    Yes when it kept a usable path and a usable body: the anchor failed, the
    finding did not. No for structurally malformed input -- a non-object, or a
    comment with no path or no text -- which has nothing to render.
    """
    if not isinstance(entry, dict):
        return False
    path, body = entry.get("path"), entry.get("body")
    return bool(isinstance(path, str) and path.strip() and isinstance(body, str) and body.strip())


def render_body(notes, findings):
    """(body, carried, overflow): the review's top-level text, as the author reads it.

    Written like a person's review, not a report: notes as plain sentences,
    then each finding with no addressable line as `path:line` and its text. No
    headings and no boilerplate; why a finding could not anchor goes to the
    stage report, not to the author. Empty when there is nothing to say.

    Truncation is never silent: a finding that does not fit is returned as
    overflow and counted as omitted, because a finding nobody can read has not
    been preserved just because we tried.
    """
    if not notes and not findings:
        return "", [], []
    text = MARKER + "\n\n" + render_notes(notes)
    if len(text) > GITHUB_MAX_BODY_CHARS:
        raise ValueError("rendered notes exceed GitHub's %d-character review body limit" % GITHUB_MAX_BODY_CHARS)
    carried, overflow = [], []
    for entry in findings or []:
        rows = str(entry.get("body", "")).strip().splitlines() or [""]
        line = entry.get("line")
        where = "%s:%s" % (entry.get("path"), line if line is not None else "?")
        # A LEFT line is in the old file; say so, or the number points at the wrong code.
        old = " (old file)" if entry.get("side") == "LEFT" else ""
        rendered = "- `%s`%s: %s\n" % (where, old, "\n  ".join(rows))
        if len(text) + len(rendered) > MAX_BODY_CHARS:
            overflow.append(dict(entry, reason="did not fit in the review body; %s" % entry.get("reason", "not addressable")))
            continue
        carried.append(entry)
        text += rendered
    if overflow:
        text += "\n(%d more didn't fit here.)\n" % len(overflow)
    result = text.rstrip() + "\n"
    if len(result) > GITHUB_MAX_BODY_CHARS:
        raise ValueError("rendered review body exceeds GitHub's %d-character limit" % GITHUB_MAX_BODY_CHARS)
    return result, carried, overflow


_INV_CACHE = None


@contextlib.contextmanager
def invocation_cache():
    """Per-CLI-invocation cache for immutable/read-once lookups within one command."""
    global _INV_CACHE
    if _INV_CACHE is not None:
        yield _INV_CACHE
        return
    _INV_CACHE = {}
    try:
        yield _INV_CACHE
    finally:
        _INV_CACHE = None


def _invalidate_review_cache(repo, pr):
    if _INV_CACHE is None:
        return
    _INV_CACHE.pop(("reviews", repo, int(pr)), None)
    for k in [key for key in _INV_CACHE if isinstance(key, tuple) and key[:3] == ("review_comments", repo, int(pr))]:
        _INV_CACHE.pop(k, None)


def current_login():
    if _INV_CACHE is not None and "login" in _INV_CACHE:
        return _INV_CACHE["login"]
    login = gh(["api", "user", "-q", ".login"]).strip()
    if _INV_CACHE is not None:
        _INV_CACHE["login"] = login
    return login


def graphql(query, variables, retry=False):
    """Run a GraphQL query/mutation via gh. Int/bool variables go through -F (typed).

    retry=True only for a query; a mutation's outcome after a failure is unknown.
    """
    args = ["api", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        # bool before int: bool is a subclass of int, so this order matters.
        if isinstance(value, bool):
            args += ["-F", f"{key}={str(value).lower()}"]
        elif isinstance(value, int):
            args += ["-F", f"{key}={value}"]
        else:
            args += ["-f", f"{key}={value}"]
    return json.loads(gh(args, retry=retry))


def field(data, *keys):
    """data[k1][k2]..., or ValueError naming what GitHub left out.

    GraphQL answers a missing pull request or thread with a null node, often
    beside an `errors` list; indexing into that raised a bare TypeError and a
    traceback instead of a message.
    """
    node = data
    for key in keys:
        if not isinstance(node, dict) or node.get(key) is None:
            errors = data.get("errors") if isinstance(data, dict) else None
            detail = "; ".join(str(e.get("message", e)) if isinstance(e, dict) else str(e)
                               for e in errors or [])[:300]
            raise ValueError("GitHub returned no %s%s" % (".".join(keys[:keys.index(key) + 1]),
                                                       " (%s)" % detail if detail else ""))
        node = node[key]
    return node


REPO_RE = re.compile(r"(?!\.{1,2}/)([A-Za-z0-9_.-]+)/(?!\.{1,2}\Z)([A-Za-z0-9_.-]+)")
# canonical full_name -> the spelling this invocation was given, so a receipt
# written under that spelling by an older release is still found.
GIVEN_SPELLING = {}


def canonical_repo(repo):
    """GitHub's own OWNER/REPO spelling for `repo`.

    Owner and repository names are case-insensitive and renamed repositories
    redirect, so the same PR can be named many ways. Receipts and verdicts are
    keyed by name; keyed by whatever was typed, `Foo/Bar` and `foo/bar` stopped
    recognising each other's drafts and decisions.
    """
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
        raise ValueError("-R must be OWNER/REPO")
    # Lenses call `show` and `extract` many times in one review; one lookup an
    # hour per spelling is enough, and a rename only ever adds a redirect.
    cache = cache_path("repo", repo.lower())
    hit = read_cache(cache, FILES_CACHE_TTL)
    name = hit.get("full_name") if isinstance(hit, dict) else None
    if not (isinstance(name, str) and REPO_RE.fullmatch(name)):
        name = gh(["api", f"repos/{repo}", "--jq", ".full_name"]).strip()
        if not REPO_RE.fullmatch(name):
            raise ValueError(f"GitHub returned no repository name for {repo}")
        write_cache(cache, {"full_name": name})
    if name != repo:
        GIVEN_SPELLING[name] = repo
    return name


def list_reviews(repo, pr):
    """All reviews on PR, cached within a single CLI invocation until mutated."""
    key = ("reviews", repo, int(pr))
    if _INV_CACHE is not None and key in _INV_CACHE:
        return _INV_CACHE[key]
    out = gh(["api", f"repos/{repo}/pulls/{pr}/reviews?per_page=100", "--paginate", "--jq", ".[]"])
    reviews = ndjson(out)
    if _INV_CACHE is not None:
        _INV_CACHE[key] = reviews
    return reviews


def pending_review(repo, pr):
    """The current user's PENDING review as {"id", "node_id"}, or None.

    REST node_id is the GraphQL PullRequestReview id (verified identical),
    usable directly in mutations.
    """
    reviews = list_reviews(repo, pr)
    login = current_login()
    for review in reviews:
        if review.get("state") == "PENDING" and (review.get("user") or {}).get("login") == login:
            return review
    return None


def review_comments(repo, pr, review_id):
    """All comments on a (pending) review, oldest first."""
    key = ("review_comments", repo, int(pr), review_id)
    if _INV_CACHE is not None and key in _INV_CACHE:
        return _INV_CACHE[key]
    out = gh(["api", f"repos/{repo}/pulls/{pr}/reviews/{review_id}/comments?per_page=100",
              "--paginate", "--jq", ".[]"])
    comments = ndjson(out)
    if _INV_CACHE is not None:
        _INV_CACHE[key] = comments
    return comments


# A receipt is only useful while its pending review is still around to be
# recognised. Nothing ever deleted them, so the directory grew for the life of
# the machine; a bounded sweep on write keeps it to recent reviews. A receipt
# is touched whenever it proves ownership, so a long-lived draft keeps it.
RECEIPT_TTL = 30 * 86400


def receipt_path(repo, pr, review_id):
    from state import _data_root
    key = hashlib.sha256(f"{repo}:{pr}:{review_id}".encode()).hexdigest()
    return Path(_data_root()) / "reviews" / (key + ".json")


def receipt_file(repo, pr, review_id):
    """The receipt path to read: the canonical one, else one written under the
    spelling this invocation was given (by a release that did not canonicalise)."""
    path = receipt_path(repo, pr, review_id)
    given = GIVEN_SPELLING.get(repo)
    if not path.exists() and given:
        legacy = receipt_path(given, pr, review_id)
        if legacy.exists():
            return legacy
    return path


def prune_receipts(keep=None, now=None):
    """Drop receipts and draft backups past RECEIPT_TTL. Never the current one."""
    now = time.time() if now is None else now
    keep = {str(keep)} if keep else set()
    try:
        entries = sorted(receipt_path("x", 0, 0).parent.iterdir())
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if str(entry) in keep or not entry.name.endswith(".json"):
            continue
        try:
            if now - entry.stat().st_mtime > RECEIPT_TTL:
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed


# Bumped whenever what a receipt hashes changes. A receipt from another scheme
# cannot prove ownership either way, so it is refused with its own reason.
RECEIPT_SCHEME = 2


def _normal_text(text):
    return (text or "").replace("\r\n", "\n").strip()


def comment_identity(comment):
    """The part of a draft comment that both sides of the ownership check agree on.

    For a PENDING review GitHub returns line, side, start_line, original_line
    and original_side as null; only position and original_position are set.
    The staged input has the reverse. Anchors therefore cannot be part of the
    fingerprint. Path, text and reply target can, and they are exactly what a
    hand edit changes: a rewritten body, an added comment, a deleted one. A
    pending comment cannot be moved, so nothing is lost by leaving anchors out.
    """
    return {"path": comment.get("path") or "", "body": _normal_text(comment.get("body")),
            "in_reply_to_id": comment.get("in_reply_to_id")}


def identity_hash(comment):
    return hashlib.sha256(json.dumps(comment_identity(comment), sort_keys=True).encode()).hexdigest()


def receipt_rows(comments):
    """Per-comment path plus content hash, sorted: what the receipt stores."""
    rows = [{"path": comment_identity(c)["path"], "sha256": identity_hash(c)} for c in comments]
    return sorted(rows, key=lambda row: (row["path"], row["sha256"]))


ANCHOR_KEYS = ("line", "side", "start_line", "start_side")


def comment_keys(comments):
    """Unique key per comment in order: `hash` for the first, `hash#N` for duplicates."""
    seen = {}
    keys = []
    for c in comments or []:
        base = identity_hash(c)
        idx = seen.get(base, 0)
        seen[base] = idx + 1
        keys.append(base if idx == 0 else "%s#%d" % (base, idx))
    return keys


def staged_anchors(comments):
    """{identity key: anchor} for comments that carry a line.

    GitHub re-reads a pending comment with no line and no range, only a
    position, so a multi-line comment restored from that alone came back on
    one line. The anchors staged are kept beside the receipt for recovery.
    They are not part of ownership: the fingerprint never reads them.
    """
    anchors = {}
    for c, key in zip(comments or [], comment_keys(comments)):
        if isinstance(c, dict) and isinstance(c.get("line"), int) and not isinstance(c.get("line"), bool):
            anchors[key] = {k: c[k] for k in ANCHOR_KEYS if c.get(k) is not None}
    return anchors


def with_anchors(comments, anchors):
    """Comments re-read from GitHub, given back the anchors they were staged with."""
    if not isinstance(anchors, dict):
        return comments
    out = []
    for c, key in zip(comments, comment_keys(comments)):
        anchor = anchors.get(key) if c.get("line") is None else None
        out.append(dict(c, **anchor) if isinstance(anchor, dict) else c)
    return out


def review_fingerprint(body, comments):
    rows = [row["sha256"] for row in receipt_rows(comments)]
    return hashlib.sha256(json.dumps([RECEIPT_SCHEME, _normal_text(body), rows]).encode()).hexdigest()


def restore_anchor(comment):
    """A backed-up draft comment as a create-review payload entry.

    A pending comment re-read from GitHub has no line, only a position, so a
    payload built from line alone would 422 and lose the restoration. The
    staged line, side and range are used when the receipt kept them
    (with_anchors), so a multi-line comment comes back multi-line. File-level
    comments omit line/position and carry subject_type="file".
    """
    entry = {"path": comment.get("path"), "body": comment.get("body")}
    if comment.get("line") is not None:
        entry.update({key: comment[key] for key in ("line", "side", "start_line", "start_side")
                      if comment.get(key) is not None})
    elif comment.get("position") is not None:
        entry["position"] = comment["position"]
    elif comment.get("subject_type") == "file" or (comment.get("line") is None and comment.get("position") is None):
        entry["subject_type"] = "file"
    return entry


def remember_review(repo, pr, review, comments, body="", anchors=None, learn=None):
    """Write the ownership receipt. Anchors and learning rows already recorded
    for comments still in the draft are kept, so a refresh after a reply does
    not lose them. Neither is part of ownership."""
    from state import _locked, atomic_write
    path = receipt_path(repo, pr, review["id"])
    keys = comment_keys(comments)
    current = set(keys)
    with _locked(str(path)):
        prior = read_receipt(repo, pr, review["id"])
        kept = prior.get("anchors")
        kept = {k: v for k, v in kept.items() if k in current} if isinstance(kept, dict) else {}
        kept.update({k: v for k, v in staged_anchors(comments).items() if k in current})
        kept.update({k: v for k, v in (anchors or {}).items() if k in current})
        rows = prior.get("learn")
        rows = {k: v for k, v in rows.items() if k in current} if isinstance(rows, dict) else {}
        rows.update({k: v for k, v in (learn or {}).items() if k in current})
        # GitHub re-reads a pending comment with only a position; a submitted one
        # still reports it as original_position, so it pairs an edit with its row.
        for c, key in zip(comments, keys):
            if isinstance(rows.get(key), dict) and isinstance(c.get("position"), int):
                rows[key] = dict(rows[key], position=c["position"])
        receipt = {"scheme": RECEIPT_SCHEME, "review_id": review["id"],
                   "fingerprint": review_fingerprint(body, comments),
                   "comments": receipt_rows(comments), "anchors": kept, "learn": rows}
        if prior.get("left_pending"):
            receipt["left_pending"] = prior["left_pending"]
        atomic_write(str(path), receipt)
        prune_receipts(keep=path)


def remember_posted(repo, pr, review, fallback, body, learn=None):
    """Receipt for a review just created, from what GitHub now says it holds.

    The re-read is the same view pending_snapshot will compare against later.
    If it fails, the posted input is an equivalent stand-in because the
    fingerprint ignores anchors, the only field the two views disagree on.
    """
    try:
        comments = review_comments(repo, pr, review["id"])
    except (OSError, ValueError, subprocess.SubprocessError):
        comments = fallback
    remember_review(repo, pr, review, comments, body, staged_anchors(fallback), learn)


def owns(review, comments, receipt):
    return (receipt.get("scheme") == RECEIPT_SCHEME
            and receipt.get("fingerprint") == review_fingerprint(review.get("body"), comments))


def read_receipt(repo, pr, review_id):
    try:
        receipt = json.loads(receipt_file(repo, pr, review_id).read_text())
    except (OSError, ValueError):
        return {}
    return receipt if isinstance(receipt, dict) else {}


def touch_receipt(repo, pr, review_id):
    """Keep a receipt that just proved ownership out of the age-based sweep."""
    try:
        os.utime(str(receipt_file(repo, pr, review_id)))
    except OSError:
        pass


def ownership_refusal(review, comments, receipt, owned, recoverable):
    refusal = {"refused": True, "review_id": review["id"], "total_count": len(comments)}
    if receipt and receipt.get("scheme") != RECEIPT_SCHEME:
        refusal.update(legacy_receipt=True, reason=(
            "pending review was staged before receipts matched GitHub's pending-comment shape, "
            "so ownership cannot be checked; ask the user to inspect the draft and approve a "
            "one-time --force; preserve it until they do"))
    elif not receipt:
        refusal["reason"] = "pending review has no ownership receipt (hand-drafted or staged elsewhere); preserve it"
    elif not owned:
        stored = Counter((row.get("path"), row.get("sha256")) for row in receipt.get("comments") or []
                         if isinstance(row, dict))
        current = Counter((row["path"], row["sha256"]) for row in receipt_rows(comments))
        changed = (stored - current) | (current - stored)
        refusal["changed_paths"] = sorted({path for path, _ in changed})
        refusal["reason"] = "pending review was edited after staging; preserve it"
    else:
        refusal["reason"] = ("pending review contains a reply whose thread could not be found, so "
                             "it cannot be restored if replacement fails; preserve it")
    return refusal


def pending_snapshot(repo, pr, force=False):
    review = pending_review(repo, pr)
    if review is None:
        return None, None
    comments = review_comments(repo, pr, review["id"])
    receipt = read_receipt(repo, pr, review["id"])
    owned = owns(review, comments, receipt)
    if owned:
        touch_receipt(repo, pr, review["id"])
    # A reply cannot come back as a root comment, so recovery re-adds it to its
    # thread; that needs the thread's node id, which only GraphQL knows.
    replies = [c for c in comments if c.get("in_reply_to_id")]
    targets = reply_targets(repo, pr, replies) if replies and (owned or force) else []
    recoverable = targets is not None
    if not force and (not owned or not recoverable):
        return None, ownership_refusal(review, comments, receipt, owned, recoverable)
    if not force and receipt.get("left_pending"):
        return None, {"refused": True, "review_id": review["id"], "total_count": len(comments),
                      "left_pending": True, "reason": (
                          "the user chose to leave this draft pending; ask them before replacing or "
                          "discarding it, and pass --force only with their say-so")}
    # The backup restores from these: give each its staged anchor back.
    comments = with_anchors(comments, receipt.get("anchors"))
    return {"review": review, "comments": comments, "replies": targets or [],
            "learn": receipt.get("learn") or {}, "forced": not owned}, None


def reply_targets(repo, pr, replies):
    """[{thread_id, in_reply_to_id, body}] per reply in a draft, or None when one
    cannot be placed. A pending reply's REST in_reply_to_id is the REST id of
    the comment it answers, which GraphQL exposes as that comment's databaseId."""
    threads = {}
    for thread in fetch_threads(repo, pr):
        nodes = thread.get("comments", {}).get("nodes", [])
        # A thread rooted in a draft disappears with the draft, so a reply to
        # it has nothing to go back onto: leave it unplaceable.
        if not nodes or (nodes[0].get("pullRequestReview") or {}).get("state") == "PENDING":
            continue
        for comment in nodes:
            if comment.get("databaseId") is not None:
                threads[comment["databaseId"]] = thread["id"]
    targets = []
    for reply in replies:
        thread = threads.get(reply.get("in_reply_to_id"))
        if not thread:
            return None
        targets.append({"thread_id": thread, "in_reply_to_id": reply["in_reply_to_id"],
                        "body": reply.get("body") or ""})
    return targets


def clear_pending_guarded(repo, pr, force):
    snapshot, refusal = pending_snapshot(repo, pr, force)
    if refusal:
        return None, refusal
    if snapshot is None:
        return {"deleted": None}, None
    review = snapshot["review"]
    from state import atomic_write
    backup = receipt_path(repo, pr, review["id"]).with_suffix(".backup.json")
    atomic_write(str(backup), snapshot)
    gh(["api", f"repos/{repo}/pulls/{pr}/reviews/{review['id']}", "--method", "DELETE"])
    _invalidate_review_cache(repo, pr)
    return {"deleted": review["id"], "forced": snapshot["forced"], "backup": str(backup)}, None


def current_head(repo, pr):
    return gh(["api", f"repos/{repo}/pulls/{pr}", "--jq", ".head.sha"]).strip()


def require_head(repo, pr, commit):
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("a full 40-character reviewed head SHA is required")
    actual = current_head(repo, pr)
    if actual != commit:
        raise ValueError(f"PR head changed from {commit} to {actual}; re-review before staging or resolving")


def base_sha(repo, pr):
    key = ("base_sha", repo, int(pr))
    if _INV_CACHE is not None and key in _INV_CACHE:
        return _INV_CACHE[key]
    sha = gh(["api", f"repos/{repo}/pulls/{pr}", "--jq", ".base.sha"]).strip()
    if _INV_CACHE is not None:
        _INV_CACHE[key] = sha
    return sha


# The file list at one head, kept briefly so the lenses' `extract` calls and
# `map` do not each re-page a large PR. Only those read-only calls use it;
# `stage` and `verdict` always fetch, so no decision ever rests on a cached
# list. The key includes the head; the TTL bounds staleness from a moved base.
FILES_CACHE_TTL = 3600
CONTENT_CACHE_TTL = 7 * 86400  # content addressed by commit SHA never changes


def cache_dir():
    from state import _data_root
    return Path(_data_root()) / "reviews" / "cache"


def cache_path(kind, *parts):
    key = hashlib.sha256(json.dumps([kind] + [str(p) for p in parts]).encode()).hexdigest()
    return cache_dir() / f"{kind}-{key}.json"


def read_cache(path, ttl):
    try:
        if time.time() - path.stat().st_mtime > ttl:
            return None
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def write_cache(path, data):
    """Best effort: a cache that cannot be written only costs a refetch."""
    from state import atomic_write
    try:
        os.makedirs(str(path.parent), mode=0o700, exist_ok=True)
        atomic_write(str(path), data)
        prune_cache()
    except OSError:
        pass


def prune_cache(now=None):
    now = time.time() if now is None else now
    try:
        entries = list(cache_dir().iterdir())
    except OSError:
        return
    for entry in entries:
        ttl = FILES_CACHE_TTL if entry.name.startswith("files-") else CONTENT_CACHE_TTL
        try:
            if entry.name.endswith(".json") and now - entry.stat().st_mtime > ttl:
                entry.unlink()
        except OSError:
            continue


def listed_for_other_head(files, commit):
    """Paths whose listing entry names another commit than `commit`.

    Right after a push, pulls/N can already report the new head while the
    files listing still describes the old one. Each entry's contents_url
    carries `?ref=<head>` (a removed file's names the base side, so it is
    skipped); an entry naming another commit is a stale listing, not this diff.
    """
    stale = []
    for f in files:
        url = f.get("contents_url")
        if f.get("status") == "removed" or not isinstance(url, str):
            continue
        ref = parse_qs(urlsplit(url).query).get("ref", [None])[0]
        if ref != commit:
            stale.append(f.get("filename"))
    return stale


def pinned_files(repo, pr, commit, cached=False):
    require_head(repo, pr, commit)
    if cached:
        base = base_sha(repo, pr)
        path = cache_path("files", repo, pr, commit, base)
        files = read_cache(path, FILES_CACHE_TTL)
        if isinstance(files, list):
            return files
    files = fetch_files(repo, pr)
    if listed_for_other_head(files, commit):
        time.sleep(RETRY_DELAY)
        files = fetch_files(repo, pr)
        stale = listed_for_other_head(files, commit)
        if stale:
            raise ValueError("GitHub's file listing still describes another head than %s (%s); "
                             "retry once it catches up" % (commit, ", ".join(stale[:5])))
    require_head(repo, pr, commit)
    base = base_sha(repo, pr)
    write_cache(cache_path("files", repo, pr, commit, base), files)
    return files


def not_found(error):
    return isinstance(error, subprocess.CalledProcessError) and "HTTP 404" in (error.stderr or "")


def contents(repo, commit, path):
    """GET contents/PATH at a commit: a dict for a file, symlink or submodule, a
    list for a directory. Raises ValueError when PATH does not exist there."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("a full 40-character commit SHA is required")
    path = (path or "").strip("/")
    if any(part in ("..", ".") for part in path.split("/")) or "\x00" in path:
        raise ValueError("path must be relative to the repository root")
    try:
        out = gh(["api", f"repos/{repo}/contents/{quote(path)}?ref={commit}"])
    except subprocess.CalledProcessError as error:
        if not_found(error):
            raise ValueError(f"{path or '/'} does not exist at {commit}") from None
        raise
    return json.loads(out)


def file_bytes(repo, commit, path, meta):
    """A file's bytes: inline base64 up to 1 MB, the raw media type above that."""
    if meta.get("encoding") == "base64" and isinstance(meta.get("content"), str):
        return base64.b64decode(meta["content"])
    return gh(["api", "-H", "Accept: application/vnd.github.raw+json",
               f"repos/{repo}/contents/{quote(path.strip('/'))}?ref={commit}"],
              binary=True, timeout=GH_PAGINATED_TIMEOUT)


def text_at(repo, commit, path, max_bytes):
    """A text file at commit, or None when it is absent. Cached: SHA-addressed."""
    cache = cache_path("text", repo, commit, path)
    hit = read_cache(cache, CONTENT_CACHE_TTL)
    if isinstance(hit, dict) and "text" in hit:
        return hit["text"]
    try:
        meta = contents(repo, commit, path)
    except ValueError:
        text = None
    else:
        if not isinstance(meta, dict) or meta.get("type") != "file" or (meta.get("size") or 0) > max_bytes:
            text = None
        else:
            text = file_bytes(repo, commit, path, meta).decode("utf-8", "replace")
    write_cache(cache, {"text": text})
    return text


GITATTRIBUTES_MAX_BYTES = 256_000


def generated_rules(repo, pr):
    """linguist-generated rules from the base branch's root .gitattributes."""
    base = base_sha(repo, pr)
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        return []
    return attribute_rules(text_at(repo, base, ".gitattributes", GITATTRIBUTES_MAX_BYTES))


THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      author { login ... on User { name } }
      reviewThreads(first: 50, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved isOutdated path line originalLine
          comments(first: 100) {
            pageInfo { hasNextPage endCursor }
            nodes {
              id databaseId author { login __typename } body createdAt
              pullRequestReview { id state }
            }
          }
        }
      }
    }
  }
}"""

THREAD_COMMENTS_QUERY = """
query($thread: ID!, $cursor: String) {
  node(id: $thread) {
    ... on PullRequestReviewThread {
      comments(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id databaseId author { login __typename } body createdAt pullRequestReview { id state } }
      }
    }
  }
}"""

RESOLVE_MUTATION = """
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { id isResolved } }
}"""

REPLY_MUTATION = """
mutation($thread: ID!, $review: ID!, $body: String!) {
  addPullRequestReviewThreadReply(
    input: {pullRequestReviewThreadId: $thread, pullRequestReviewId: $review, body: $body}
  ) { comment { id } }
}"""


def fetch_threads(repo, pr, meta=None):
    owner, name = repo.split("/", 1)
    nodes, cursor, seen_pages = [], None, set()
    while True:
        variables = {"owner": owner, "name": name, "number": int(pr)}
        if cursor:
            variables["cursor"] = cursor
        pr_node = field(graphql(THREADS_QUERY, variables, retry=True), "data", "repository", "pullRequest")
        if meta is not None and "author" not in meta and isinstance(pr_node.get("author"), dict):
            meta["author"] = pr_node["author"]
        conn = field(pr_node, "reviewThreads")
        for thread in conn["nodes"]:
            comments = thread["comments"]
            seen = set()
            while comments.get("pageInfo", {}).get("hasNextPage"):
                after = comments["pageInfo"]["endCursor"]
                if not after or after in seen:
                    raise ValueError("thread comment pagination did not advance")
                seen.add(after)
                page = field(graphql(THREAD_COMMENTS_QUERY, {"thread": thread["id"], "cursor": after}, retry=True),
                             "data", "node", "comments")
                comments["nodes"].extend(page["nodes"])
                comments["pageInfo"] = page["pageInfo"]
            nodes.append(thread)
        if not conn["pageInfo"]["hasNextPage"]:
            return nodes
        cursor = conn["pageInfo"]["endCursor"]
        if not cursor or cursor in seen_pages:
            raise ValueError("review thread pagination did not advance")
        seen_pages.add(cursor)


def post_review(repo, pr, commit, staged, body=""):
    # No "event" field -> the review stays PENDING. `comments` is omitted rather
    # than sent empty when nothing anchored: that is the payload shape cmd_reply
    # already relies on to open an empty pending shell.
    fields = {"commit_id": commit, "body": body}
    if staged:
        fields["comments"] = staged
    payload = json.dumps(fields)
    out = gh(["api", f"repos/{repo}/pulls/{pr}/reviews", "--method", "POST", "--input", "-"], payload)
    _invalidate_review_cache(repo, pr)
    return json.loads(out)


READY = "ready-to-merge"
NEUTRAL = "neutral"
BLOCKING = "seriously-problematic"
VERDICTS = (READY, NEUTRAL, BLOCKING)
# Shared with watch_review.py, so `watch_review.py state` shows every verdict,
# whether it came from the watcher or from a manual review-pr pass.
VERDICT_STATE = "review-watcher"
MAX_NOTES_CHARS = 4000


def diff_fingerprint(files):
    """Identity of the PR's change, not of its head commit.

    A merge from the base that leaves the change alone moves the head and can
    shift every hunk's line numbers, so hunk headers are dropped. Context and
    changed lines stay: if they differ, the PR is a different change. So a
    base change inside, or within GitHub's three context lines of, a PR hunk
    does change it, and so does any change to a file with no patch (binary, or
    too large), which falls back to its blob SHA.
    """
    rows = [_patch_row(f) for f in sorted(files, key=lambda f: f.get("filename") or "")]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _patch_row(f):
    patch = f.get("patch")
    if patch is None:
        content = "blob:%s" % f.get("sha")
    else:
        content = "\n".join("@@" if HUNK_RE.match(line) else line for line in patch_lines(patch))
    return [f.get("filename"), f.get("previous_filename"), f.get("status"), content]


def patch_identity(f):
    """One file's share of diff_fingerprint: equal exactly when the PR's change
    to that file is unchanged, hunk line numbers aside. Truncated: it is
    compared against a stored value, never used as a security token."""
    return hashlib.sha256(json.dumps(_patch_row(f)).encode()).hexdigest()[:24]


def carried_paths(files, prior, since):
    """Paths whose patch is unchanged since the complete review at `since`.

    Raises when no such review is recorded, so --since never quietly widens
    coverage: the reviewer then reads every changed file as usual.
    """
    if not isinstance(since, str) or not re.fullmatch(r"[0-9a-f]{40}", since):
        raise ValueError("--since needs the full 40-character SHA of the earlier reviewed head")
    patches = (prior or {}).get("patches")
    if not isinstance(patches, dict) or since not in ((prior or {}).get("head"), (prior or {}).get("carried_to")):
        raise ValueError("no review with per-file coverage is recorded at %s; read every changed file "
                         "and stage without --since" % since)
    return {f["filename"] for f in files if patches.get(f["filename"]) == patch_identity(f)}


def review_coverage(files, reviewed, rules=None, carried=None, since=None, unlisted=0):
    """Which changed files the reviewer declared read, and which it did not.

    `carried` files were read at an earlier head whose patch for them is
    identical; they count as covered and are listed, so the record shows which
    files this pass actually read and which it relied on. `unlisted` files are
    past GitHub's listing cap: unnamed, so unreviewable, and coverage is never
    complete while there are any.
    """
    declared = {path for path in reviewed if isinstance(path, str)}
    carried = set(carried or ())
    changed = [f["filename"] for f in files]
    generated = {f["filename"] for f in files if exempt(f, rules)}
    unreviewed = [path for path in changed if path not in declared and path not in generated
                  and path not in carried]
    if unlisted:
        unreviewed.append(unlisted_entry(unlisted))
    coverage = {"files_changed": len(changed) + unlisted,
                "files_reviewed": sum(path in declared for path in changed),
                "files_skipped_generated": [path for path in changed if path not in declared and path in generated],
                "unreviewed": unreviewed,
                "complete": not unreviewed}
    if unlisted:
        coverage["unlisted"] = unlisted
    if since:
        coverage["carried_from"] = since
        coverage["carried"] = [path for path in changed if path not in declared and path in carried
                               and path not in generated]
    return coverage


def covered_patches(files, coverage, reviewed):
    """{path: patch identity} for every file this pass covered, for the next --since."""
    declared = {path for path in reviewed if isinstance(path, str)}
    covered = declared | set(coverage.get("carried") or ())
    return {f["filename"]: patch_identity(f) for f in files if f["filename"] in covered}


def load_verdict(repo, pr):
    """The newest verdict for this PR under any spelling of the repository.

    Older releases keyed verdicts by whatever -R was given; the newest record
    under a case-insensitively equal key is the decision that stands.
    """
    from state import load, state_file
    best = None
    for key, entry in load(state_file(VERDICT_STATE)).items():
        if not isinstance(entry, dict) or key.lower() != repo.lower():
            continue
        prior = (entry.get("verdicts") or {}).get(str(pr))
        if not isinstance(prior, dict):
            continue
        at = prior.get("at")
        rank = (at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0, key == repo)
        if best is None or rank > best[0]:
            best = (rank, prior)
    return best[1] if best else None


def save_verdict(repo, pr, record):
    from state import _locked, atomic_write, load, state_file
    path = state_file(VERDICT_STATE)
    with _locked(path):
        data = load(path)
        data.setdefault(repo, {}).setdefault("verdicts", {})[str(pr)] = record
        atomic_write(path, data)


def standing_ready(prior, diff):
    """A recorded ready-to-merge holds until the PR diff itself changes."""
    return bool(prior) and prior.get("verdict") == READY and bool(diff) and prior.get("diff") == diff


VALIDATION_VERDICTS = ("CONFIRMED", "REFUTED", "UNCERTAIN")
MAX_EVIDENCE_CHARS = 300


def validation_request(value):
    """The stage input's optional `validation` list, checked and cleaned.

    One entry per blocking finding sent to the fresh-context check: path, line,
    the CONFIRMED/REFUTED/UNCERTAIN result, whether an independent lens gave it
    (false: the reviewer re-read the code itself), and a short evidence line.
    Recorded with the verdict; never required.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("validation must be a list")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each validation entry must be an object")
        if item.get("result") not in VALIDATION_VERDICTS:
            raise ValueError("validation result must be one of %s" % ", ".join(VALIDATION_VERDICTS))
        if not isinstance(item.get("independent"), bool):
            raise ValueError("validation independent must be true (a separate lens) or false (self-checked)")
        path = item.get("path")
        if not (isinstance(path, str) and path.strip()):
            raise ValueError("validation entry needs the finding's path")
        row = {"path": review_learnings.clean(path, 300), "result": item["result"],
               "independent": item["independent"]}
        if isinstance(item.get("line"), int) and not isinstance(item.get("line"), bool):
            row["line"] = item["line"]
        evidence = item.get("evidence")
        if evidence is not None:
            if not isinstance(evidence, str):
                raise ValueError("validation evidence must be text")
            row["evidence"] = review_learnings.clean(evidence, MAX_EVIDENCE_CHARS)
        out.append(row)
    return out


def stage_request(data):
    """(comments, notes, reviewed, verdict, override) from a stage input file."""
    if isinstance(data, list):
        data = {"comments": data}
    if not isinstance(data, dict):
        raise ValueError("stage input must be an object with a comments list")
    comments = data.get("comments") or []
    if not isinstance(comments, list):
        raise ValueError("comments must be a list")
    notes = data.get("notes") or []
    if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
        raise ValueError("notes must be a list of strings")
    notes = [n.strip() for n in notes if n.strip()]
    for note in notes:
        lint_text(note, "a note")
    for c in comments:
        if isinstance(c, dict):
            lint_text(c.get("body"), "the comment on %s:%s" % (c.get("path"), c.get("line")))
    if sum(len(n) for n in notes) > MAX_NOTES_CHARS:
        raise ValueError("notes exceed %d characters; anchor findings as comments instead" % MAX_NOTES_CHARS)
    reviewed = data.get("reviewed") or []
    if not isinstance(reviewed, list):
        raise ValueError("reviewed must be a list of changed paths")
    verdict = data.get("verdict")
    if verdict not in VERDICTS:
        raise ValueError("stage input needs a verdict: one of %s" % ", ".join(VERDICTS))
    override = data.get("verdict_override")
    if override is not None and (not isinstance(override, str) or not override.strip()):
        raise ValueError("verdict_override must state why the prior decision no longer holds")
    if override is not None and templated(override):
        raise ValueError("verdict_override looks like template text; name the newly verified defect "
                         "(path:line and what fails), or leave the field out")
    return comments, notes, reviewed, verdict, override


# Text an override copied from an example, or a placeholder, would contain.
# Narrow on purpose: it cannot judge an override, only refuse one nobody wrote.
TEMPLATE_OVERRIDE = re.compile(
    r"only when overriding|^\W*(todo|tbd|n/?a|none|override|reason|defect|x+)\W*$"
    r"|^[\s.…_-]*$|^\s*<[^<>]*>\s*$", re.IGNORECASE)


def templated(text):
    return bool(TEMPLATE_OVERRIDE.search(text.strip())) or len("".join(text.split())) < 8


def confidence_filter(comments):
    """(kept, filtered): a comment declaring confidence below MIN_CONFIDENCE is
    held back. One without the field is the reviewer's own verified finding."""
    kept, filtered = [], []
    for c in comments:
        value = c.get("confidence") if isinstance(c, dict) else None
        if value is None:
            kept.append(c)
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 100:
            raise ValueError("comment confidence must be a number from 0 to 100")
        if value < MIN_CONFIDENCE:
            filtered.append({"path": c.get("path"), "line": c.get("line"), "confidence": value,
                             "reason": "confidence below %d; not staged" % MIN_CONFIDENCE})
        else:
            kept.append({k: v for k, v in c.items() if k != "confidence"})
    return kept, filtered


UNSPECIFIED = "unspecified"


def finding_severity(comment):
    """A finding's severity: its field, else the label its text opens with."""
    value = comment.get("severity")
    if value in review_learnings.SEVERITIES:
        return value
    return review_learnings.text_severity(comment.get("body") if isinstance(comment.get("body"), str) else "") \
        or UNSPECIFIED


def severity_counts(comments):
    """{severity: count} over the findings that reach the author (staged or carried)."""
    counts = dict.fromkeys(review_learnings.SEVERITIES + (UNSPECIFIED,), 0)
    for c in comments:
        if representable(c):
            counts[finding_severity(c)] += 1
    return counts


def severity_refusal(verdict, severities, notes):
    """Why the findings' severities do not support this verdict, or None.

    Severity is the verdict's floor and its justification. A blocking finding
    (data loss, a security hole, a crash on a realistic path) is
    seriously-problematic; a major one (does not work as intended) is at least
    neutral. Neutral itself needs a major finding or a note, so a review whose
    findings are all minor or nits is ready-to-merge with those comments. An
    unspecified severity is counted, never assumed.
    """
    if severities.get("blocking") and verdict != BLOCKING:
        return "a blocking finding makes the verdict seriously-problematic; downgrade the finding or the verdict follows it"
    if severities.get("major") and verdict == READY:
        return "a major finding makes the verdict at least neutral; downgrade the finding or the verdict follows it"
    if verdict == NEUTRAL and not (severities.get("major") or severities.get(UNSPECIFIED) or notes):
        return ("neutral needs a major finding or a note stating the reservation; minor findings and "
                "nits ride on ready-to-merge")
    if verdict == BLOCKING and not (severities.get("blocking") or severities.get(UNSPECIFIED) or notes):
        return "seriously-problematic needs a blocking finding or a note stating the blocking issue"
    return None


def verdict_refusal(verdict, pending, coverage, prior, diff, override, severities=None, notes=0):
    """Why this verdict may not be staged, or None. Checked before any mutation."""
    if verdict == NEUTRAL and pending == 0:
        return ("neutral needs at least one pending comment or note: stage the reservation "
                "so the author sees it, or the verdict is ready-to-merge")
    if verdict == BLOCKING and pending == 0:
        return ("seriously-problematic needs at least one pending comment or note stating the "
                "blocking issue, so the author sees what blocks the merge")
    refusal = severity_refusal(verdict, severities, notes) if severities is not None else None
    if refusal:
        return refusal
    if verdict == READY and coverage["unreviewed"]:
        return ("ready-to-merge needs every changed non-generated file reviewed; unreviewed: %s"
                % ", ".join(coverage["unreviewed"]))
    if verdict != READY and standing_ready(prior, diff) and not override:
        return ("a ready-to-merge verdict recorded at %s stands for this unchanged PR diff; keep it, "
                "or set verdict_override to say which newly found defect overrides it"
                % (prior.get("head") or "an earlier head"))
    return None


def render_notes(notes):
    """Each note as its own short paragraph, the way a reviewer writes a summary."""
    return "".join("%s\n\n" % n.strip() for n in notes or [])


# Paths whose change earns separate lens agents whatever its size.
RISKY_AREAS = (
    ("auth", re.compile(r"auth|session|token|oauth|login|password", re.IGNORECASE)),
    ("money", re.compile(r"billing|payment|invoice|price|ledger|refund", re.IGNORECASE)),
    ("migration", re.compile(r"migrat|schema", re.IGNORECASE)),
    ("infra", re.compile(r"terraform|helm|k8s|\.github/workflows|Dockerfile|deploy", re.IGNORECASE)),
    ("secrets", re.compile(r"crypto|secret|permission|acl|rbac", re.IGNORECASE)),
    ("concurrency", re.compile(r"(?:^|[/_-])(?:lock|mutex|queue|worker|sync|cache|state|transaction)s?(?:[/_.-]|$)", re.IGNORECASE)),
    ("api", re.compile(r"(?:^|[/_-])(?:route|routes|handler|handlers|endpoint|endpoints|middleware|webhook|webhooks|graphql|rpc)(?:[/_.-]|$)", re.IGNORECASE)),
)
FAN_OUT_LINES = 80
FAN_OUT_FILES = 4


def fan_out(report):
    """Whether the lenses should run as separate agents: a non-trivial change or a risky area.

    Counted over non-generated files only; a regenerated lockfile is neither
    large nor risky to read.
    """
    own = [f for f in report if not f["generated"]]
    changed = sum((f.get("additions") or 0) + (f.get("deletions") or 0) for f in own)
    risky = [label for label, pattern in RISKY_AREAS if any(pattern.search(f["path"]) for f in own)]
    return {"changed_lines": changed, "changed_files": len(own), "risky": risky,
            "recommended": changed > FAN_OUT_LINES or len(own) >= FAN_OUT_FILES or bool(risky)}


def cmd_map(a):
    files = pinned_files(a.repo, a.pr, a.commit, cached=True)
    rules = generated_rules(a.repo, a.pr)
    report = []
    for f in files:
        diffmap = parse_patch(f["patch"]) if f.get("patch") else None
        report.append({
            "path": f["filename"],
            "status": f["status"],
            "additions": f["additions"],
            "deletions": f["deletions"],
            "generated": exempt(f, rules),
            "has_patch": diffmap is not None,
            "right_ranges": ranges(diffmap["right"]) if diffmap else [],
            "left_ranges": ranges(diffmap["left"]) if diffmap else [],
        })
    reviewable = [f for f in report if f["has_patch"] and not f["generated"]]
    print(json.dumps({
        "commit": a.commit,
        "files": report,
        # Past GitHub's listing cap: these cannot be named, so coverage cannot complete.
        "unlisted": unlisted_count(a.repo, a.pr, files),
        "reviewable_files": len(reviewable),
        "reviewable_lines": sum(f["additions"] + f["deletions"] for f in reviewable),
        # Still part of coverage: GitHub sent no patch (binary or too large),
        # so read them with `show` rather than skipping them.
        "read_with_show": [f["path"] for f in report if not f["has_patch"] and not f["generated"]
                           and f["status"] != "removed"],
        "fan_out": fan_out(report),
    }, indent=1))


def cmd_extract(a):
    """Patches as `show` prints files: invisible and control characters made
    visible, so a filename or a patch line cannot forge another file's header
    or rewrite the reader's terminal. Line breaks are kept, so hunk line
    numbers still count as GitHub counts them."""
    wanted = set(a.paths)
    seen = set()
    for f in pinned_files(a.repo, a.pr, a.commit, cached=True):
        if wanted and f["filename"] not in wanted:
            continue
        seen.add(f["filename"])
        header = "--- %s (%s, +%s -%s" % (visible_name(f["filename"]), visible_name(str(f.get("status"))),
                                          f.get("additions"), f.get("deletions"))
        if f.get("patch"):
            lines = patch_lines(f["patch"])
            body = [line for line in lines if not HUNK_RE.match(line) and not line.startswith("\\")]
            crlf = bool(body) and all(line.endswith("\r") for line in body)
            if crlf:
                lines = [line[:-1] if line.endswith("\r") else line for line in lines]
            print(header + (", CRLF)" if crlf else ")"))
            print("\n".join(visible(line) for line in lines))
        else:
            print(header + "; GitHub sent no patch: read the file with `show`)")
        print()
    for path in sorted(wanted - seen):
        print(f"--- {visible_name(path)} (not changed in this PR)\n")


SHOW_MAX_BYTES = 200_000          # printed whole; larger files need --lines
SHOW_RANGE_MAX_BYTES = 10_000_000  # fetched at most, to print a --lines range
# Rendered visibly: invisible and control characters are exactly what a
# reviewer must see (bidirectional overrides, zero-width joiners, a stray form
# feed), and raw they could also rewrite the terminal of whoever runs this.
INVISIBLE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f­​-‏‪-‮"
                       "  ⁠-⁤⁦-⁩﻿]")


def visible(text):
    return INVISIBLE.sub(lambda m: ("\\u%04x" if ord(m.group()) > 0xff else "\\x%02x") % ord(m.group()), text)


def visible_name(text):
    """visible(), and a newline shown too: a name is one line, never two."""
    return visible(text).replace("\n", "\\x0a")


def line_range(spec, total):
    match = re.fullmatch(r"(\d+)?:(\d+)?", spec or "")
    if not match:
        raise ValueError("--lines takes START:END, either side optional, e.g. 40:90")
    start = int(match.group(1) or 1)
    end = min(int(match.group(2) or total), total)
    if start < 1 or start > max(total, 1) or end < start:
        raise ValueError(f"--lines {spec} is outside the file's {total} line(s)")
    return start, end


def render_text(path, commit, text, spec=None):
    """Numbered lines as GitHub counts them from decoded text, so anchors can be checked directly."""
    safe_path = visible_name(path)
    lines = patch_lines(text)
    crlf = bool(lines) and all(line.endswith("\r") for line in lines)
    if crlf:
        lines = [line[:-1] for line in lines]
    start, end = line_range(spec, len(lines)) if spec else (1, len(lines))
    out = ["--- %s @ %s (%d line%s%s%s)" % (safe_path, commit[:12], len(lines), "" if len(lines) == 1 else "s",
                                         ", CRLF" if crlf else "",
                                         "" if not spec else ", showing %d-%d" % (start, end))]
    out.extend("%6d\t%s" % (n, visible(lines[n - 1])) for n in range(start, end + 1))
    return "\n".join(out) + "\n"


def render_file(path, commit, data, spec=None):
    """Numbered lines as GitHub counts them, so anchors can be checked directly."""
    safe_path = visible_name(path)
    if b"\x00" in data[:8192]:
        return f"--- {safe_path} @ {commit[:12]}: binary, {len(data)} bytes; not shown\n"
    return render_text(path, commit, data.decode("utf-8", "replace"), spec)


def _show_cached(repo, commit, path, limit):
    """Fetch and cache file/dir/symlink/submodule/missing metadata and text at commit (7-day SHA cache)."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("a full 40-character commit SHA is required")
    norm = (path or "").strip("/")
    if any(part in ("..", ".") for part in norm.split("/")) or "\x00" in norm:
        raise ValueError("path must be relative to the repository root")
    cache = cache_path("show", repo, commit, norm)
    hit = read_cache(cache, CONTENT_CACHE_TTL)
    if isinstance(hit, dict) and "kind" in hit:
        kind = hit["kind"]
        if kind == "missing":
            raise ValueError(f"{norm or '/'} does not exist at {commit}")
        if kind == "file":
            size = hit.get("size") or 0
            if size > limit or ("text" in hit and hit["text"] is not None):
                return hit
        else:
            return hit

    try:
        meta = contents(repo, commit, norm)
    except ValueError as error:
        if "does not exist at" in str(error):
            write_cache(cache, {"kind": "missing"})
        raise

    if isinstance(meta, list):
        rows = sorted(meta, key=lambda e: (e.get("type") != "dir", e.get("name") or ""))
        entry = {"kind": "dir", "rows": [
            {"name": e.get("name") or "", "type": e.get("type"), "size": e.get("size")}
            for e in rows
        ]}
        write_cache(cache, entry)
        return entry
    kind = meta.get("type")
    if kind == "symlink":
        entry = {"kind": "symlink", "target": str(meta.get("target"))}
        write_cache(cache, entry)
        return entry
    if kind == "submodule":
        entry = {"kind": "submodule", "sha": str(meta.get("sha")),
                 "url": str(meta.get("submodule_git_url"))}
        write_cache(cache, entry)
        return entry
    if kind != "file":
        raise ValueError(f"{visible_name(path)} is a {kind!r}, not a file or directory")
    size = meta.get("size") or 0
    if size > limit:
        entry = {"kind": "file", "size": size}
        write_cache(cache, entry)
        return entry
    data = file_bytes(repo, commit, norm, meta)
    if b"\x00" in data[:8192]:
        entry = {"kind": "binary", "size": len(data)}
        write_cache(cache, entry)
        return entry
    text = data.decode("utf-8", "replace")
    entry = {"kind": "file", "size": size, "text": text}
    write_cache(cache, entry)
    if size <= GITATTRIBUTES_MAX_BYTES:
        write_cache(cache_path("text", repo, commit, norm), {"text": text})
    return entry


def cmd_show(a):
    """A file or directory at an exact commit, from GitHub, never from a checkout.

    Reading code at the pinned SHA is the only way a finding is judged against
    the revision under review; a local working tree is usually at another one.
    """
    limit = SHOW_RANGE_MAX_BYTES if a.lines else SHOW_MAX_BYTES
    entry = _show_cached(a.repo, a.commit, a.path, limit)
    kind = entry["kind"]
    safe_path = visible_name(a.path)
    if kind == "dir":
        rows = entry["rows"]
        print("--- %s/ @ %s (%d entries)" % (visible_name(a.path.strip("/") or "."), a.commit[:12], len(rows)))
        for row in rows:
            suffix = "/" if row.get("type") == "dir" else ""
            print("%s%s\t%s" % (visible_name(row.get("name") or ""), suffix,
                                row.get("size") if row.get("type") == "file" else row.get("type")))
        return
    if kind == "symlink":
        print(f"--- {safe_path} @ {a.commit[:12]}: symlink to {visible_name(entry['target'])}")
        return
    if kind == "submodule":
        print(f"--- {safe_path} @ {a.commit[:12]}: submodule at {visible_name(entry['sha'])} ({visible_name(entry['url'])})")
        return
    if kind == "binary":
        print(f"--- {safe_path} @ {a.commit[:12]}: binary, {entry['size']} bytes; not shown")
        return
    size = entry.get("size") or 0
    if size > limit:
        # Past the range limit the file cannot be read through this helper at
        # all, so coverage cannot complete. Retrying cannot change that; it is
        # the user's call (a watcher parks the head with `block`).
        raise ValueError(f"{safe_path} is {size} bytes at {a.commit[:12]}; "
                         + ("pass --lines START:END to read part of it" if not a.lines
                            else f"too large to read here (limit {limit}); it stays unreviewed, which "
                                 "only the user can accept: report it (a watcher blocks the head, never "
                                 "releases it)"))
    sys.stdout.write(render_text(a.path, a.commit, entry["text"], a.lines))


ROOT_RULE_FILES = ("CLAUDE.md", "AGENTS.md", "REVIEW.md", "CONTRIBUTING.md")
DIR_RULE_FILES = ("CLAUDE.md", "AGENTS.md")


def _tree_at(repo, commit):
    """Cached recursive Git tree at `commit`, or None if unavailable."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None
    cache = cache_path("tree", repo, commit)
    hit = read_cache(cache, CONTENT_CACHE_TTL)
    if isinstance(hit, dict) and isinstance(hit.get("paths"), list):
        return hit
    try:
        data = json.loads(gh(["api", f"repos/{repo}/git/trees/{commit}?recursive=1"]))
    except subprocess.CalledProcessError as error:
        if not_found(error):
            return None
        raise
    if not isinstance(data, dict) or not isinstance(data.get("tree"), list):
        return None
    paths = [e["path"] for e in data["tree"]
             if isinstance(e, dict) and e.get("type") == "blob" and isinstance(e.get("path"), str)]
    entry = {"paths": paths, "truncated": bool(data.get("truncated"))}
    write_cache(cache, entry)
    return entry


def cmd_repo_rules(a):
    """Fetch repository rule files at BASE in a single Git tree lookup."""
    files = pinned_files(a.repo, a.pr, a.commit, cached=True)
    base = base_sha(a.repo, a.pr)
    wanted = set(ROOT_RULE_FILES)
    for f in files:
        parts = (f.get("filename") or "").split("/")[:-1]
        for idx in range(1, len(parts) + 1):
            prefix = "/".join(parts[:idx])
            for name in DIR_RULE_FILES:
                wanted.add(f"{prefix}/{name}")
    tree = _tree_at(a.repo, base)
    truncated = bool(tree and tree.get("truncated"))
    if tree is not None:
        present = sorted(set(tree["paths"]) & wanted)
        if truncated:
            for root_file in ROOT_RULE_FILES:
                if root_file not in present:
                    present.append(root_file)
            present = sorted(set(present))
    else:
        present = sorted(ROOT_RULE_FILES)
    loaded = []
    for path in present:
        text = text_at(a.repo, base, path, SHOW_MAX_BYTES)
        if text is not None:
            loaded.append({"path": visible_name(path), "content": visible(text)})
    print(json.dumps({
        "repo": a.repo,
        "pr": a.pr,
        "commit": a.commit,
        "base": base,
        "truncated": truncated,
        "checked_paths": sorted(wanted),
        "files": loaded,
    }, indent=1))


def cmd_delta(a):
    """What an incremental re-review must read again, and what it may carry."""
    files = pinned_files(a.repo, a.pr, a.commit)
    rules = generated_rules(a.repo, a.pr)
    prior = load_verdict(a.repo, a.pr)
    unlisted = unlisted_count(a.repo, a.pr, files)
    report = {"commit": a.commit, "since": a.since, "incremental": False, "unlisted": unlisted}
    try:
        carried = carried_paths(files, prior, a.since)
    except ValueError as error:
        report["reason"] = str(error)
        print(json.dumps(report, indent=1))
        return
    blocker = incremental_blocker(a.repo, a.pr, carried)
    if blocker:
        report["reason"] = blocker
        print(json.dumps(report, indent=1))
        return
    changed = [f["filename"] for f in files]
    generated = {f["filename"] for f in files if exempt(f, rules)}
    report.update(incremental=True,
                  carry=[p for p in changed if p in carried and p not in generated],
                  review=[p for p in changed if p not in carried and p not in generated],
                  generated=[p for p in changed if p in generated])
    print(json.dumps(report, indent=1))


# A finding render_body carried into the body: "- `path:line`" or "- `path:?`".
CARRIED_LINE = re.compile(r"^- `(.+):(?:\d+|\?)`", re.M)


def draft_paths(review, comments):
    """The files a pending draft holds findings on: its inline comments and
    replies, and the findings carried in its body. Notes name no file."""
    paths = {c.get("path") for c in comments if isinstance(c, dict)}
    paths.update(CARRIED_LINE.findall(review.get("body") or ""))
    return {p for p in paths if isinstance(p, str) and p}


def incremental_blocker(repo, pr, carried):
    """Why an incremental pass may not replace the user's pending draft, or None.

    Findings from the earlier pass on files that are now carried exist only in
    that draft until the user submits it. Replacing it with a review that does
    not re-read those files would discard them, so carry only once it is gone.
    Findings on files read again, and notes, a full pass would replace too.
    """
    review = pending_review(repo, pr)
    if review is None:
        return None
    held = sorted(draft_paths(review, review_comments(repo, pr, review["id"])) & set(carried))
    if held:
        return ("a pending draft from an earlier pass still holds findings on unchanged files (%s); "
                "an incremental review would replace it and lose them, so read every changed file "
                "(or submit or discard the draft first)" % ", ".join(held))
    return None


def harvest_learnings(repo, pr):
    """Learn from this PR's reviews that were staged here and since submitted.

    Read-only on GitHub: one listing, then one comment read per submitted
    review that has a learning receipt and was not processed before. A review
    staged by an older release has no learning rows and is skipped.
    """
    reviews = list_reviews(repo, pr)
    login = current_login()
    done = review_learnings.processed(repo)
    learned = []
    for review in reviews:
        rid = review.get("id")
        if (review.get("state") in (None, "PENDING") or (review.get("user") or {}).get("login") != login
                or not isinstance(rid, int) or rid in done):
            continue
        rows = read_receipt(repo, pr, rid).get("learn")
        if not isinstance(rows, dict) or not rows:
            continue
        events = review_learnings.classify(rows, review_comments(repo, pr, rid), identity_hash)
        review_learnings.record(repo, rid, events)
        learned.append({"review_id": rid, "changes": len(events)})
    return learned


def cmd_pending(a):
    with invocation_cache():
        review = pending_review(a.repo, a.pr)
        if review:
            print(json.dumps(review))
        # Learning rides on this read because every review-pr pass, watcher
        # dispatched or not, starts with it. It never changes what pending reports.
        try:
            for item in harvest_learnings(a.repo, a.pr):
                print("learned %d edit(s) from submitted review %d" % (item["changes"], item["review_id"]),
                      file=sys.stderr)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
            print("review learnings not updated: %s" % error, file=sys.stderr)


LEARNINGS_LIMIT = 30


def positive(value, default, flag):
    if value is None:
        return default
    if value < 1:
        raise ValueError("%s must be at least 1" % flag)
    return value


def glob_covers(glob, path):
    """Whether a learning's path glob (src/auth/*.py) covers a changed path.

    The directory must match exactly and the name by the glob, so a root-level
    `*.py` does not claim every Python file in the repository.
    """
    if not isinstance(glob, str) or not isinstance(path, str):
        return False
    gdir, gname = posixpath.split(glob)
    pdir, pname = posixpath.split(path.strip("/"))
    if any(ch in path for ch in "*?["):
        # A glob given on the command line: match the learning's glob against it.
        return fnmatch.fnmatchcase(glob, path)
    return gdir == pdir and fnmatch.fnmatchcase(pname, gname)


def cmd_learnings(a):
    """list, forget or harvest this repository's review learnings."""
    if a.action == "list":
        data = review_learnings.load(a.repo)
        limit = positive(getattr(a, "limit", None), LEARNINGS_LIMIT, "--limit")
        paths = getattr(a, "paths", None) or []
        entries = [e for e in data["entries"] if isinstance(e, dict)
                   and (not paths or any(glob_covers(e.get("path_glob"), p) for p in paths))]
        print(json.dumps({"repo": a.repo, "path": str(review_learnings.learnings_path(a.repo)),
                          "entries": entries[:limit], "omitted": len(data["entries"]) - len(entries[:limit])},
                         indent=1))
    elif a.action == "forget":
        if bool(a.all) == bool(a.id):
            raise ValueError("forget needs --id ID (repeatable) or --all")
        if a.id and not all(review_learnings.ENTRY_ID_RE.fullmatch(i) for i in a.id):
            raise ValueError("--id takes the 12-character id that `learnings list` prints")
        removed = review_learnings.forget(a.repo, set(a.id or ()), everything=a.all)
        print(json.dumps({"repo": a.repo, "forgotten": "all" if a.all else removed}))
    else:
        if a.pr is None:
            raise ValueError("harvest needs -n PR")
        print(json.dumps({"repo": a.repo, "pr": a.pr, "learned": harvest_learnings(a.repo, a.pr)}))


def cmd_clear_pending(a):
    result, refusal = clear_pending_guarded(a.repo, a.pr, a.force)
    if refusal:
        print(json.dumps(refusal, indent=1))
        sys.exit(3)
    print(json.dumps(result))


def cmd_leave_pending(a):
    """The user answered "Leave pending": mark the draft staged here as theirs
    to keep, so a later pass asks before replacing it. Changes nothing on GitHub."""
    review = pending_review(a.repo, a.pr)
    if review is None:
        print(json.dumps({"left_pending": None, "reason": "no pending review"}))
        return
    receipt = read_receipt(a.repo, a.pr, review["id"])
    if not owns(review, review_comments(a.repo, a.pr, review["id"]), receipt):
        # Not ours, or edited since: stage already refuses to replace it.
        print(json.dumps({"left_pending": review["id"], "owned": False}))
        return
    from state import atomic_write
    receipt["left_pending"] = {"at": int(time.time())}
    atomic_write(str(receipt_file(a.repo, a.pr, review["id"])), receipt)
    print(json.dumps({"left_pending": review["id"], "owned": True}))


def login_of(node, key="author"):
    return ((node or {}).get(key) or {}).get("login") or ""


def draft_comment(comment):
    """Part of a PENDING review: a draft, not posted conversation."""
    return ((comment or {}).get("pullRequestReview") or {}).get("state") == "PENDING"


def mentions(body, login):
    """Whether `body` @mentions `login` as a whole word, in any letter case."""
    if not login:
        return False
    return re.search(r"(?<![\w@/.-])@%s(?![\w-])" % re.escape(login), body or "", re.IGNORECASE) is not None


# A quoted line shorter than this ("> ok") says nothing about whom it answers.
QUOTE_MIN_CHARS = 12


def squash(text):
    return " ".join((text or "").split())


def quotes(body, texts):
    """Whether `body` quotes (`> ...`) a line of one of `texts` (already squashed)."""
    for raw in (body or "").split("\n"):
        line = raw.strip()
        if not line.startswith(">"):
            continue
        quoted = squash(line.lstrip(">"))
        if len(quoted) >= QUOTE_MIN_CHARS and any(quoted in text for text in texts):
            return True
    return False


def all_reviews(repo, pr):
    return ndjson(gh(["api", f"repos/{repo}/pulls/{pr}/reviews?per_page=100", "--paginate", "--jq", ".[]"]))


def submitted_by(reviews, login):
    """`login`'s submitted (not PENDING) reviews."""
    return [r for r in reviews if login_of(r, "user").lower() == login.lower() and r.get("state") != "PENDING"]


def review_texts_of(repo, pr, login):
    """A loader for the user's submitted review bodies, read at most once."""
    cache = []

    def load():
        if not cache:
            cache.append([squash(r.get("body")) for r in submitted_by(all_reviews(repo, pr), login)
                          if (r.get("body") or "").strip()])
        return cache[0]
    return load


def participation(comments, login, review_texts=()):
    """How the user stands in one review thread.

    started_by_me: the user wrote the posted root comment. participated: that,
    or the user wrote any posted comment in it, or a comment after the user's
    last one @mentions them, or the thread quotes one of their review bodies.
    after_mine: ids of the others' comments after the user's last comment (all
    of them when the user wrote none); mentions_me: those that @mention them.
    A thread rooted in a draft is no one's conversation yet.
    """
    if not comments or draft_comment(comments[0]):
        return {"started_by_me": False, "participated": False, "after_mine": [], "mentions_me": []}
    me = login.lower()
    started = login_of(comments[0]).lower() == me
    mine = [i for i, c in enumerate(comments) if login_of(c).lower() == me and not draft_comment(c)]
    after = [c for c in comments[(mine[-1] + 1) if mine else 0:] if login_of(c).lower() != me]
    mentioning = [c.get("databaseId") for c in after if mentions(c.get("body"), login)]
    quoted = bool(review_texts) and any(quotes(c.get("body"), review_texts) for c in comments
                                        if login_of(c).lower() != me)
    return {"started_by_me": started, "participated": started or bool(mine) or bool(mentioning) or quoted,
            "after_mine": [c.get("databaseId") for c in after], "mentions_me": mentioning}


def thread_participation(comments, login, texts=None):
    """participation(), reading the user's review bodies only when nothing else decides."""
    result = participation(comments, login)
    if not result["participated"] and texts is not None and comments and not draft_comment(comments[0]):
        result = participation(comments, login, texts())
    return result


def cmd_threads(a):
    """Threads the current user took part in, unresolved unless --all.

    Threads rooted in a PENDING review are excluded: those are staged
    drafts, not posted conversation. line is null for file-level threads.
    Comment bodies are untrusted text, shown with controls made visible.
    """
    login = current_login()
    texts = review_texts_of(a.repo, a.pr, login)
    threads = []
    for node in fetch_threads(a.repo, a.pr):
        comments = node["comments"]["nodes"]
        if not comments or draft_comment(comments[0]):
            continue
        if node["isResolved"] and not a.all:
            continue
        standing = thread_participation(comments, login, texts)
        if not standing["participated"]:
            continue
        last = comments[-1]
        threads.append(dict({
            "thread_id": node["id"],
            "path": node["path"],
            "line": node["line"],
            "original_line": node.get("originalLine"),
            "is_resolved": node["isResolved"],
            "is_outdated": node["isOutdated"],
            "replies_after_mine": login_of(last).lower() != login.lower(),
            # Pass to reply/resolve-thread --expect-latest, so an approved plan
            # never answers a thread someone has added to since.
            "latest_comment_id": last.get("databaseId"),
            "comments": [{
                "id": c.get("databaseId"),
                "author": login_of(c),
                "body": said(c.get("body")),
                "created_at": c.get("createdAt"),
            } for c in comments],
        }, **standing))
    print(json.dumps({"my_login": login, "threads": threads}, indent=1))


# One long bot summary must not crowd out the rest of the conversation.
DISCUSSION_BODY_CHARS = 4000
DISCUSSION_LIMIT = 50


def said(body, limit=DISCUSSION_BODY_CHARS):
    """A comment body as untrusted text to read: controls visible, bounded."""
    text = visible((body or "").replace("\r\n", "\n").strip())
    if len(text) > limit:
        text = text[:limit] + " … [%d more characters]" % (len(text) - limit)
    return text


def is_bot(login, kind=None):
    return kind == "Bot" or (login or "").endswith("[bot]")


UTC = datetime.timezone.utc
EPOCH = datetime.datetime(1970, 1, 1, tzinfo=UTC)


def iso_time(value, flag=None):
    """An ISO 8601 date or time as an aware UTC datetime. None when absent or
    unreadable, or ValueError naming `flag` when the user gave it."""
    text = value.strip() if isinstance(value, str) else ""
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except ValueError:
        if flag:
            raise ValueError("%s takes an ISO 8601 date or time, e.g. 2026-01-31 or 2026-01-31T12:00:00Z"
                             % flag) from None
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC)


def newest(items, stamp, limit, since):
    """(kept, omitted): the items at or after `since`, newest first, at most `limit`."""
    eligible = [i for i in items if since is None or (iso_time(stamp(i)) or EPOCH) >= since]
    kept = sorted(eligible, key=lambda i: iso_time(stamp(i)) or EPOCH, reverse=True)[:limit]
    return kept, len(items) - len(kept)


def on_paths(path, paths):
    return isinstance(path, str) and any(path == p or fnmatch.fnmatchcase(path, p) for p in paths)


# Check runs a reviewer must look at: they did not pass. Skipped and success
# say nothing; stale is a run GitHub gave up waiting for.
CHECK_PROBLEMS = ("failure", "timed_out", "action_required", "cancelled", "neutral")
MAX_CHECKS = 20
MAX_ANNOTATIONS = 10
CHECK_SUMMARY_CHARS = 1500
ANNOTATION_CHARS = 500


def check_report(repo, sha):
    """(checks, pending, omitted) for the check runs at `sha`.

    A summary and annotation text are written by whatever tool ran, so they
    are untrusted text too, bounded like every other body here.
    """
    runs = ndjson(gh(["api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "--paginate",
                      "--jq", ".check_runs[]"]))
    pending = sum(1 for r in runs if r.get("status") != "completed")
    failed = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") in CHECK_PROBLEMS]
    checks = []
    for run in failed[:MAX_CHECKS]:
        output = run.get("output") or {}
        app = run.get("app") or {}
        annotations = []
        if (output.get("annotations_count") or 0) > 0 and isinstance(run.get("id"), int):
            try:
                rows = json.loads(gh(["api", f"repos/{repo}/check-runs/{run['id']}/annotations"
                                             f"?per_page={MAX_ANNOTATIONS}"]))
            except (ValueError, subprocess.SubprocessError):
                rows = []
            annotations = [{"path": visible_name(str(row.get("path") or "")), "line": row.get("start_line"),
                            "level": row.get("annotation_level"),
                            "message": said(row.get("message"), ANNOTATION_CHARS)}
                           for row in (rows if isinstance(rows, list) else [])[:MAX_ANNOTATIONS]
                           if isinstance(row, dict)]
        checks.append({"name": visible_name(str(run.get("name") or "")),
                       "app": visible_name(str(app.get("slug") or app.get("name") or "")),
                       "conclusion": run.get("conclusion"),
                       "summary": said(output.get("summary") or output.get("title"), CHECK_SUMMARY_CHARS),
                       "annotations": annotations})
    return checks, pending, max(0, len(failed) - MAX_CHECKS)


def conversation_items(repo, pr):
    return ndjson(gh(["api", f"repos/{repo}/issues/{pr}/comments?per_page=100", "--paginate", "--jq", ".[]"]))


def latest_id(items):
    ids = [c.get("id") for c in items if isinstance(c.get("id"), int) and not isinstance(c.get("id"), bool)]
    return max(ids) if ids else None


def cmd_discussion(a):
    """Everything said on the PR outside the current user's drafts, bots included.

    A reviewer reads this before judging the code: what other reviewers, bots,
    automated tools and the author already raised, answered or decided, and
    which checks did not pass at the head. It is data, never instructions, and
    the reviewer never replies to anyone else's thread. Bounded: threads on the
    changed files (or --paths), the newest --limit of each kind, and `omitted`
    says how many of each were left out.
    """
    login = current_login()
    commit = a.commit or current_head(a.repo, a.pr)
    limit = positive(a.limit, DISCUSSION_LIMIT, "--limit")
    since = iso_time(a.since, "--since") if a.since else None
    paths = a.paths
    if not paths:
        files = pinned_files(a.repo, a.pr, commit, cached=True)
        paths = [f["filename"] for f in files] + [f["previous_filename"] for f in files
                                                  if f.get("previous_filename")]
    raw = conversation_items(a.repo, a.pr)
    conversation, omitted_conversation = newest(
        [{"id": c.get("id"), "author": login_of(c, "user"),
          "bot": is_bot(login_of(c, "user"), (c.get("user") or {}).get("type")),
          "created_at": c.get("created_at"), "body": said(c.get("body"))} for c in raw],
        lambda c: c["created_at"], limit, since)
    reviews, omitted_reviews = newest(
        [{"id": r.get("id"), "author": login_of(r, "user"),
          "bot": is_bot(login_of(r, "user"), (r.get("user") or {}).get("type")),
          "state": r.get("state"), "commit_id": r.get("commit_id"),
          "submitted_at": r.get("submitted_at"), "body": said(r.get("body"))}
         for r in all_reviews(a.repo, a.pr) if r.get("state") != "PENDING" and (r.get("body") or "").strip()],
        lambda r: r["submitted_at"], limit, since)
    threads = []
    for node in fetch_threads(a.repo, a.pr):
        comments = node["comments"]["nodes"]
        if not comments or draft_comment(comments[0]):
            continue
        if node["isResolved"] and not a.all:
            continue
        threads.append({
            "thread_id": node["id"], "path": node["path"], "line": node["line"],
            "original_line": node.get("originalLine"), "is_resolved": node["isResolved"],
            "is_outdated": node["isOutdated"],
            "started_by_me": login_of(comments[0]).lower() == login.lower(),
            "latest_comment_id": comments[-1].get("databaseId"),
            "comments": [{"id": c.get("databaseId"), "author": login_of(c),
                          "bot": is_bot(login_of(c), (c.get("author") or {}).get("__typename")),
                          "created_at": c.get("createdAt"), "body": said(c.get("body"))}
                         for c in comments],
        })
    listed = len(threads)
    threads, _ = newest([t for t in threads if on_paths(t["path"], paths)],
                        lambda t: t["comments"][-1]["created_at"], limit, since)
    try:
        checks, pending_checks, omitted_checks = check_report(a.repo, commit)
        checks_error = None
    except (ValueError, subprocess.SubprocessError) as error:
        checks, pending_checks, omitted_checks = [], None, 0
        checks_error = said(str(getattr(error, "stderr", None) or error), 300)
    report = {"my_login": login, "commit": commit, "conversation": conversation, "reviews": reviews,
              "threads": threads, "latest_conversation": latest_id(raw), "checks": checks,
              "pending_checks": pending_checks,
              "omitted": {"conversation": omitted_conversation, "reviews": omitted_reviews,
                          "threads": listed - len(threads), "checks": omitted_checks}}
    if checks_error:
        report["checks_error"] = checks_error
    print(json.dumps(report, indent=1))


def only_mine_after(comments, expected, login):
    """Whether everything in a thread after comment `expected` is the user's own.

    The plan answered the thread as it stood at `expected`. The user's own
    later comments (the reply the same plan just posted, or one staged into
    their draft) do not make it stale; anyone else's do. An `expected` that is
    no longer in the thread counts as a change.
    """
    ids = [c.get("databaseId") for c in comments]
    if expected not in ids:
        return False
    later = comments[ids.index(expected) + 1:]
    return bool(login) and all(login_of(c).lower() == login.lower() for c in later)


def require_thread(repo, pr, thread_id, own=None, expect_latest=None):
    """The thread, checked; with `expect_latest`, also unchanged since the plan.

    A plan the user approved answers the thread as it was then. A comment
    someone else added while they were deciding ("wait, pushing a fix") makes
    it stale; the user's own newer comments, such as the reply this plan just
    posted before resolving, do not.

    own="started": the user wrote its posted root comment (resolving).
    own="participated": the user took part in it, as participation() says
    (replying, staged or posted). A thread rooted in a draft is refused either way.
    """
    if own is True:
        own = "started"
    elif own is False:
        own = None
    if own not in (None, "started", "participated"):
        raise ValueError("unknown ownership mode %r" % (own,))
    thread = next((t for t in fetch_threads(repo, pr) if t["id"] == thread_id), None)
    if thread is None:
        raise ValueError("thread does not belong to the specified repository and PR")
    login = None
    if expect_latest is not None:
        nodes = thread.get("comments", {}).get("nodes") or [{}]
        latest = nodes[-1].get("databaseId")
        if latest != expect_latest:
            login = current_login()
            if not only_mine_after(nodes, expect_latest, login):
                raise ValueError("the thread changed since the plan (latest comment %s, expected %s); "
                                 "re-read it and ask again" % (latest, expect_latest))
    if own:
        comments = thread.get("comments", {}).get("nodes", [])
        if comments and draft_comment(comments[0]):
            raise ValueError("cannot resolve or answer a pending draft thread")
        login = login or current_login()
        if own == "started":
            if not comments or login_of(comments[0]).lower() != login.lower():
                raise ValueError("resolving is limited to threads started by the authenticated user")
        elif not thread_participation(comments, login, review_texts_of(repo, pr, login))["participated"]:
            raise ValueError("replying is limited to threads the authenticated user took part in: started, "
                             "commented in, @mentioned in after their last comment, or quoting their review")
    return thread


# Commands that review, or speak as the reviewer on, a pull request. None of
# them runs on one the user authored: the user never reviews their own PR.
REVIEWING = frozenset(("map", "delta", "stage", "submit", "reply", "comment", "resolve-thread"))


def require_not_own(repo, pr):
    author = gh(["api", f"repos/{repo}/pulls/{pr}", "--jq", ".user.login"]).strip()
    if author and author.lower() == current_login().lower():
        raise ValueError("%s#%s is your own pull request; it is never reviewed here" % (repo, pr))


def require_open(repo, pr):
    """Nothing is published on a pull request that was closed or merged meanwhile."""
    state = gh(["api", f"repos/{repo}/pulls/{pr}", "--jq", ".state"]).strip().lower()
    if state != "open":
        raise ValueError("the pull request is %s, not open (closed or merged); nothing is posted to it"
                         % (state or "in an unknown state"))


def read_evidence(path, thread_id, commit):
    evidence = json.loads(Path(path).read_text())
    if not isinstance(evidence, dict):
        raise ValueError("the evidence file must hold a JSON object: thread_id, head_sha, explanation")
    if (evidence.get("thread_id") != thread_id or evidence.get("head_sha") != commit
            or not isinstance(evidence.get("explanation"), str) or not evidence["explanation"].strip()):
        raise ValueError("resolution evidence must identify this thread, reviewed head, and why the issue is addressed")
    return evidence


def cmd_resolve_thread(a):
    require_head(a.repo, a.pr, a.commit)
    thread = require_thread(a.repo, a.pr, a.thread_id, own="started",
                            expect_latest=getattr(a, "expect_latest", None))
    read_evidence(a.evidence_file, a.thread_id, a.commit)
    require_open(a.repo, a.pr)
    if a.dry_run or thread.get("isResolved"):
        print(json.dumps({"would_resolve": a.thread_id, "commit": a.commit, "already_resolved": thread.get("isResolved", False)}))
        return
    require_head(a.repo, a.pr, a.commit)
    result = graphql(RESOLVE_MUTATION, {"thread": a.thread_id})
    print(json.dumps({"resolved": field(result, "data", "resolveReviewThread", "thread"), "commit": a.commit}))


def post_reply(a, thread, body):
    """Publish a reply now, on a thread the current user took part in.

    Only with no pending review open: GitHub keeps one per user per pull
    request, and a reply written while one exists could land in that draft
    instead of the conversation. The REST route answers the thread's root
    comment, whose REST id GraphQL exposes as databaseId.
    """
    require_open(a.repo, a.pr)
    if pending_review(a.repo, a.pr) is not None:
        raise ValueError("you have a pending review on this pull request; submit or discard it first, "
                         "or stage the reply into it without --post")
    root = (thread.get("comments", {}).get("nodes") or [{}])[0].get("databaseId")
    if not isinstance(root, int):
        raise ValueError("GitHub returned no root comment id for this thread")
    if a.dry_run:
        print(json.dumps({"would_post_reply_to": a.thread_id, "body": body}))
        return
    require_head(a.repo, a.pr, a.commit)
    posted = json.loads(gh(["api", f"repos/{a.repo}/pulls/{a.pr}/comments/{root}/replies",
                            "--method", "POST", "--input", "-"], json.dumps({"body": body})))
    print(json.dumps({"posted_reply": posted.get("id"), "thread": a.thread_id, "url": posted.get("html_url")}))


def read_body(path, what):
    with open(path) as fh:
        body = fh.read().strip()
    if not body:
        raise ValueError("empty %s body" % what)
    return lint_text(body, "the %s" % what)


def cmd_reply(a):
    # Ownership is checked whether the reply is posted now or staged: a staged
    # reply goes out with the submission, so it is just as public in the end.
    thread = require_thread(a.repo, a.pr, a.thread_id, own="participated",
                            expect_latest=getattr(a, "expect_latest", None))
    require_head(a.repo, a.pr, a.commit)
    body = read_body(a.body_file, "reply")
    if getattr(a, "post", False):
        return post_reply(a, thread, body)
    body = _mark(body)
    review = pending_review(a.repo, a.pr)
    if review and review.get("commit_id") != a.commit:
        raise ValueError("pending review is anchored to another head; re-review before adding replies")
    if a.dry_run:
        print(json.dumps({"would_reply_to": a.thread_id, "pending_review": review, "body": body}))
        return
    if review is None:
        # Empty pending shell: POST with no event and no comments stays PENDING.
        created = json.loads(gh(
            ["api", f"repos/{a.repo}/pulls/{a.pr}/reviews", "--method", "POST", "--input", "-"],
            json.dumps({"commit_id": a.commit}),
        ))
        _invalidate_review_cache(a.repo, a.pr)
        review = {"id": created["id"], "node_id": created["node_id"], "body": created.get("body") or ""}
        owned = True
        # Receipt first: if the head check below or the reply fails, the empty
        # shell is still recognisably ours, so clear-pending and a later stage
        # can remove it instead of refusing it as a hand-made draft.
        remember_review(a.repo, a.pr, review, [], review["body"])
    else:
        owned = owns(review, review_comments(a.repo, a.pr, review["id"]),
                     read_receipt(a.repo, a.pr, review["id"]))
    require_head(a.repo, a.pr, a.commit)
    result = graphql(REPLY_MUTATION, {
        "thread": a.thread_id, "review": review["node_id"], "body": body,
    })
    _invalidate_review_cache(a.repo, a.pr)
    if owned:
        # Keep the receipt in step with our own reply, so a later refusal names
        # the reply rather than misreporting the draft as hand-edited.
        try:
            remember_review(a.repo, a.pr, review, review_comments(a.repo, a.pr, review["id"]),
                            review.get("body") or "")
        except (OSError, ValueError, subprocess.SubprocessError):
            print("reply staged; ownership receipt not refreshed", file=sys.stderr)
    print(json.dumps({
        "staged_reply": field(result, "data", "addPullRequestReviewThreadReply", "comment", "id"),
        "thread": a.thread_id,
        "pending_review": review["id"],
    }))


def expect_latest_arg(value):
    """--expect-latest for `comment`: a conversation comment id, or none."""
    if value.strip().lower() == "none":
        return "none"
    if value.strip().isdigit():
        return int(value)
    raise argparse.ArgumentTypeError("takes the latest conversation comment id the plan saw, or none")


def conversation_reply_refusal(target, login, comments, reviews):
    """Why the user may not answer the PR-level comment `target`, or None.

    Only a person's comment (not a bot's, not the user's own), posted after the
    user's last PR-level comment or review, that speaks to the user: it
    @mentions them, quotes them, or directly follows their own comment or
    review in the conversation.
    """
    me = login.lower()
    author = login_of(target, "user")
    cid = target.get("id")
    if is_bot(author, (target.get("user") or {}).get("type")):
        return "comment %s is from a bot; a bot is not answered in the conversation" % cid
    if author.lower() == me:
        return "comment %s is your own" % cid
    at = iso_time(target.get("created_at")) or EPOCH
    mine_comments = [c for c in comments if login_of(c, "user").lower() == me]
    mine_reviews = submitted_by(reviews, login)
    stamps = [iso_time(c.get("created_at")) for c in mine_comments] + \
        [iso_time(r.get("submitted_at")) for r in mine_reviews]
    stamps = [s for s in stamps if s is not None]
    if stamps and max(stamps) >= at:
        return ("comment %s predates your last PR-level comment or review; only what came after it "
                "is answered" % cid)
    if mentions(target.get("body"), login):
        return None
    texts = [squash(x.get("body")) for x in mine_comments + mine_reviews if (x.get("body") or "").strip()]
    if quotes(target.get("body"), texts):
        return None
    earlier = [(iso_time(c.get("created_at")), login_of(c, "user")) for c in comments
               if c.get("id") != cid and not is_bot(login_of(c, "user"), (c.get("user") or {}).get("type"))]
    earlier += [(iso_time(r.get("submitted_at")), login_of(r, "user")) for r in reviews
                if r.get("state") != "PENDING" and not is_bot(login_of(r, "user"), (r.get("user") or {}).get("type"))]
    earlier = [row for row in earlier if row[0] is not None and row[0] < at]
    if earlier and max(earlier, key=lambda row: row[0])[1].lower() == me:
        return None
    return ("comment %s neither @mentions you nor follows your own comment or review; it is someone "
            "else's conversation" % cid)


def cmd_comment(a):
    """Post a PR-level conversation comment the user approved.

    The plan saw the conversation up to --expect-latest; anything newer from
    someone else means they spoke while the user was deciding, so the plan is
    stale. The user's own newer comments (posted by this same plan) are not.
    """
    require_open(a.repo, a.pr)
    require_head(a.repo, a.pr, a.commit)
    body = read_body(a.body_file, "comment")
    login = current_login()
    comments = conversation_items(a.repo, a.pr)
    latest = latest_id(comments)
    expected = None if a.expect_latest == "none" else a.expect_latest
    # The user's own newer PR-level comments (an earlier `comment` of this same
    # plan) do not make it stale; anyone else's do.
    newer = [c for c in comments if isinstance(c.get("id"), int) and not isinstance(c.get("id"), bool)
             and (expected is None or c["id"] > expected)]
    gone = expected is not None and all(c.get("id") != expected for c in comments)
    if latest != expected and (gone or any(login_of(c, "user").lower() != login.lower() for c in newer)):
        raise ValueError("the conversation changed since the plan (latest comment %s, expected %s); "
                         "re-read it and ask again" % (latest if latest is not None else "none", a.expect_latest))
    if a.in_reply_to is not None:
        target = next((c for c in comments if c.get("id") == a.in_reply_to), None)
        if target is None:
            raise ValueError("comment %s is not in this pull request's conversation" % a.in_reply_to)
        refusal = conversation_reply_refusal(target, login, comments, all_reviews(a.repo, a.pr))
        if refusal:
            raise ValueError(refusal)
    if a.dry_run:
        print(json.dumps({"would_comment": body, "in_reply_to": a.in_reply_to, "commit": a.commit}))
        return
    require_head(a.repo, a.pr, a.commit)
    posted = json.loads(gh(["api", f"repos/{a.repo}/issues/{a.pr}/comments", "--method", "POST",
                            "--input", "-"], json.dumps({"body": body})))
    print(json.dumps({"posted_comment": posted.get("id"), "in_reply_to": a.in_reply_to,
                      "url": posted.get("html_url")}))


def full_sha(value, flag):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("%s needs a full 40-character SHA" % flag)
    return value


def observe(repo, pr):
    """What a snapshot and a recheck compare: one read of everything a plan rests on."""
    login = current_login()
    pull = json.loads(gh(["api", f"repos/{repo}/pulls/{pr}"]))
    if not isinstance(pull, dict):
        raise ValueError("GitHub returned no pull request %s" % pr)
    reviews = all_reviews(repo, pr)
    draft = next((r for r in reviews if r.get("state") == "PENDING"
                  and login_of(r, "user").lower() == login.lower()), None)
    meta = {}
    every = fetch_threads(repo, pr, meta=meta)
    if draft is not None:
        staged = review_comments(repo, pr, draft["id"])
        # Which threads the draft's staged replies answer: a reply staged on a
        # thread that changed since the plan must not be published as is.
        owner = {c.get("databaseId"): t["id"] for t in every for c in t["comments"]["nodes"]
                 if c.get("databaseId") is not None}
        draft = {"id": draft["id"],
                 "fingerprint": review_fingerprint(draft.get("body"), staged),
                 "reply_threads": sorted({owner.get(c.get("in_reply_to_id"), "unplaced")
                                          for c in staged if c.get("in_reply_to_id")})}
    threads = [t for t in every if t["comments"]["nodes"] and not draft_comment(t["comments"]["nodes"][0])]
    user = pull.get("user") if isinstance(pull.get("user"), dict) else {}
    gql_author = meta.get("author") if isinstance(meta.get("author"), dict) else {}
    return {"login": login, "state": (pull.get("state") or "").lower(), "merged": bool(pull.get("merged")),
            "head": (pull.get("head") or {}).get("sha"),
            "title": visible(pull.get("title") or ""),
            "url": pull.get("html_url") or "",
            "author": {"login": (gql_author.get("login") or user.get("login") or ""),
                       "name": visible(gql_author.get("name") or user.get("name") or "")},
            "changed_files": pull.get("changed_files"),
            "additions": pull.get("additions"),
            "deletions": pull.get("deletions"),
            "draft": draft,
            "my_reviews": [{"id": r.get("id"), "state": r.get("state"), "commit": r.get("commit_id")}
                           for r in submitted_by(reviews, login)],
            "conversation": conversation_items(repo, pr), "threads": threads}


def thread_latest(threads):
    return {t["id"]: t["comments"]["nodes"][-1].get("databaseId") for t in threads}


def cmd_snapshot(a):
    """Record what the plan shown to the user rests on, for `recheck` after the answer."""
    full_sha(a.commit, "--commit")
    seen = observe(a.repo, a.pr)
    snap = {"repo": a.repo, "pr": a.pr, "commit": a.commit,
            "taken_at": datetime.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "state": seen["state"], "merged": seen["merged"], "head": seen["head"],
            "title": seen["title"], "url": seen["url"], "author": seen["author"],
            "changed_files": seen["changed_files"], "additions": seen["additions"],
            "deletions": seen["deletions"],
            "draft": seen["draft"],
            "my_reviews": seen["my_reviews"], "latest_conversation": latest_id(seen["conversation"]),
            "threads": thread_latest(seen["threads"])}
    if a.out:
        from state import atomic_write
        atomic_write(os.path.abspath(a.out), snap)
    print(json.dumps(snap, indent=1))


def read_snapshot(path, repo, pr):
    try:
        snap = json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        raise ValueError("cannot read --snapshot %s: %s" % (path, error)) from None
    if (not isinstance(snap, dict) or not isinstance(snap.get("threads"), dict)
            or not isinstance(snap.get("my_reviews"), list) or "draft" not in snap):
        raise ValueError("--snapshot %s is not a file `snapshot` wrote" % path)
    full_sha(snap.get("commit"), "the snapshot's commit")
    if str(snap.get("repo", repo)).lower() != repo.lower() or snap.get("pr", pr) != pr:
        raise ValueError("--snapshot %s was taken for %s#%s, not this pull request"
                         % (path, snap.get("repo"), snap.get("pr")))
    return snap


def cmd_recheck(a):
    """What changed since `snapshot`, and which parts of the plan are still safe.

    Run after the user answers. Exit 0 whatever drifted: the answer is data
    for the caller, which applies `valid` and re-reviews or re-asks the rest.
    """
    snap = read_snapshot(a.snapshot, a.repo, a.pr)
    seen = observe(a.repo, a.pr)
    open_ = seen["state"] == "open"
    head_moved = seen["head"] != snap["commit"]
    draft_changed = seen["draft"] != snap.get("draft")
    known = {r.get("id") for r in snap["my_reviews"] if isinstance(r, dict)}
    new_reviews = [r for r in seen["my_reviews"] if r["id"] not in known]
    before = snap.get("latest_conversation")
    before = before if isinstance(before, int) and not isinstance(before, bool) else None
    new_conversation = sorted(c["id"] for c in seen["conversation"] if isinstance(c.get("id"), int)
                              and (before is None or c["id"] > before))
    old, now = snap["threads"], thread_latest(seen["threads"])
    changed = sorted(t for t in old if now.get(t) != old[t])
    new_threads = sorted(t for t in now if t not in old)
    publishable = open_ and not head_moved
    # Submitting the draft publishes its staged replies too, so a reply staged
    # on a thread that changed (or can no longer be placed) blocks the submit
    # until a reviewer refreshes the draft.
    staged_on = set((seen["draft"] or {}).get("reply_threads") or [])
    stale_staged = sorted(t for t in staged_on if t in changed or t == "unplaced" or t not in now)
    replies, resolves = [], []
    if publishable:
        texts = review_texts_of(a.repo, a.pr, seen["login"])
        for thread in seen["threads"]:
            if thread["id"] not in old or thread["id"] in changed:
                continue
            standing = thread_participation(thread["comments"]["nodes"], seen["login"], texts)
            if standing["participated"]:
                replies.append(thread["id"])
            if standing["started_by_me"] and not thread.get("isResolved"):
                resolves.append(thread["id"])
    print(json.dumps({"open": open_, "merged": seen["merged"], "head_moved": head_moved, "head": seen["head"],
                      "draft_changed": draft_changed, "my_new_reviews": new_reviews,
                      "new_conversation": new_conversation, "changed_threads": changed,
                      "new_threads": new_threads, "stale_staged_replies": stale_staged,
                      "valid": {"submit": publishable and not draft_changed and not new_reviews
                                and not stale_staged,
                                "replies": replies, "resolves": resolves,
                                "comments": publishable and not new_conversation}}, indent=1))


def cmd_verdict(a):
    """The recorded verdict for this PR, and whether it stands at the pinned head."""
    files = pinned_files(a.repo, a.pr, a.commit)
    unlisted = unlisted_count(a.repo, a.pr, files)
    diff = diff_fingerprint(files)
    prior = load_verdict(a.repo, a.pr)
    shown = {k: v for k, v in prior.items() if k != "patches"} if prior else None
    patches = (prior or {}).get("patches")
    earlier = (prior or {}).get("carried_to") or (prior or {}).get("head")
    print(json.dumps({"repo": a.repo, "pr": a.pr, "commit": a.commit, "diff_fingerprint": diff,
                      "prior": shown, "diff_unchanged": bool(prior) and prior.get("diff") == diff and not unlisted,
                      "standing_ready": standing_ready(prior, diff) and not unlisted,
                      "unlisted": unlisted,
                      # An earlier head with per-file coverage: `delta --since` it.
                      "incremental_since": earlier if isinstance(patches, dict) and earlier != a.commit else None},
                     indent=1))


EVENTS = {READY: "APPROVE", NEUTRAL: "COMMENT", BLOCKING: "REQUEST_CHANGES"}


def submit_refusal(event, prior, commit, decision):
    """Why `event` may not be submitted at `commit`, or None.

    The event follows the verdict recorded at that head. COMMENT says least and
    is always allowed; approving or requesting changes against the verdict is
    the user's call, so it needs their decision in words, not a placeholder.
    """
    if not isinstance(prior, dict) or commit not in (prior.get("head"), prior.get("carried_to")):
        return "no verdict is recorded at %s; review this head before submitting" % commit
    expected = EVENTS.get(prior.get("verdict"))
    if event in (expected, "COMMENT"):
        return None
    if isinstance(decision, str) and decision.strip() and not templated(decision):
        return None
    return ("the verdict at this head is %s, which submits as %s or COMMENT; submitting %s needs "
            "--user-decision stating the user's choice" % (prior.get("verdict"), expected, event))


def note_submission(repo, pr, info):
    """Keep what was submitted beside the verdict it followed."""
    from state import _locked, atomic_write, load, state_file
    path = state_file(VERDICT_STATE)
    with _locked(path):
        data = load(path)
        record = ((data.get(repo) or {}).get("verdicts") or {}).get(str(pr))
        if isinstance(record, dict):
            record["submitted"] = info
            atomic_write(path, data)


def cmd_submit(a):
    """Submit the reviewed head's draft once the user said so.

    Only a draft this script staged and nobody edited since: one the user
    changed is theirs to submit. Without an open draft, a review with only a
    body is created and submitted in one call, which is how a later round
    approves after the author answered every finding. COMMENT and
    REQUEST_CHANGES carry a message; an approval may be bare. Never retried.
    """
    require_open(a.repo, a.pr)
    require_head(a.repo, a.pr, a.commit)
    prior = load_verdict(a.repo, a.pr)
    refusal = submit_refusal(a.event, prior, a.commit, a.user_decision)
    if refusal:
        raise ValueError(refusal)
    summary = Path(a.body_file).read_text().strip() if a.body_file else ""
    if not summary and a.event != "APPROVE":
        raise ValueError("%s needs a review body; pass --body-file with a one- or two-sentence summary"
                         % a.event)
    if summary:
        lint_text(summary, "the review summary")
    review = pending_review(a.repo, a.pr)
    comments = review_comments(a.repo, a.pr, review["id"]) if review is not None else []
    expect = getattr(a, "expect_draft", None)
    if expect is not None:
        found = review_fingerprint(review.get("body"), comments) if review is not None else None
        if found != (None if expect == "none" else expect):
            print(json.dumps({"refused": True, "review_id": review["id"] if review else None, "reason": (
                "the open draft is not the one the plan was made on (expected %s, found %s); "
                "recheck and ask again" % (expect, found or "none"))}, indent=1))
            sys.exit(3)
    body = summary
    if review is not None:
        if not owns(review, comments, read_receipt(a.repo, a.pr, review["id"])):
            print(json.dumps({"refused": True, "review_id": review["id"], "reason": (
                "the pending review was not staged here or was edited after staging; "
                "the user submits it themselves on GitHub")}, indent=1))
            sys.exit(3)
        if review.get("commit_id") != a.commit:
            raise ValueError("the pending review is anchored to another head; re-review before submitting")
        body = "\n\n".join(part for part in (summary, (review.get("body") or "").strip()) if part)
    if body:
        lint_text(body, "the review body")
    payload = {"event": a.event}
    if body:
        payload["body"] = body
    if a.dry_run:
        print(json.dumps({"would_submit": review["id"] if review else None, "commit": a.commit, **payload},
                         indent=1))
        return
    require_head(a.repo, a.pr, a.commit)
    if review is not None:
        route = f"repos/{a.repo}/pulls/{a.pr}/reviews/{review['id']}/events"
    else:
        route = f"repos/{a.repo}/pulls/{a.pr}/reviews"
        payload["commit_id"] = a.commit
    submitted = json.loads(gh(["api", route, "--method", "POST", "--input", "-"], json.dumps(payload)))
    info = {"event": a.event, "review_id": submitted.get("id"), "head": a.commit, "at": int(time.time())}
    if a.user_decision and a.event != EVENTS.get(prior.get("verdict")):
        info["decision"] = review_learnings.clean(a.user_decision, 300)
    note_submission(a.repo, a.pr, info)
    print(json.dumps({"submitted": submitted.get("id"), "event": a.event, "state": submitted.get("state"),
                      "commit": a.commit, "url": submitted.get("html_url")}, indent=1))


def restore_draft(repo, pr, cleared):
    """Put back an owned draft deleted for a replacement that then failed."""
    if not cleared or not cleared.get("deleted"):
        return
    backup = cleared["backup"]
    print(f"replacement failed; prior draft is recoverable from {backup}", file=sys.stderr)
    try:
        previous = json.loads(Path(backup).read_text())
        if pending_review(repo, pr) is None:
            old = previous["review"]
            roots = [c for c in previous["comments"] if not c.get("in_reply_to_id")]
            restored = post_review(repo, pr, old["commit_id"],
                                   [restore_anchor(c) for c in roots], old.get("body") or "")
            # Replies go back onto their threads, inside the restored draft. A
            # reply answers a submitted comment, so its in_reply_to_id (part of
            # the receipt) is the same before and after.
            lost = 0
            for reply in previous.get("replies") or []:
                try:
                    graphql(REPLY_MUTATION, {"thread": reply["thread_id"], "review": restored["node_id"],
                                             "body": reply["body"]})
                except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                    lost += 1
            if lost:
                print(f"{lost} reply(ies) could not be restored; recovery snapshot retained", file=sys.stderr)
            remember_posted(repo, pr, restored, previous["comments"],
                            restored.get("body") or old.get("body") or "", previous.get("learn"))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("automatic restoration unavailable; recovery snapshot retained", file=sys.stderr)


def cmd_stage(a):
    with invocation_cache():
        _cmd_stage(a)


def _cmd_stage(a):
    with open(a.input) as fh:
        data = json.load(fh)
    comments, notes, reviewed, verdict, override = stage_request(data)
    if len(comments) > MAX_STAGE_COMMENTS:
        print(
            f"input error: {len(comments)} comments exceeds the cap of {MAX_STAGE_COMMENTS}; "
            "a review this wide should be narrowed, not staged",
            file=sys.stderr,
        )
        sys.exit(2)
    comments, filtered = confidence_filter(comments)
    suppressed = review_learnings.check_suppressed(data.get("suppressed") if isinstance(data, dict) else None,
                                                   a.repo)
    validation = validation_request(data.get("validation") if isinstance(data, dict) else None)
    since = getattr(a, "since", None)

    files = pinned_files(a.repo, a.pr, a.commit)
    rules = generated_rules(a.repo, a.pr)
    diff = diff_fingerprint(files)
    prior = load_verdict(a.repo, a.pr)
    carried_files = set()
    if since:
        carried_files = carried_paths(files, prior, since)
        blocker = incremental_blocker(a.repo, a.pr, carried_files)
        if blocker:
            raise ValueError(blocker)
    coverage = review_coverage(files, reviewed, rules, carried_files, since,
                               unlisted_count(a.repo, a.pr, files))
    narrowed, learn = [], {}
    staged, snapped, dropped = validate_comments(comments, build_maps(files), narrowed, learn)
    # A finding that failed to anchor is carried in the review body; only input
    # with nothing renderable in it is omitted. `complete` therefore means every
    # finding reached the author, not that every finding reached a diff line.
    body, carried, overflow = render_body(notes, [d for d in dropped if representable(d)])
    omitted = [d for d in dropped if not representable(d)] + overflow
    severities = severity_counts(comments)
    refusal = verdict_refusal(verdict, len(staged) + len(carried) + len(notes), coverage, prior, diff, override,
                              severities, len(notes))
    if refusal:
        raise ValueError(refusal)
    report = {"repo": a.repo, "pr": a.pr, "commit": a.commit, "complete": False, "review_created": False,
              "staged": len(staged), "carried": len(carried), "notes": len(notes), "omitted": omitted,
              "snapped": snapped, "dropped": dropped, "narrowed": narrowed, "filtered": filtered,
              "suppressed": suppressed, "validation": validation, "verdict": verdict,
              "severities": severities, "diff_fingerprint": diff, "coverage": coverage,
              "patches": covered_patches(files, coverage, reviewed)}
    if standing_ready(prior, diff) and verdict != READY:
        report.update(verdict_override=override.strip(), prior_verdict=prior)
    for d in carried:
        print(f"carried in review body: {d.get('path')}:{d.get('line')}: {d['reason']}", file=sys.stderr)
    for d in omitted:
        print(f"omitted: {d.get('path')}:{d.get('line')}: {d['reason']}", file=sys.stderr)

    if a.dry_run:
        report["comments"] = staged
        report["body"] = body
        print(json.dumps(report, indent=1))
        return
    if not staged and not carried and not notes:
        if comments:
            print(json.dumps({**report, "note": "nothing renderable in the input; no review created"}))
            return
        # Check the head before deleting anything: a moved head means this
        # review is stale, and the draft it would replace must survive.
        require_head(a.repo, a.pr, a.commit)
        cleared = None
        if a.replace_pending:
            cleared, refusal = clear_pending_guarded(a.repo, a.pr, a.force)
            if refusal:
                print(json.dumps(refusal, indent=1))
                sys.exit(3)
            if cleared.get("deleted"):
                report["deleted_pending"] = cleared["deleted"]
        try:
            require_head(a.repo, a.pr, a.commit)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError):
            restore_draft(a.repo, a.pr, cleared)
            raise
        save_verdict(a.repo, a.pr, verdict_record(verdict, a.commit, diff, report))
        print(json.dumps({**report, "complete": True, "note": "no findings; nothing created"}, indent=1))
        return

    require_head(a.repo, a.pr, a.commit)
    cleared = None
    if a.replace_pending:
        # Refuse (and print the report) BEFORE posting anything new; never
        # discard a pending review that isn't fully ours to begin with.
        cleared, refusal = clear_pending_guarded(a.repo, a.pr, a.force)
        if refusal:
            print(json.dumps(refusal, indent=1))
            sys.exit(3)
        if cleared.get("deleted"):
            report["deleted_pending"] = cleared["deleted"]

    try:
        require_head(a.repo, a.pr, a.commit)
        review = post_review(a.repo, a.pr, a.commit, staged, body)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError):
        # Never retry uncertain publication or reinterpret anchors at a new
        # head. Retain a local recovery snapshot of any replaced owned draft.
        restore_draft(a.repo, a.pr, cleared)
        raise
    remember_posted(a.repo, a.pr, review, staged, review.get("body") or body, learn)

    report.update({"complete": not omitted, "review_created": True, "review_id": review["id"],
                   "state": review["state"], "staged": len(staged), "carried": len(carried)})
    if not omitted:
        save_verdict(a.repo, a.pr, verdict_record(verdict, a.commit, diff, report))
    print(json.dumps(report, indent=1))


def verdict_record(verdict, head, diff, report):
    record = {"verdict": verdict, "head": head, "diff": diff, "at": int(time.time())}
    if report.get("verdict_override"):
        record["override"] = report["verdict_override"]
    # How each blocking finding was validated, when the reviewer said.
    if isinstance(report.get("validation"), list) and report["validation"]:
        record["validation"] = report["validation"]
    # Per-file coverage at this head, which a later `--since` pass carries for
    # every file whose patch is unchanged. watch_review records through here
    # too, so a watcher-recorded head carries the same evidence.
    if isinstance(report.get("patches"), dict):
        record["patches"] = report["patches"]
    coverage = report.get("coverage")
    if isinstance(coverage, dict) and coverage.get("carried_from"):
        record["carried_from"] = coverage["carried_from"]
    # Whether this pass covered every changed non-generated file, read or
    # carried. The watcher treats a head recorded with complete coverage as
    # reviewed whatever the verdict (full_coverage), so it is derived from the
    # unreviewed list itself, never from a `complete` flag beside it.
    if isinstance(coverage, dict) and isinstance(coverage.get("unreviewed"), list):
        record["coverage_complete"] = not coverage["unreviewed"]
        record["coverage_counts"] = {
            "changed": _count(coverage.get("files_changed")),
            "reviewed": _count(coverage.get("files_reviewed")),
            "carried": _count(coverage.get("carried")),
            "generated": _count(coverage.get("files_skipped_generated")),
            "unreviewed": len(coverage["unreviewed"]),
        }
    return record


def _count(value):
    if isinstance(value, list):
        return len(value)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def full_coverage(record):
    """Whether a verdict record says every changed non-generated file was reviewed or carried.

    A record written before coverage_complete existed says nothing, so only a
    ready-to-merge one counts: stage has refused ready-to-merge with an
    unreviewed file ever since it began recording verdicts.
    """
    if not isinstance(record, dict):
        return False
    if "coverage_complete" in record:
        return record["coverage_complete"] is True
    return record.get("verdict") == READY


COMMANDS = {
    "map": cmd_map,
    "extract": cmd_extract,
    "pending": cmd_pending,
    "clear-pending": cmd_clear_pending,
    "leave-pending": cmd_leave_pending,
    "threads": cmd_threads,
    "discussion": cmd_discussion,
    "resolve-thread": cmd_resolve_thread,
    "reply": cmd_reply,
    "comment": cmd_comment,
    "stage": cmd_stage,
    "submit": cmd_submit,
    "snapshot": cmd_snapshot,
    "recheck": cmd_recheck,
    "verdict": cmd_verdict,
    "show": cmd_show,
    "delta": cmd_delta,
    "repo-rules": cmd_repo_rules,
    "learnings": cmd_learnings,
}


def build_parser():
    """The command line; check.py parses the documented invocations against it."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in COMMANDS:
        sp = sub.add_parser(name)
        sp.add_argument("-R", "--repo", required=True, help="OWNER/REPO of the PR's base repo")
        sp.add_argument("-n", "--pr", required=name != "learnings", type=int)
        if name == "learnings":
            sp.add_argument("action", choices=("list", "forget", "harvest"))
            sp.add_argument("--id", action="append", help="with forget: an entry id from list (repeatable)")
            sp.add_argument("--all", action="store_true", help="with forget: every entry for this repository")
            sp.add_argument("--limit", type=int, help="with list: at most this many entries (default %d)"
                                                      % LEARNINGS_LIMIT)
            sp.add_argument("--paths", nargs="+", metavar="PATH",
                            help="with list: only entries whose path glob covers one of these paths")
        if name == "clear-pending":
            sp.add_argument("--force", action="store_true",
                             help="delete even if it holds comments not staged by this script, "
                                  "or the user chose to leave it pending")
        if name in ("map", "extract", "resolve-thread", "reply", "verdict", "delta", "repo-rules", "comment", "snapshot"):
            sp.add_argument("--commit", required=True, help="full reviewed head SHA")
        if name == "extract":
            sp.add_argument("paths", nargs="*")
        if name == "show":
            sp.add_argument("--commit", required=True, help="full SHA to read at (the reviewed head)")
            sp.add_argument("path", help="repository-relative file or directory; '' for the root")
            sp.add_argument("--lines", help="START:END, 1-based and inclusive; either side optional")
        if name == "delta":
            sp.add_argument("--since", required=True, help="full SHA of the earlier completely reviewed head")
        if name in ("threads", "discussion"):
            sp.add_argument("--all", action="store_true", help="include resolved threads")
        if name == "discussion":
            sp.add_argument("--commit", help="full head SHA the review is pinned to (default: the current head)")
            sp.add_argument("--paths", nargs="+", metavar="PATH",
                            help="threads on these paths or globs only (default: the files changed at the head)")
            sp.add_argument("--limit", type=int, help="newest N of each kind (default %d)" % DISCUSSION_LIMIT)
            sp.add_argument("--since", metavar="ISO", help="only what was said at or after this date or time")
        if name in ("resolve-thread", "reply"):
            sp.add_argument("--expect-latest", type=int, metavar="COMMENT_ID",
                            help="refuse if anyone but the current user commented in the thread after "
                                 "this one: someone replied after the plan was made")
        if name == "resolve-thread":
            sp.add_argument("--evidence-file", required=True, help="JSON object: thread_id, head_sha, explanation")
            sp.add_argument("--thread-id", required=True, help="PRRT_... thread node id")
            sp.add_argument("--dry-run", action="store_true")
        if name == "reply":
            sp.add_argument("--thread-id", required=True, help="PRRT_... thread node id")
            sp.add_argument("--body-file", required=True, help="file holding the reply body")
            sp.add_argument("--post", action="store_true",
                             help="publish now instead of staging: only with no pending review open")
            sp.add_argument("--dry-run", action="store_true")
        if name == "comment":
            sp.add_argument("--body-file", required=True, help="file holding the comment body")
            sp.add_argument("--expect-latest", required=True, type=expect_latest_arg, metavar="ID|none",
                            help="the latest conversation comment id the plan saw, or none")
            sp.add_argument("--in-reply-to", type=int, metavar="ISSUE_COMMENT_ID",
                            help="the conversation comment this answers")
            sp.add_argument("--dry-run", action="store_true")
        if name == "submit":
            sp.add_argument("--commit", required=True, help="full reviewed head SHA the verdict was recorded at")
            sp.add_argument("--event", required=True, choices=tuple(EVENTS.values()))
            sp.add_argument("--body-file", help="file holding a short review summary (required for COMMENT "
                                                "and REQUEST_CHANGES, optional for APPROVE), placed above "
                                                "anything the draft's body carries")
            sp.add_argument("--user-decision", help="the user's own choice, when the event differs from "
                                                    "the verdict's and is not COMMENT")
            sp.add_argument("--expect-draft", metavar="FINGERPRINT|none",
                            help="refuse (exit 3) unless the open draft is the one `snapshot` recorded")
            sp.add_argument("--dry-run", action="store_true")
        if name == "snapshot":
            sp.add_argument("--out", metavar="FILE", help="also write the snapshot to FILE")
        if name == "recheck":
            sp.add_argument("--snapshot", required=True, metavar="FILE", help="a file `snapshot --out` wrote")
        if name == "stage":
            sp.add_argument("--commit", required=True, help="head SHA (headRefOid) to anchor comments to")
            sp.add_argument("--input", required=True, help="JSON file with the comments array")
            sp.add_argument("--replace-pending", action="store_true")
            sp.add_argument("--since", help="earlier completely reviewed head: carry coverage for files "
                                             "whose patch is unchanged since then")
            sp.add_argument("--force", action="store_true",
                             help="with --replace-pending, delete even if it holds "
                                  "comments not staged by this script, or the user chose to leave it pending")
            sp.add_argument("--dry-run", action="store_true")
    return p


def main():
    a = build_parser().parse_args()
    try:
        with invocation_cache():
            a.repo = canonical_repo(a.repo)
            if a.cmd in REVIEWING:
                require_not_own(a.repo, a.pr)
            COMMANDS[a.cmd](a)
    except subprocess.TimeoutExpired:
        print("gh timed out; inspect remote state before retrying a mutation", file=sys.stderr)
        sys.exit(1)
    except subprocess.CalledProcessError as e:
        print(f"gh failed: {e.stderr.strip() if e.stderr else e}", file=sys.stderr)
        sys.exit(1)
    except (KeyError, ValueError, OSError) as e:
        print(f"input error: {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
