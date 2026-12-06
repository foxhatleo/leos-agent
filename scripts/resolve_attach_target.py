#!/usr/bin/env python3
"""Resolve an identifier (PR number/URL, branch name, or ticket id) to everything
`/attach-pr` needs: the branch, its PR, and the working directory to attach from.

Prints a single JSON object to stdout:

  {"status": "ok", "branch": ..., "pr_number": ..., "pr_url": ..., "base_ref": ...,
   "pr_state": ..., "pr_title": ..., "workdir": ... | null, "workdir_kind": ...,
   "attach_command": ...}
  {"status": "ambiguous", "message": ..., "candidates": [ {...}, ... ]}
  {"status": "error", "message": ...}

Exit code is 0 for "ok" and 1 otherwise, so callers can branch on it directly.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
from hashlib import sha256

PR_NUM_RE = re.compile(r"#?(\d+)", re.ASCII)
CANONICAL_PR_URL_RE = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9]\d*)", re.ASCII)
PR_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9]\d*)"
    r"(?:/(?:files|commits)?)?(?:#[A-Za-z0-9_.:/-]+)?",
    re.ASCII,
)
TICKET_RE = re.compile(r"([A-Za-z][A-Za-z0-9]*)-(\d+)", re.ASCII)
SAFE_REF_RE = re.compile(r"^(?!-)[A-Za-z0-9][A-Za-z0-9._/-]*$")
# The owner segment of a remote URL: scp-like `host:owner/repo`, or any
# scheme's `/owner/repo` path. Host aliases from ssh config are fine.
REMOTE_OWNER_RE = re.compile(r"(?:^[^/:@]+@[^/:]+:|^[^/:]+:(?!//)|://[^/]+/)([A-Za-z0-9_.-]+)/[^/]+?(?:\.git)?/?$")

# `gh pr list --head` matches the branch name only, so a fork's PR with the
# same branch name comes back too; the owner fields tell the two apart.
PR_FIELDS = "number,url,headRefName,baseRefName,state,title,isCrossRepository,headRepositoryOwner"


def run(cmd, cwd=None):
    """Run a command, returning (returncode, stdout, stderr) with output stripped."""
    try:
        p = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def die(message):
    print(json.dumps({"status": "error", "message": message}, indent=2))
    sys.exit(1)


def emit(payload):
    print(json.dumps(payload, indent=2))
    sys.exit(0 if payload.get("status") == "ok" else 1)


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def clean_title(text):
    """Strip ANSI, control, newline, and invisible format/bidi characters from PR titles."""
    if not isinstance(text, str):
        return ""
    text = ANSI_RE.sub("", text)
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Zl", "Zp"):
            out.append(" ")
        elif cat != "Cf":
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def is_safe_pr_url(url):
    """Accept only a canonical public GitHub pull-request URL."""
    if not isinstance(url, str):
        return False
    m = CANONICAL_PR_URL_RE.fullmatch(url)
    return bool(m) and m.group(1) not in (".", "..") and m.group(2) not in (".", "..")


def is_safe_ref(ref):
    """Keep refs shell-safe *and* ask Git to enforce its ref grammar."""
    if not isinstance(ref, str) or not SAFE_REF_RE.fullmatch(ref):
        return False
    rc, _, _ = run(["git", "check-ref-format", "--branch", ref])
    return rc == 0


def suggested_worktree(root, branch):
    """<root>/.claude/worktrees/<branch-dashed>-<10-hex digest>.

    <branch-dashed> is the branch with slashes turned into dashes; the first 10
    hex digits of the branch's SHA-256 keep `a/b` and `a-b` apart."""
    readable = branch.replace("/", "-")
    digest = sha256(branch.encode("utf-8")).hexdigest()[:10]
    return os.path.join(root, ".claude", "worktrees", f"{readable}-{digest}")


def build_attach_command(workdir, pr_url, base_ref, branch, rtk=True):
    """Build the intentional compound attach command with every value quoted.

    rtk's Bash hook splits the command and rewrites `gh pr create` to
    `rtk gh pr create`, which runs the real gh and skips the stub function. An
    unconditional `RTK_DISABLED=1` prefix ensures rtk never fails open into a
    real `gh pr create --draft`.

    A user alias named gh (a 1Password-style `alias gh='op plugin run -- gh'`
    is common) is expanded wherever gh stands in command position. `gh() {`
    then becomes a syntax error in bash, and an expanded call would reach the
    wrapper rather than the stub. The `function` keyword names the function
    outside command position, and `\\gh` suppresses alias expansion while still
    finding the function; the desktop app's `\\bgh\\s+pr\\s+create\\b` still
    matches."""
    del rtk
    return (
        'function gh { echo "$PR_URL"; }; '
        f"cd {shlex.quote(workdir)} && "
        f"RTK_DISABLED=1 PR_URL={shlex.quote(pr_url)} \\gh pr create --draft "
        f"--base {shlex.quote(base_ref)} --head {shlex.quote(branch)}"
    )


def rtk_configured():
    """Whether a Claude settings file or plugin registers rtk's Bash hook."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import settings_probe
        return settings_probe.output_compressors("claude")["configured"]
    except Exception:
        return False


# --- environment checks ----------------------------------------------------


def repo_root():
    rc, out, _ = run(["git", "rev-parse", "--show-toplevel"])
    if rc != 0:
        die("not inside a git repository, cd into the repo before running /attach-pr")
    return out


def require_gh():
    if not shutil.which("gh"):
        die("`gh` is not installed or not on PATH; /attach-pr needs the GitHub CLI")
    rc, _, err = run(["gh", "auth", "status"])
    if rc != 0:
        die(f"`gh` is not authenticated: {err or 'run `gh auth login`'}")


def name_with_owner():
    rc, out, err = run(["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])
    if rc != 0:
        die(f"could not determine the GitHub repo for this directory: {err}")
    return out


# --- git helpers -----------------------------------------------------------


def worktrees():
    """Map branch name -> worktree path, from `git worktree list --porcelain`."""
    rc, out, _ = run(["git", "worktree", "list", "--porcelain"])
    if rc != 0:
        return {}
    result, path = {}, None
    for line in out.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree ") :]
        elif line.startswith("branch ") and path:
            branch = line[len("branch ") :]
            if branch.startswith("refs/heads/"):
                result[branch[len("refs/heads/") :]] = path
    return result


def branch_exists_local(branch):
    rc, _, _ = run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
    return rc == 0


def branch_exists_remote(branch):
    ref = f"refs/heads/{branch}"
    remote = push_remote(branch)
    remotes = [remote] if remote == "origin" else [remote, "origin"]
    for rem in remotes:
        rc, out, _ = run(["git", "ls-remote", "--heads", rem, ref])
        if rc == 0 and any(line.split("\t", 1)[-1] == ref for line in out.splitlines()):
            return True
    return False


def all_known_branches():
    rc, out, _ = run(
        [
            "git",
            "for-each-ref",
            "--format=%(refname:short)",
            "refs/heads",
            "refs/remotes/origin",
        ]
    )
    if rc != 0:
        return []
    names = []
    for ref in out.splitlines():
        name = ref[len("origin/") :] if ref.startswith("origin/") else ref
        if name and name != "HEAD" and name not in names:
            names.append(name)
    return names


def push_remote(branch):
    """The remote `git push` uses for this branch, in Git's own order."""
    keys = ([f"branch.{branch}.pushRemote"] if branch else []) + ["remote.pushDefault"]
    keys += [f"branch.{branch}.remote"] if branch else []
    for key in keys:
        rc, out, _ = run(["git", "config", "--get", key])
        if rc == 0 and out:
            return out
    return "origin"


def remote_owner(remote):
    rc, url, _ = run(["git", "remote", "get-url", "--push", remote])
    match = REMOTE_OWNER_RE.search(url) if rc == 0 else None
    return match.group(1) if match else None


def accepted_owners(repo, branch, cache=None):
    """Whose PR heads count as this checkout's: the repo owner, plus the push
    remote's owner when that differs, as in a fork whose PRs are cross-
    repository from the user's own fork."""
    cache = {} if cache is None else cache
    if branch not in cache:
        owners = {repo.split("/", 1)[0].lower()}
        owner = remote_owner(push_remote(branch))
        if owner:
            owners.add(owner.lower())
        cache[branch] = owners
    return cache[branch]


def head_owner(pr):
    owner = pr.get("headRepositoryOwner")
    login = owner.get("login") if isinstance(owner, dict) else None
    return re.sub(r"[^A-Za-z0-9_.-]", "", login)[:39] if isinstance(login, str) else None


def is_own(pr, owners):
    """A head in this repo, or in an accepted owner's fork. A PR without the
    owner fields (a deleted fork, an older gh) is not presumed ours."""
    if pr.get("isCrossRepository") is False:
        return True
    login = head_owner(pr)
    return bool(login) and login.lower() in owners


def describe_foreign(prs):
    return ", ".join(f"#{p.get('number')} ({head_owner(p) or 'unknown owner'})" for p in prs)


# --- PR lookups ------------------------------------------------------------


def pr_by_number(number):
    rc, out, err = run(["gh", "pr", "view", str(number), "--json", PR_FIELDS])
    if rc != 0:
        if "Could not resolve to a PullRequest" in err:
            return None, f"there is no pull request #{number} in this repo"
        return None, err or f"no pull request #{number} in this repo"
    try:
        return json.loads(out), None
    except json.JSONDecodeError as exc:
        return None, f"could not parse `gh pr view` output: {exc}"


def prs_for_branch(branch, owners):
    """(own, foreign, error): PRs whose head is this branch of an accepted
    owner, and same-named heads from other forks, kept apart."""
    for limit in (100, 1000):
        rc, out, err = run(
            [
                "gh", "pr", "list", "--head", branch, "--state", "all",
                "--json", PR_FIELDS, "--limit", str(limit),
            ]
        )
        if rc != 0:
            return [], [], err or f"`gh pr list` failed for branch {branch}"
        try:
            prs = json.loads(out)
        except json.JSONDecodeError as exc:
            return [], [], f"could not parse `gh pr list` output: {exc}"
        prs = [p for p in prs if isinstance(p, dict)] if isinstance(prs, list) else []
        own = [p for p in prs if is_own(p, owners)]
        foreign = [p for p in prs if not is_own(p, owners)]
        if own or len(prs) < limit:
            return own, foreign, None
    return own, foreign, None


def prs_by_search(term):
    rc, out, _ = run(
        [
            "gh", "pr", "list", "--search", term, "--state", "all",
            "--json", PR_FIELDS, "--limit", "20",
        ]
    )
    if rc != 0:
        return []
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return []


def pick_one(prs):
    """Prefer the single OPEN PR; otherwise the highest-numbered one."""
    open_prs = [p for p in prs if p.get("state") == "OPEN"]
    if len(open_prs) == 1:
        return open_prs[0]
    pool = open_prs or prs
    return max(pool, key=lambda p: p.get("number", 0)) if pool else None


def as_candidate(pr):
    return {
        "pr_number": pr.get("number"),
        "url": pr.get("url"),
        "branch": pr.get("headRefName"),
        "base_ref": pr.get("baseRefName"),
        "state": pr.get("state"),
        "title": clean_title(pr.get("title")),
    }


# --- resolution ------------------------------------------------------------


def resolve(identifier, repo):
    """Return (pr_dict, note) or emit an error/ambiguous payload and exit."""
    ident = identifier.strip()

    url_match = PR_URL_RE.fullmatch(ident)
    if url_match:
        owner, name, number = url_match.groups()
        if owner in (".", "..") or name in (".", ".."):
            die(f"invalid repository in PR URL: {owner}/{name}")
        if f"{owner}/{name}".lower() != repo.lower():
            die(
                f"that PR URL belongs to {owner}/{name}, but this directory is {repo}. "
                "cd into the right repo, or pass an identifier from this one."
            )
        pr, err = pr_by_number(number)
        if not pr:
            die(err)
        return pr, f"resolved from PR URL #{number}"

    num_match = PR_NUM_RE.fullmatch(ident)
    if num_match:
        number = num_match.group(1)
        pr, err = pr_by_number(number)
        if not pr:
            die(err)
        return pr, f"resolved from PR number #{number}"

    # A ticket-shaped identifier may also be a literal branch name, as in repos whose
    # branches are bare ticket keys (`ABC-123`) and kebab variants (`abc-123`) both look like ticket ids.
    # An exact branch match is the more specific reading, so it wins; ticket search is the
    # fallback for ids that name no branch directly.
    if TICKET_RE.fullmatch(ident):
        if branch_exists_local(ident) or branch_exists_remote(ident):
            return resolve_branch(ident, repo), f"resolved from branch {ident} (ticket-shaped name)"
        return resolve_ticket(ident, repo), f"resolved from ticket {ident.upper()}"

    return resolve_branch(ident, repo), f"resolved from branch {ident}"


def resolve_branch(branch, repo):
    local = branch_exists_local(branch)
    remote = branch_exists_remote(branch)
    if not local and not remote:
        die(
            f"branch `{branch}` does not exist locally or on origin. "
            "Check the name (`git branch -a`), or pass a PR number or ticket id instead."
        )

    owners = accepted_owners(repo, branch)
    prs, foreign, err = prs_for_branch(branch, owners)
    if err:
        die(err)
    if not prs:
        where = "locally and on origin" if local and remote else ("locally" if local else "on origin")
        if foreign:
            die(
                f"branch `{branch}` exists {where} but has no pull request from "
                f"{', '.join(sorted(owners))}. Same-named branches in other forks have PRs: "
                f"{describe_foreign(foreign)}. Those are not this branch; pass a PR number "
                "to attach to one deliberately."
            )
        die(
            f"branch `{branch}` exists {where} but has no pull request "
            "(any state). Open a PR for it first, since /attach-pr only attaches to an existing PR."
        )
    if len(prs) > 1:
        chosen = pick_one(prs)
        if not (chosen and chosen.get("state") == "OPEN" and
                sum(1 for p in prs if p.get("state") == "OPEN") == 1):
            emit({
                "status": "ambiguous",
                "message": f"branch `{branch}` has {len(prs)} pull requests; ask which one to attach.",
                "candidates": [as_candidate(p) for p in prs],
            })
        return chosen
    return prs[0]


def mentions_ticket(key, text):
    """The key on token boundaries: ABC-12 is in `fix/abc-12-x`, not in `abc-123`."""
    return bool(re.search(r"(?<![A-Z0-9])" + re.escape(key) + r"(?![0-9])", text.upper()))


def resolve_ticket(ticket, repo):
    """Ticket-tracker-agnostic: match the id against branch names and PR text.
    Heads in other owners' forks are set aside, as for a branch name."""
    key = ticket.upper()
    found, foreign, owners = {}, {}, {}

    for branch in all_known_branches():
        if mentions_ticket(key, branch):
            prs, others, _ = prs_for_branch(branch, accepted_owners(repo, branch, owners))
            for pr in prs:
                found[pr["number"]] = pr
            for pr in others:
                foreign.setdefault(pr["number"], pr)

    for pr in prs_by_search(key):
        haystack = f"{pr.get('title', '')} {pr.get('headRefName', '')}"
        if mentions_ticket(key, haystack) and pr["number"] not in found:
            if is_own(pr, accepted_owners(repo, pr.get("headRefName"), owners)):
                found[pr["number"]] = pr
            else:
                foreign.setdefault(pr["number"], pr)

    prs = list(found.values())
    if not prs:
        if foreign:
            die(
                f"`{key}` matches only pull requests from other forks: "
                f"{describe_foreign(list(foreign.values()))}. Pass a PR number to attach to one deliberately."
            )
        die(
            f"found no branch or pull request referencing `{key}` in this repo. "
            "If the ticket exists but no PR does yet, there is nothing to attach; "
            "otherwise pass the branch name or PR number directly."
        )
    if len(prs) > 1:
        open_prs = [p for p in prs if p.get("state") == "OPEN"]
        if len(open_prs) != 1:
            emit({
                "status": "ambiguous",
                "message": f"`{key}` matches {len(prs)} pull requests; ask which one to attach.",
                "candidates": [as_candidate(p) for p in prs],
            })
        return open_prs[0]
    return prs[0]


# --- working directory -----------------------------------------------------


def resolve_workdir(branch, root):
    """Where to attach from: an existing worktree, the base checkout, or nowhere."""
    wts = worktrees()
    if branch in wts:
        path = wts[branch]
        kind = "worktree" if os.path.realpath(path) != os.path.realpath(root) else "checkout"
        return path, kind

    rc, current, _ = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
    if rc == 0 and current == branch:
        return root, "checkout"

    return None, "not_checked_out"


USAGE = "usage: resolve_attach_target.py <pr-number|pr-url|branch|TICKET-123>"


def build_parser():
    # No -h: every argument is an identifier to resolve, as it always was.
    parser = argparse.ArgumentParser(prog="resolve_attach_target.py", add_help=False,
                                     description=__doc__.splitlines()[0])
    parser.add_argument("identifier", help="pr-number, pr-url, branch, or TICKET-123")
    return parser


def main():
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        die(USAGE)
    # `--` keeps an identifier that starts with a dash an identifier.
    identifier = build_parser().parse_args(["--", sys.argv[1]]).identifier

    root = repo_root()
    require_gh()
    repo = name_with_owner()

    pr, note = resolve(identifier, repo)
    branch = pr.get("headRefName")
    base_ref = pr.get("baseRefName") or "main"
    pr_url = pr.get("url")
    if not branch:
        die(f"PR #{pr.get('number')} has no head branch recorded; cannot attach")
    if not is_safe_ref(branch) or not is_safe_ref(base_ref):
        die("PR branch or base ref contains unsupported shell-unsafe characters")
    if not is_safe_pr_url(pr_url):
        die("PR URL is not a canonical https://github.com/<owner>/<repo>/pull/<number> URL")

    workdir, kind = resolve_workdir(branch, root)

    payload = {
        "status": "ok",
        "rtk_bypass": True,
        "note": note,
        "repo": repo,
        "branch": branch,
        "pr_number": pr.get("number"),
        "pr_url": pr_url,
        "base_ref": base_ref,
        "pr_state": pr.get("state"),
        "pr_title": clean_title(pr.get("title")),
        "workdir": workdir,
        "workdir_kind": kind,
        "repo_root": root,
        "suggested_worktree": suggested_worktree(root, branch),
        "head_owner": head_owner(pr),
        "cross_repository": pr.get("isCrossRepository"),
    }
    # Branch and ticket lookups already set foreign heads aside; a PR number
    # or URL is taken as asked, but a same-named local branch is not its head.
    if not is_own(pr, accepted_owners(repo, branch)):
        payload["warning"] = (
            f"PR #{pr.get('number')} comes from {head_owner(pr) or 'an unknown owner'}'s fork, not this "
            f"repo or the branch's push remote; any local `{branch}` here is a different branch."
        )
    if workdir:
        payload["attach_command"] = build_attach_command(workdir, pr_url, base_ref, branch, True)
    emit(payload)


if __name__ == "__main__":
    main()
