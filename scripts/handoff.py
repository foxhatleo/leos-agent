#!/usr/bin/env python3
"""handoff: machine-local session handoff documents for leos-agent.

A handoff is a markdown file one session writes and another session, in this
harness or a different one, reads to pick the work back up. This script owns
naming, paths, and listing only. It never composes prose: the model writes the
body, because summarising a session is the one part of this that needs a model.

DATA lives under the same root as state.py, ${LEOS_AGENT_LOCAL_PATH:-
$HOME/.leos-agent-local}, never derived from this file's own location: a
plugin update can wipe or relocate the code, and must never take handoffs with
it. Files land at <root>/handoffs/<name>.md.

  handoff.py new  <slug>              print the de-collided name and its path
  handoff.py path <name>              resolve a name (exact, else unique prefix)
  handoff.py list [--all] [--limit N] recent handoffs, newest first
  handoff.py rm   <name>              delete one (exact name only, never a prefix)

Nothing is ever pruned automatically; `rm` is the only way a handoff goes away.
`list` shows only handoffs written in or under the current directory unless
--all is passed; when that leaves nothing it falls back to showing all of them
rather than sending the caller away to re-run. Exit codes: 0 ok, non-zero on error.
"""
import argparse
import datetime as dt
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from state import _data_root  # noqa: E402  same data root, deliberately shared

SLUG = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
# A lookup may be a prefix that stops at a hyphen ("cache-").
PREFIX = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def handoff_dir():
    # 0700 on creation, matching state.py: handoffs carry project context that
    # is nobody else's business on a shared machine. The root is created first
    # so it gets the mode too: makedirs applies mode to the leaf only.
    root = _data_root()
    os.makedirs(root, mode=0o700, exist_ok=True)
    path = os.path.join(root, "handoffs")
    os.makedirs(path, mode=0o700, exist_ok=True)
    if os.path.islink(path):
        raise ValueError("handoff directory must not be a symlink")
    return path


def file_for(name):
    if not isinstance(name, str) or not SLUG.fullmatch(name):
        raise ValueError("handoff name must contain only lowercase letters, digits and hyphens")
    path = os.path.join(handoff_dir(), f"{name}.md")
    if os.path.islink(path):
        raise ValueError("handoff must not be a symlink")
    return path


def frontmatter(path):
    """Parse the leading --- block. Returns {} for a file without one."""
    data = {}
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.readline().strip() != "---":
                return data
            for line in fh:
                if line.strip() == "---":
                    break
                key, sep, value = line.partition(":")
                if sep:
                    data[key.strip()] = value.strip()
    except (OSError, UnicodeDecodeError):
        return {}
    return data


def title_of(path):
    """The first `# ` heading: after the frontmatter when there is one, from
    the top of the file when there is not."""
    try:
        with open(path, encoding="utf-8") as fh:
            first = fh.readline()
            if first.strip() == "---":
                for line in fh:
                    if line.strip() == "---":
                        break
            elif first.startswith("# "):
                return first[2:].strip()
            for line in fh:
                if line.startswith("# "):
                    return line[2:].strip()
    except (OSError, UnicodeDecodeError):
        pass
    return ""


_STAMP_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}(?::\d{2}(?::\d{2})?)?)(?:[.,](\d+))?(Z|[+-]\d{2}(?::?\d{2})?)?)?",
    re.IGNORECASE | re.ASCII,
)


def _parse_iso(created):
    if not isinstance(created, str):
        return None
    match = _STAMP_RE.fullmatch(created.strip())
    if not match:
        return None
    date, clock, fraction, offset = match.groups()
    if fraction and clock.count(":") != 2:
        return None
    text = date + ("T" + clock if clock else "")
    if fraction:
        text += "." + (fraction + "00000")[:6]
    if offset and offset.upper() == "Z":
        text += "+00:00"
    elif offset:
        digits = offset[1:].replace(":", "")
        text += offset[0] + digits[:2] + ":" + (digits[2:] or "00")
    try:
        stamp = dt.datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp


def age_of(created):
    stamp = _parse_iso(created)
    if stamp is None:
        return "?"
    delta = dt.datetime.now(dt.timezone.utc) - stamp
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 0)}m"
    if minutes < 60 * 48:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


def entries():
    out = []
    with os.scandir(handoff_dir()) as it:
        for entry in it:
            try:
                if entry.is_file(follow_symlinks=False) and entry.name.endswith(".md") and SLUG.fullmatch(entry.name[:-3]):
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                else:
                    continue
            except OSError:
                continue
            name = entry.name[:-3]
            meta = frontmatter(entry.path)
            out.append((name, entry.path, meta, mtime))
    out.sort(key=lambda row: row[3], reverse=True)
    return out


def resolve(name):
    """An exact name wins, then a unique prefix. Input is lowercased."""
    name = name.lower() if isinstance(name, str) else name
    if isinstance(name, str) and SLUG.fullmatch(name):
        exact = file_for(name)
        if os.path.isfile(exact):
            return name, exact
    if not isinstance(name, str) or not PREFIX.fullmatch(name):
        raise ValueError("handoff name must contain only lowercase letters, digits and hyphens")
    matches = [row for row in entries() if row[0].startswith(name)]
    if len(matches) == 1:
        return matches[0][0], matches[0][1]
    if not matches:
        sys.exit(f"handoff: no handoff named {name!r}. `handoff.py list --all` shows what exists.")
    sys.exit("handoff: {!r} is ambiguous: {}".format(name, ", ".join(row[0] for row in matches)))


def cmd_new(argv):
    if len(argv) != 1:
        sys.exit("handoff: usage: handoff.py new <slug>")
    slug = argv[0]
    # fullmatch, never match: `$` also matches before a trailing newline, which
    # would reserve "abc\n.md" -- a file list and rm can never name again.
    if not SLUG.fullmatch(slug) or not 3 <= len(slug) <= 60:
        sys.exit(f"handoff: {slug!r} is not a valid slug (lowercase, digits and hyphens, 3-60 chars)")
    name, suffix = slug, 2
    while True:
        # Reserve atomically: concurrent sessions must never receive the same
        # path. O_EXCL also refuses an existing symlink, including dangling ones.
        path = os.path.join(handoff_dir(), f"{name}.md")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            name = f"{slug}-{suffix}"
            suffix += 1
            continue
        # Write the stamp into the reservation, not just to stdout. An abandoned
        # reservation then reads as a real handoff with a real age rather than
        # "? ?" in the listing, and the timestamp is one less thing a writer can
        # get wrong by composing it.
        created = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("---\ncreated: %s\n---\n" % created)
        break
    print(name)
    print(file_for(name))
    # The `created:` value, ready to copy verbatim; a model asked to invent
    # "now" gets it wrong often enough to matter.
    print(created)


def cmd_path(argv):
    if len(argv) != 1:
        sys.exit("handoff: usage: handoff.py path <name>")
    print(resolve(argv[0])[1])


def cmd_list(argv):
    show_all = "--all" in argv
    limit = 20
    if "--limit" in argv:
        try:
            limit = int(argv[argv.index("--limit") + 1])
        except (IndexError, ValueError):
            sys.exit("handoff: --limit needs a number")
    here = os.path.realpath(os.getcwd())

    def _is_ancestor(parent, child):
        return parent == "/" or child.startswith(parent + os.sep)

    def collect(unfiltered):
        if limit <= 0:
            return []
        rows = []
        for name, path, meta, _ in entries():
            cwd = os.path.realpath(meta.get("cwd", "")) if meta.get("cwd") else ""
            if not unfiltered and cwd:
                related = here == cwd or _is_ancestor(cwd, here) or _is_ancestor(here, cwd)
                if not related:
                    continue
            rows.append((name, age_of(meta.get("created", "")), meta.get("repo", meta.get("cwd", "?")), title_of(path)))
            if len(rows) >= limit:
                break
        return rows

    rows = collect(show_all)
    note = ""
    if not rows and not show_all:
        # Falling back beats printing "try --all": the caller is usually a model
        # one round trip from giving up and searching the filesystem instead.
        rows = collect(True)
        note = "none written in or under this directory; showing all"
    if not rows:
        print("no handoffs")
        return
    if note:
        print(note)
    width = max(len(row[0]) for row in rows)
    for name, age, repo, title in rows:
        print(f"{name.ljust(width)}  {age.rjust(4)}  {repo}  {title}")


def cmd_rm(argv):
    # Exact names only. A prefix is fine for reading (`path`), but a deletion
    # resolved from one -- `rm f` removing flaky-auth-retry because it was the
    # only match -- destroys a handoff nobody named.
    if len(argv) != 1:
        sys.exit("handoff: usage: handoff.py rm <name>")
    path = file_for(argv[0])
    if not os.path.isfile(path):
        sys.exit(f"handoff: no handoff named exactly {argv[0]!r}; `rm` takes the full name. "
                 "`handoff.py list --all` shows what exists.")
    os.unlink(path)
    print(f"removed {argv[0]}")


def build_parser():
    parser = argparse.ArgumentParser(prog="handoff.py", description="machine-local session handoff documents")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("new", help="print the de-collided name and its path").add_argument("slug")
    sub.add_parser("path", help="resolve a name (exact, else unique prefix)").add_argument("name")
    listing = sub.add_parser("list", help="recent handoffs, newest first")
    listing.add_argument("--all", action="store_true")
    listing.add_argument("--limit", type=int)
    sub.add_parser("rm", help="delete one (exact name only)").add_argument("name")
    return parser


def main(argv):
    commands = {"new": cmd_new, "path": cmd_path, "list": cmd_list, "rm": cmd_rm}
    if not argv or argv[0] not in commands:
        sys.exit(__doc__.strip())
    build_parser().parse_args(argv)
    commands[argv[0]](argv[1:])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (ValueError, OSError) as exc:
        sys.exit(f"handoff: {exc}")
