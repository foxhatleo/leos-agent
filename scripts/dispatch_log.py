#!/usr/bin/env python3
"""dispatch_log: append-only guard-action audit log (${LEOS_AGENT_LOCAL_PATH:-~/.leos-agent-local}/dispatch.jsonl)."""
import argparse
import collections
import hashlib
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from state import _data_root, _locked  # noqa: E402

LOG_NAME = "dispatch.jsonl"
MAX_BYTES = 1 << 20
RECORD_VERSION = 3
TIER_PREFIX = "leo-"
_LEGACY_DECISIONS = frozenset(("executed", "completed", "linked"))
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_ERROR_TYPE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,63}")
_FREE_TEXT_FIELDS = ("agent", "requested_model", "effective_model")


def is_tier(agent):
    from routing_engine import tier_for
    return tier_for(agent) is not None


def path():
    return os.path.join(_data_root(), LOG_NAME)


def digest(text):
    if not text:
        return None
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def _safe_text(value, limit=128):
    if not isinstance(value, str):
        return None
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", value).strip()
    return cleaned[:limit] if cleaned else None


def _token(value):
    if value is None:
        return "none"
    return value if isinstance(value, str) and _TOKEN_RE.fullmatch(value) else "other"


def record(dispatch, decision, reason, harness, session=None, cwd=None, model=None,
           requested_model=None, effective_model=None, price=None, diagnostic=None,
           error_type=None, proposed_action=None):
    """Build one guard-action audit record. Pure; writes nothing."""
    from routing_engine import run_tier
    entry = {
        "v": RECORD_VERSION,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "harness": _token(harness),
        "session": digest(session),
        "project": digest(cwd),
        "tool": _safe_text(dispatch.tool, 64) if dispatch is not None else None,
        "agent": _safe_text(dispatch.agent, 128) if dispatch is not None else None,
        "tier": run_tier(dispatch.agent, harness, model) if dispatch is not None else None,
        "decision": _token(decision),
        "reason": _token(reason),
        "requested_model": _safe_text(requested_model, 128),
        "effective_model": _safe_text(effective_model, 128),
        "price": price,
    }
    if diagnostic:
        entry["diagnostic"] = _token(diagnostic)
    if error_type is not None:
        entry["error_type"] = error_type if isinstance(error_type, str) and _ERROR_TYPE_RE.fullmatch(error_type) else "other"
    if proposed_action:
        entry["proposed_action"] = _token(proposed_action)
    return entry


def _sanitize_entry(entry):
    if not isinstance(entry, dict):
        return entry
    cleaned = dict(entry)
    for field in _FREE_TEXT_FIELDS:
        if field in cleaned and cleaned[field] is not None:
            cleaned[field] = _safe_text(cleaned[field], 128)
    if "tool" in cleaned and cleaned["tool"] is not None:
        cleaned["tool"] = _safe_text(cleaned["tool"], 64)
    return cleaned


def append(entry):
    """Append one guard audit record, rotating at MAX_BYTES."""
    target = path()
    row = _sanitize_entry(entry)
    with _locked(target):
        try:
            if os.path.getsize(target) > MAX_BYTES:
                os.replace(target, target + ".1")
        except OSError:
            pass
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")


def _lines(candidate):
    try:
        with open(candidate, encoding="utf-8", errors="replace") as fh:
            stat = os.fstat(fh.fileno())
            return fh.read().splitlines(), (stat.st_dev, stat.st_ino)
    except FileNotFoundError:
        return [], None
    except OSError as exc:
        raise OSError("%s: %s" % (candidate, exc.strerror or exc)) from exc


def _identity(candidate):
    try:
        stat = os.stat(candidate)
    except OSError:
        return None
    return stat.st_dev, stat.st_ino


def read(limit=None, target=None):
    """Read audit records oldest-first, retrying if a rotation lands mid-read."""
    if target:
        lines = _lines(target)[0]
    else:
        current = path()
        older, newer = [], []
        for attempt in range(5):
            before = (_identity(current + ".1"), _identity(current))
            older, old_id = _lines(current + ".1")
            newer, new_id = _lines(current)
            after = (_identity(current + ".1"), _identity(current))
            if before == (old_id, new_id) == after:
                break
            if attempt < 4:
                time.sleep(0.001)
        lines = older + newer
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out[-limit:] if limit else out


def summarise(entries):
    """Summarize guard actions, ignoring legacy completion and link rows."""
    rows = [e for e in entries if e.get("decision") not in _LEGACY_DECISIONS]
    ignored = len(entries) - len(rows)
    non_error = [e for e in rows if e.get("decision") != "error"]
    tiers = collections.Counter()
    for entry in [e for e in non_error if e.get("decision") != "block"]:
        agent = _safe_text(entry.get("agent"), 128) or ""
        if is_tier(agent):
            tiers[agent] += 1
        elif entry.get("effective_model") or entry.get("requested_model"):
            tiers["explicit model"] += 1
        else:
            tiers["model unspecified"] += 1
    diagnostics = collections.Counter(
        _token(e["diagnostic"]) for e in rows if isinstance(e.get("diagnostic"), str) and e["diagnostic"]
    )
    reasons = collections.defaultdict(collections.Counter)
    for e in rows:
        reasons[_token(e.get("decision"))][_token(e.get("reason"))] += 1
    error_types = collections.Counter(
        e["error_type"] if isinstance(e.get("error_type"), str) and _ERROR_TYPE_RE.fullmatch(e["error_type"]) else "other"
        for e in rows if e.get("decision") == "error" and e.get("error_type") is not None
    )
    agents = collections.Counter(
        "%s @ %s" % (
            _safe_text(e.get("agent"), 128) or "-",
            _safe_text(e.get("effective_model"), 128) or _safe_text(e.get("requested_model"), 128) or "unknown",
        )
        for e in non_error
    )
    return {
        "records": len(rows),
        "ignored_legacy": ignored,
        "dispatch_attempts": len(non_error),
        "window": [rows[0].get("ts"), rows[-1].get("ts")] if rows else [],
        "harnesses": dict(collections.Counter(_token(e.get("harness")) for e in rows)),
        "decisions": dict(collections.Counter(_token(e.get("decision")) for e in rows)),
        "tiers": dict(tiers),
        "blocked": sum(1 for e in rows if e.get("decision") == "block"),
        "errors": sum(1 for e in rows if e.get("decision") == "error"),
        "diagnostics": dict(sorted(diagnostics.items())),
        "reasons": {decision: dict(sorted(c.items())) for decision, c in sorted(reasons.items())},
        "error_types": dict(sorted(error_types.items())),
        "agents": dict(agents),
    }


def render(summary):
    lines = []
    if summary.get("errors"):
        lines.append("!! %d guard error(s) -- the guard failed open this many times" % summary["errors"])
    if not summary.get("records"):
        lines.append("no dispatches recorded yet (%s)" % path())
        return "\n".join(lines)
    lines.append("%d guard record(s)  %s .. %s" % (summary["records"], summary["window"][0], summary["window"][1]))
    lines.append("  dispatch attempts  %d; blocked %d" % (summary["dispatch_attempts"], summary["blocked"]))
    lines.append("  harnesses   " + ", ".join("%s %d" % kv for kv in sorted(summary["harnesses"].items())))
    lines.append("  tiers       " + ", ".join("%s %d" % kv for kv in sorted(summary["tiers"].items())))
    if summary.get("diagnostics"):
        lines.append("  diagnostics " + ", ".join("%s %d" % kv for kv in summary["diagnostics"].items()))
    first = True
    for decision, counts in (summary.get("reasons") or {}).items():
        body = ", ".join("%s %d" % kv for kv in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append("  %-11s %s: %s" % ("reasons" if first else "", decision, body))
        first = False
    if summary.get("error_types"):
        lines.append("  error types " + ", ".join("%s %d" % kv for kv in summary["error_types"].items()))
    if summary.get("agents"):
        lines.append("  agent @ model:")
        for name, count in sorted(summary["agents"].items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append("    %-44s %d" % (name, count))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dispatch_log.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    report = sub.add_parser("report", help="what the guard has been seeing")
    report.add_argument("--limit", type=int, default=None, help="only the most recent N records")
    report.add_argument("--json", action="store_true", help="machine-readable summary")
    sub.add_parser("path", help="the log file's path")
    args = parser.parse_args(argv)
    if args.command == "path":
        print(path())
        return 0
    try:
        rows = read(limit=args.limit)
    except OSError as exc:
        sys.exit("dispatch_log: %s" % exc)
    summary = summarise(rows)
    print(json.dumps(summary, indent=1, sort_keys=True) if args.json else render(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
