#!/usr/bin/env python3
"""Count observed local usage without loading transcripts into a model.

Reports disjoint token categories and OpenRouter reference-price ranges, not
bills or proven savings. Unknown schemas, models, timestamps, and cache rates
remain explicit gaps. No prompt text is emitted or executed.
"""
import argparse
import datetime
import hashlib
import collections
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import accounting  # noqa: E402
import settings_probe  # noqa: E402

TOKEN_KEYS = accounting.TOKEN_KEYS
# Rows a harness writes for its own bookkeeping, not a model anyone is billed
# for. Claude Code's "<synthetic>" assistant rows carry no usage; report them
# as internal rather than as an unknown model with an unpriced subtotal.
INTERNAL_MODELS = frozenset(("<synthetic>",))

# Claude Code's dispatch tool is `Agent` in current builds and `Task` in older
# transcripts. Both appear in one history, so both are counted.
DISPATCH_TOOLS = ("Agent", "Task")

def source_paths(env=None, home=None):
    """Where each harness keeps local history, under the installer's config
    directory overrides and defaults (HERMES_HOME, PI_CODING_AGENT_DIR, ...)."""
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")

    def config(harness):
        return settings_probe.config_dir(harness, env, home)

    data = os.path.expanduser(env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"))
    opencode_db = env.get("OPENCODE_DB")
    if opencode_db:
        opencode_db = os.path.expanduser(opencode_db)
    return {
        "claude": os.path.join(config("claude"), "projects"),
        "codex": os.path.join(config("codex"), "sessions"),
        # OpenCode joins a relative OPENCODE_DB under its data directory and
        # uses an absolute one as is; ":memory:" leaves no file to read.
        "opencode": os.path.join(data, "opencode", opencode_db or "opencode.db"),
        "cursor": config("cursor"),
        "hermes": config("hermes"),
        "pi": os.path.join(config("pi"), "sessions"),
    }


_IMPORT_SOURCES = source_paths()
SOURCES = dict(_IMPORT_SOURCES)


def _source(name):
    if SOURCES.get(name) != _IMPORT_SOURCES.get(name):
        return SOURCES[name]
    return source_paths()[name]

DURATION_RE = re.compile(r"^(\d+)([hdw])$")
_SECONDS = {"h": 3600, "d": 86400, "w": 604800}
# Python 3.9's fromisoformat accepts only 3- or 6-digit fractions and a
# colon-separated offset; 3.11+ accepts any precision, `+0000`, and `+00`.
# Normalise to the common subset so a message counts the same on every
# supported interpreter instead of dropping out of the window on 3.9.
_STAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}(?::\d{2}(?::\d{2})?)?)(?:[.,](\d+))?(Z|[+-]\d{2}(?::?\d{2})?)?)?",
                       re.IGNORECASE | re.ASCII)


def parse_since(text):
    match = DURATION_RE.match(text.strip().lower())
    if not match:
        sys.exit("usage_scan: --since wants a duration like 24h, 7d, or 2w (got %r)" % text)
    return time.time() - int(match.group(1)) * _SECONDS[match.group(2)]


def _iso_epoch(text):
    if not isinstance(text, str):
        return None
    # Rebuild every stamp in the one shape all supported versions parse alike;
    # a shape outside the pattern is unknown, not left to the interpreter.
    match = _STAMP_RE.fullmatch(text.strip())
    if not match:
        return None
    date, clock, fraction, offset = match.groups()
    if fraction and clock.count(":") != 2:
        return None  # a fraction belongs to seconds
    text = date + ("T" + clock if clock else "")
    if fraction:
        # Truncate, as 3.11+ does for digits past microseconds.
        text += "." + (fraction + "00000")[:6]
    if offset and offset.upper() == "Z":
        text += "+00:00"
    elif offset:
        digits = offset[1:].replace(":", "")
        text += offset[0] + digits[:2] + ":" + (digits[2:] or "00")
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return None
    # Every harness here writes UTC. Reading a naive stamp as UTC restores the
    # old rule -- a record is counted, never dropped -- because returning None
    # excludes it from the window entirely, and a harness that stopped writing
    # the offset would report zero usage rather than a diagnostic.
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.timezone.utc)
    return stamp.timestamp()


count = accounting.count


class Totals:
    def __init__(self):
        self.input = self.cache_read = self.cache_write = self.output = self.requests = 0

    def add(self, inp=0, cache_read=0, cache_write=0, output=0):
        for key, value in zip(TOKEN_KEYS, (inp, cache_read, cache_write, output)):
            setattr(self, key, getattr(self, key) + count(value))
        self.requests += 1

    def raw(self):
        return sum(getattr(self, key) for key in TOKEN_KEYS)

    def as_dict(self):
        return {**{key: getattr(self, key) for key in TOKEN_KEYS}, "requests": self.requests, "total": self.raw()}


def _blank():
    return {"main": Totals(), "subagent": Totals()}


def new_scan():
    return {"buckets": _blank(), "models": collections.Counter(), "model_usage": {},
            "sessions": set(), "diagnostics": collections.Counter(),
            "_requests": collections.defaultdict(list)}


def add_usage(out, bucket, model, values, session, write_1h=0, per_request=True):
    model = model if isinstance(model, str) and model else "unknown"
    inp, read, write, output = (count(v) for v in values)
    out["buckets"][bucket].add(inp, read, write, output)
    out["model_usage"].setdefault(model, _blank())[bucket].add(inp, read, write, output)
    out["models"][model] += 1
    out["sessions"].add(session)
    if "_requests" in out and per_request:
        w1h = min(write, count(write_1h)) if write else 0
        out["_requests"][model].append((inp, read, write - w1h, w1h, output))


def finish(out):
    out["sessions"] = len(out["sessions"])
    out["models"] = dict(out["models"])
    out["diagnostics"] = dict(out["diagnostics"])
    out["model_usage"] = {model: {role: total.as_dict() for role, total in buckets.items()}
                          for model, buckets in out["model_usage"].items()}
    if "_requests" in out:
        out["_requests"] = dict(out["_requests"])
    return out


def records(path, out, include=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                if include is not None and not any(token in line for token in include):
                    continue
                try:
                    rec = json.loads(line)
                    if isinstance(rec, dict):
                        yield rec
                    else:
                        out["diagnostics"]["invalid_records"] += 1
                except ValueError:
                    out["diagnostics"]["invalid_records"] += 1
    except OSError:
        out["diagnostics"]["unreadable_files"] += 1


def in_window(rec, since, out):
    stamp = _iso_epoch(rec.get("timestamp"))
    if stamp is None:
        out["diagnostics"]["unknown_timestamp_records"] += 1
        return False
    return stamp >= since


def scan_claude(since, root=None):
    """~/.claude/projects/<slug>/*.jsonl plus <session>/subagents/**/agent-*.jsonl."""
    root = root or _source("claude")
    out = new_scan()
    out.update({"dispatches": [], "agent_types": collections.Counter(),
                "compactions": 0, "precompact_tokens": 0})
    if not os.path.isdir(root):
        return None

    seen, seen_1h, dispatch_seen, advisor_calls = {}, {}, set(), {}
    for project in sorted(os.listdir(root)):
        base = os.path.join(root, project)
        if not os.path.isdir(base):
            continue
        files = [(p, "main") for p in glob.glob(os.path.join(base, "*.jsonl"))]
        # A workflow's children sit one level deeper, in subagents/workflows/<run>/.
        files += [(p, "subagent") for p in glob.glob(os.path.join(base, "*", "subagents", "**", "agent-*.jsonl"),
                                                     recursive=True)]
        for path, bucket in files:
            try:
                # Cheap skip: a file untouched since the window opened cannot
                # hold a record inside it.
                if os.path.getmtime(path) < since:
                    continue
            except OSError:
                continue
            before = len(seen)
            _scan_claude_file(path, bucket, since, out, seen, seen_1h, dispatch_seen, advisor_calls)
            if bucket == "subagent" and len(seen) > before:
                out["agent_types"][_agent_type(path)] += 1
    for key, (bucket, model, values, session) in seen.items():
        add_usage(out, bucket, model, values, session, write_1h=seen_1h.get(key, 0))
    out["agent_types"] = dict(out["agent_types"])
    if advisor_calls:
        out["advisor_calls"] = sum(advisor_calls.values())
    return finish(out)


def _scan_claude_file(path, bucket, since, out, seen, seen_1h, dispatch_seen, advisor_calls):
    for index, rec in enumerate(records(path, out, include=("assistant", "compact_boundary"))):
        if rec.get("type") != "assistant" and rec.get("subtype") != "compact_boundary":
            continue
        if not in_window(rec, since, out):
            continue
        if rec.get("subtype") == "compact_boundary":
            out["compactions"] += 1
            out["precompact_tokens"] += count((rec.get("compactMetadata") or {}).get("preTokens"))
            continue
        message = rec.get("message")
        if not isinstance(message, dict):
            continue
        key = accounting.claude_key(rec, message, (path, index))
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") not in DISPATCH_TOOLS:
                continue
            args = block.get("input")
            if not isinstance(args, dict):
                continue
            block_id = block.get("id") or hashlib.sha256(json.dumps(block, sort_keys=True).encode()).hexdigest()
            dispatch_key = (str(key), block_id)
            if dispatch_key in dispatch_seen:
                continue
            dispatch_seen.add(dispatch_key)
            prompt = args.get("prompt")
            out["dispatches"].append({"agent": args.get("subagent_type") or "-", "model": args.get("model"),
                                      "prompt_bytes": len(prompt.encode("utf-8", "replace")) if isinstance(prompt, str) else 0})
        values = accounting.claude_usage(message)
        if values is None:
            continue
        session = rec.get("sessionId") or path
        _merge(seen, key, bucket, message.get("model"), values, session)
        w1h = accounting.claude_cache_write_1h(message.get("usage"))
        if w1h:
            seen_1h[key] = max(seen_1h.get(key, 0), w1h)
        # Advisor sub-inferences are billed at the advisor's rates and are not
        # in the top-level counters; usage.iterations carries them per model.
        advisors, advisors_1h, calls = collections.defaultdict(lambda: (0, 0, 0, 0)), collections.defaultdict(int), 0
        iterations = message["usage"].get("iterations")
        for item in iterations if isinstance(iterations, list) else []:
            if isinstance(item, dict) and item.get("type") == "advisor_message":
                model = item.get("model") if isinstance(item.get("model"), str) and item.get("model") else "unknown"
                advisors[model] = tuple(a + b for a, b in zip(advisors[model], accounting.claude_values(item)))
                advisors_1h[model] += accounting.claude_cache_write_1h(item)
                calls += 1
        for model, values in advisors.items():
            akey = (key, "advisor", model)
            _merge(seen, akey, bucket, model, values, session)
            if advisors_1h[model]:
                seen_1h[akey] = max(seen_1h.get(akey, 0), advisors_1h[model])
        if calls:
            advisor_calls[key] = max(advisor_calls.get(key, 0), calls)


def _merge(seen, key, bucket, model, values, session):
    if key in seen:
        old_bucket, old_model, previous, old_session = seen[key]
        if old_model in (None, "", "<synthetic>") and model not in (None, "", "<synthetic>"):
            chosen_model = model
        else:
            chosen_model = old_model
        seen[key] = old_bucket, chosen_model, accounting.keep_largest(previous, values), old_session or session
    else:
        seen[key] = bucket, model, values, session


def _agent_type(path):
    """agentType from the sidecar. 31 of 1231 transcripts have none, so the
    absence is normal and must never raise."""
    try:
        with open(path[: -len(".jsonl")] + ".meta.json", encoding="utf-8") as fh:
            return (json.load(fh) or {}).get("agentType") or "unknown"
    except (OSError, ValueError):
        return "unknown"


def scan_codex(since, root=None):
    root = root or _source("codex")
    roots = [root]
    if os.path.basename(os.path.normpath(root)) == "sessions":
        roots.append(os.path.join(os.path.dirname(os.path.normpath(root)), "archived_sessions"))
    if not any(os.path.isdir(directory) for directory in roots):
        return None
    out = new_scan()
    out["subagent_events"] = 0
    paths = {path for directory in roots for path in glob.glob(os.path.join(directory, "**", "rollout-*.jsonl"), recursive=True)}
    out["coverage"] = "Local rollout JSONL files in sessions and archived_sessions; other history formats are not measured."
    for path in sorted(paths):
        try:
            if os.path.getmtime(path) < since:
                continue
        except OSError:
            continue
        deltas, model, bucket = accounting.CodexDeltas(), None, "main"
        for rec in records(path, out):
            payload = rec.get("payload")
            if not isinstance(payload, dict):
                continue
            if rec.get("type") == "session_meta":
                source = payload.get("source")
                if isinstance(source, dict) and "subagent" in source:
                    bucket = "subagent"
                continue
            if rec.get("type") == "turn_context":
                model = payload.get("model") or model
                continue
            if payload.get("type") == "sub_agent_activity":
                if in_window(rec, since, out):
                    out["subagent_events"] += 1
                continue
            if payload.get("type") != "token_count":
                continue
            # Every event steps the baseline, pre-window ones included.
            delta, gap = deltas.step(payload)
            has_usage = delta is not None and any(delta)
            if not gap and not has_usage:
                continue
            if not in_window(rec, since, out):
                continue
            if gap:
                out["diagnostics"][gap] += 1
            if not has_usage:
                continue
            inp, read, write, _output = delta
            if read + write > inp:
                out["diagnostics"]["cache_exceeds_input"] += 1
            add_usage(out, bucket, model, accounting.codex_request(delta), path)
    return finish(out)


def _numeric_fields(mapping, keys):
    """Whether every present value under `keys` is a number (None counts as absent)."""
    return all(mapping.get(k) is None or (isinstance(mapping[k], (int, float)) and not isinstance(mapping[k], bool))
               for k in keys)


def scan_opencode(since, db=None):
    """Use message-time usage, never whole-session totals filtered by last update."""
    db = db or _source("opencode")
    if not os.path.isfile(db):
        return None
    import sqlite3
    from urllib.parse import quote
    out = new_scan()
    out.update({"reported_cost_usd": 0.0, "reported_cost_records": 0})
    try:
        conn = sqlite3.connect("file:" + quote(os.path.abspath(db)) + "?mode=ro", uri=True, timeout=2)
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            supported = [table for table in ("session_message", "message") if table in tables]
            if not supported:
                raise sqlite3.OperationalError("no supported message usage table")
            seen = set()
            for table in supported:
                # New store first, then v1 mirrors with the same message IDs.
                type_column = "m.type" if table == "session_message" else "NULL"
                rows = conn.execute("SELECT m.id, m.session_id, m.data, s.parent_id, " + type_column + " FROM " + table + " m "
                                    "JOIN session s ON m.session_id=s.id WHERE m.time_created >= ?",
                                    (int(since * 1000),))
                for message_id, session, raw, parent, stored_type in rows:
                    if message_id in seen:
                        continue
                    seen.add(message_id)
                    try:
                        message = json.loads(raw)
                    except (ValueError, TypeError):
                        out["diagnostics"]["invalid_records"] += 1
                        continue
                    if not isinstance(message, dict):
                        continue
                    role = (stored_type or message.get("type")) if table == "session_message" else message.get("role")
                    if role != "assistant":
                        continue
                    tokens = message.get("tokens")
                    if tokens is None:
                        out["diagnostics"]["missing_usage"] += 1
                        continue
                    cache = tokens.get("cache") if isinstance(tokens, dict) else None
                    model_ref = message.get("model")
                    if (not isinstance(tokens, dict) or (cache is not None and not isinstance(cache, dict))
                            or (model_ref is not None and not isinstance(model_ref, dict)
                                and not message.get("modelID"))
                            or not _numeric_fields(tokens, ("input", "output", "reasoning"))
                            or not _numeric_fields(cache or {}, ("read", "write"))):
                        out["diagnostics"]["invalid_records"] += 1
                        continue
                    cache = cache or {}
                    model_id = message.get("modelID")
                    ref_dict = model_ref if isinstance(model_ref, dict) else {}
                    ref_id = ref_dict.get("id")
                    model = (model_id if isinstance(model_id, str) and model_id else
                             ref_id if isinstance(ref_id, str) and ref_id else
                             model_ref if isinstance(model_ref, str) and model_ref else None)
                    provider_id = message.get("providerID")
                    ref_provider = ref_dict.get("providerID")
                    provider = (provider_id if isinstance(provider_id, str) and provider_id else
                                ref_provider if isinstance(ref_provider, str) and ref_provider else None)
                    if model and provider and "/" not in model:
                        model = provider + "/" + model
                    # OpenCode stores output excluding reasoning; sum them once.
                    output = count(tokens.get("output")) + count(tokens.get("reasoning"))
                    add_usage(out, "subagent" if parent else "main", model,
                              (tokens.get("input"), cache.get("read"), cache.get("write"), output), session)
                    cost = message.get("cost")
                    if isinstance(cost, (float, int)) and not isinstance(cost, bool) and 0 <= cost < float("inf"):
                        out["reported_cost_usd"] += cost
                        out["reported_cost_records"] += 1
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        return {"error": str(exc), "status": "schema-unavailable"}
    return finish(out)


# Harnesses whose local schema this scan does not parse but ccusage does, when
# it is on PATH: ccusage's focused report for each, with its data location
# pointed at the one this scan would read. Cursor has no ccusage source.
CCUSAGE_AGENTS = ("hermes", "pi")
CCUSAGE_TIMEOUT = 60
CCUSAGE_MAX_BYTES = 8 * 1024 * 1024


def scan_ccusage(agent, since, which=None, run=None):
    """`ccusage <agent> daily --json` as a fallback source, or None when ccusage is absent.

    Never required, and never a network call: --offline and --no-cost keep
    ccusage off its price feed, and pricing stays this scan's own. The
    report's own JSON (rows under "daily", each with "modelBreakdowns" of
    modelName/inputTokens/cacheReadTokens/cacheCreationTokens/outputTokens)
    is read as data; anything else is an error, not zero usage. Its days are
    UTC whole days, and it does not split main from subagent work.
    """
    import shutil
    import subprocess
    exe = (which or shutil.which)("ccusage")
    if not exe:
        return None
    argv = [exe, agent, "daily", "--json", "--offline", "--no-cost", "--timezone", "UTC",
            "--since", time.strftime("%Y%m%d", time.gmtime(since))]
    env = dict(os.environ)
    if agent == "pi":
        argv += ["--pi-path", _source("pi")]
    elif agent == "hermes":
        env["HERMES_HOME"] = _source("hermes")
    try:
        done = (run or subprocess.run)(argv, stdin=subprocess.DEVNULL, capture_output=True, env=env,
                                       timeout=CCUSAGE_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": "ccusage did not complete (%s)" % type(exc).__name__}
    if done.returncode != 0:
        return {"error": "ccusage exited %d" % done.returncode}
    try:
        if len(done.stdout) > CCUSAGE_MAX_BYTES:
            raise ValueError("too large")
        data = json.loads(done.stdout)
        rows = data["daily"]
        if not isinstance(rows, list):
            raise TypeError("daily is not a list")
    except (ValueError, TypeError, KeyError):
        return {"error": "ccusage output not recognised"}
    out = new_scan()
    for row in rows:
        if not isinstance(row, dict):
            out["diagnostics"]["invalid_records"] += 1
            continue
        breakdowns = row.get("modelBreakdowns")
        if not isinstance(breakdowns, list) or not breakdowns:
            # A day with tokens but no per-model rows is counted under its one
            # model when it names exactly one, else as unknown.
            used = row.get("modelsUsed")
            breakdowns = [dict(row, modelName=used[0] if isinstance(used, list) and len(used) == 1 else None)]
        for part in breakdowns:
            if not isinstance(part, dict):
                out["diagnostics"]["invalid_records"] += 1
                continue
            values = tuple(count(part.get(key)) for key in
                           ("inputTokens", "cacheReadTokens", "cacheCreationTokens", "outputTokens"))
            if any(values):
                add_usage(out, "main", part.get("modelName"), values, row.get("date"), per_request=False)
    out = finish(out)
    out.update(source="ccusage", sessions=None,
               coverage="ccusage daily totals from %s UTC: whole days, so the first may start before the window; "
                        "no main/subagent split, and its rows are days, not requests" % time.strftime("%Y-%m-%d", time.gmtime(since)))
    return out


def scan_guard(since=0, only=None):
    """The guard's own record, and whether its blocks changed anything."""
    try:
        import dispatch_log
        return dispatch_log.summarise([row for row in dispatch_log.read()
                                       if (_iso_epoch(row.get("ts")) or 0) >= since
                                       and (not only or row.get("harness") == only)])
    except Exception as exc:
        return {"error": "%s: %s" % (type(exc).__name__, exc)}


def _is_tier(agent):
    """Shared with the guard, so the report cannot disagree with enforcement
    about what counts as a tier -- namespaced plugin types included."""
    try:
        import dispatch_log
        return dispatch_log.is_tier(agent)
    except Exception:
        return False


def routing_compliance(dispatches):
    """Problem (c), quantified: how many dispatches named a tier, and how many
    let the parent's model ride along."""
    tiers = collections.Counter()
    inherited_bytes = 0
    for d in dispatches:
        agent = d.get("agent") or "-"
        if _is_tier(agent):
            tiers[agent] += 1
        elif d.get("model"):
            tiers["explicit model"] += 1
        else:
            tiers["model unspecified"] += 1
            inherited_bytes += d.get("prompt_bytes") or 0
    total = sum(tiers.values())
    return {
        "dispatches": total,
        "tiers": dict(tiers),
        "unspecified_share": round(tiers["model unspecified"] / total, 3) if total else 0.0,
        "unspecified_brief_bytes": inherited_bytes,
    }


def reference_cost(model, buckets, catalog, requests=None):
    import pricing
    from decimal import Decimal
    amounts = {key: sum(role[key] for role in buckets.values()) for key in TOKEN_KEYS}
    if model in INTERNAL_MODELS:
        return {"requested": model, "status": "internal", "reference_model": None,
                "minimum_usd": 0.0, "maximum_usd": 0.0, "unpriced_tokens": sum(amounts.values())}
    match = pricing.resolve(model, catalog)
    if requests:
        steps = pricing._steps(match) if match.model is not None else None
        if steps is not None:
            grouped = collections.defaultdict(lambda: [0, 0, 0, 0, 0])
            for inp, read, write_5m, write_1h, output in requests:
                prompt_tokens = inp + read + write_5m + write_1h
                tier_key = 0
                for threshold, _ in steps:
                    if threshold <= prompt_tokens:
                        tier_key = threshold
                slot = grouped[tier_key]
                slot[0] += inp
                slot[1] += read
                slot[2] += write_5m
                slot[3] += write_1h
                slot[4] += output
            low, high, unpriced = Decimal(0), Decimal(0), 0
            for tier_key, (inp, read, write_5m, write_1h, output) in grouped.items():
                tier_amounts = {"input": inp, "cache_read": read, "cache_write": write_5m,
                                "cache_write_1h": write_1h, "output": output}
                part_low, part_high, part_unpriced = accounting.reference_range(
                    match, tier_amounts, prompt_tokens=tier_key)
                low += part_low
                high += part_high
                unpriced += part_unpriced
        else:
            req_amounts = {"input": sum(r[0] for r in requests),
                           "cache_read": sum(r[1] for r in requests),
                           "cache_write": sum(r[2] for r in requests),
                           "cache_write_1h": sum(r[3] for r in requests),
                           "output": sum(r[4] for r in requests)}
            low, high, unpriced = accounting.reference_range(match, req_amounts)
    else:
        low, high, unpriced = accounting.reference_range(match, amounts)
    return {**match.report(), "minimum_usd": float(low), "maximum_usd": float(high), "unpriced_tokens": unpriced}


def _utc(stamp):
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))
    except (OverflowError, OSError, ValueError):
        return None


def output_compression(harness):
    """A Bash-output compressor such as rtk shrinks tool output before the
    model reads it, so these counts are post-compression. Present config does
    not show it was active for the whole window. Never fatal to the scan."""
    try:
        probe = settings_probe.output_compressors(harness)
    except Exception:
        return None
    if not probe.get("configured"):
        return None
    tools = sorted({row["tool"] for row in probe["found"] if row.get("enabled") is not False})
    if not tools:
        return None
    return {"tools": tools,
            "note": "Shell tool output is counted after compression; compare costs only with sessions under the same setup."}


def collect(since, only=None, catalog=None):
    import pricing
    # A caller that archives the catalog passes the one it loaded, so the
    # archive holds the exact rates that priced this report.
    catalog = pricing.load() if catalog is None else catalog
    report = {"since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since)), "harnesses": {},
              "pricing": {"source": catalog.get("source"), "fetched_at": catalog.get("fetched_at"),
                          "fetched_at_utc": _utc(catalog.get("fetched_at")),
                          "basis": "Current reference text-token rates; conditional rates shown as ranges. Not historical bills. Excludes non-token fees and negotiated/subscription pricing."},
              "savings": {"status": "not measured", "reason": "No comparable task baseline; delegation share is not savings."}}
    scanners = {"claude": scan_claude, "codex": scan_codex, "opencode": scan_opencode}
    for name in SOURCES:
        if only and name != only:
            continue
        scanner = scanners.get(name)
        if scanner is None and name in CCUSAGE_AGENTS:
            data = scan_ccusage(name, since)
        elif scanner is None:
            data = None
        else:
            data = scanner(since)
        if scanner is None and data is None:
            reason = "Local usage schema not supported; installation status unknown."
            if name in CCUSAGE_AGENTS:
                reason += " ccusage, when on PATH, is read for it."
            report["harnesses"][name] = {"status": "unsupported", "reason": reason}
            continue
        if data is None:
            report["harnesses"][name] = {"status": "no data", "looked_in": _source(name)}
            continue
        if data.get("error"):
            data["status"] = "error"
        else:
            requests_by_model = data.pop("_requests", {})
            buckets = data.pop("buckets")
            data.update({role: total.as_dict() for role, total in buckets.items()})
            main, sub = buckets["main"].raw(), buckets["subagent"].raw()
            if data.get("source") == "ccusage":
                data["subagent_token_share"] = None  # ccusage does not split them
            else:
                data["subagent_token_share"] = round(sub / (main + sub), 3) if main + sub else 0
            data["reference_cost"] = {
                model: reference_cost(model, usage, catalog, requests=requests_by_model.get(model))
                for model, usage in data["model_usage"].items()
            }
            data["status"] = "partial" if data.get("diagnostics") else "ok"
            compression = output_compression(name)
            if compression:
                data["output_compression"] = compression
        report["harnesses"][name] = data
    claude = report["harnesses"].get("claude") or {}
    report["routing"] = routing_compliance(claude.pop("dispatches", []))
    report["guard"] = scan_guard(since, only)
    return report


def render(report):
    lines = ["leos-agent observed usage since " + report["since"],
             "Reference costs are not bills. Savings require a comparable task baseline.", ""]
    # Sorted, so the text is the same whether rendered from the live report or
    # from its sort_keys JSON; a bundle's .txt and .json must agree to the byte.
    for name, data in sorted(report["harnesses"].items()):
        if data.get("status") not in ("ok", "partial"):
            lines.append(name + ": " + data["status"] + ": " + str(data.get("error") or data.get("reason") or data.get("looked_in", "")))
            continue
        if data.get("source") == "ccusage":
            lines.append("%s: %s tokens, read from ccusage" % (name, data["main"]["total"]))
        else:
            lines.append("%s: %s session(s); main %s tokens, subagents %s tokens" %
                         (name, data["sessions"], data["main"]["total"], data["subagent"]["total"]))
        for model, cost in sorted(data["reference_cost"].items()):
            lines.append("  %s: reference $%.4f–$%.4f (%s); %d unpriced tokens" %
                         (model, cost["minimum_usd"], cost["maximum_usd"], cost["status"], cost["unpriced_tokens"]))
        if data.get("reported_cost_records"):
            lines.append("  harness-reported cost $%.4f; may reflect reference prices rather than billing" % data["reported_cost_usd"])
        if data.get("advisor_calls"):
            lines.append("  %d advisor consultation(s), counted under the advisor's model at its rates" % data["advisor_calls"])
        if data.get("output_compression"):
            lines.append("  output compression configured (%s): %s" % (", ".join(data["output_compression"]["tools"]),
                                                                       data["output_compression"]["note"]))
        if data.get("compactions"):
            lines.append("  %d compactions; %d pre-compaction context tokens (not tokens discarded)" % (data["compactions"], data["precompact_tokens"]))
        if data.get("diagnostics"):
            lines.append("  gaps: " + json.dumps(data["diagnostics"], sort_keys=True))
        if data.get("coverage"):
            lines.append("  coverage: " + data["coverage"])
    routing = report["routing"]
    lines += ["", "Claude dispatch requests: " + json.dumps(routing["tiers"], sort_keys=True),
              "Unspecified model does not prove inheritance; native profiles and overrides may choose it."]
    guard = report["guard"]
    if guard.get("error"):
        lines.append("Guard log unreadable: " + guard["error"])
    else:
        lines.append("Guard: %d retained records, %d blocked, %d confirmed executions in this window." %
                     (guard.get("records", 0), guard.get("blocked", 0), guard.get("confirmed_executions", 0)))
        lines.append("Rotated logs can omit older events; no records does not establish installation or hook failure.")
        if guard.get("errors"):
            lines.append("Guard errors: %d" % guard["errors"])
    return "\n".join(lines)


def build_parser():
    parser = argparse.ArgumentParser(prog="usage_scan.py", description=__doc__.splitlines()[0])
    parser.add_argument("--since", default="7d", help="window, e.g. 24h, 7d, 2w (default 7d)")
    parser.add_argument("--harness", choices=sorted(SOURCES), help="only this harness")
    parser.add_argument("--json", action="store_true", help="machine-readable")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    report = collect(parse_since(args.since), args.harness)
    print(json.dumps(report, indent=1, sort_keys=True) if args.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
