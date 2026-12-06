"""accounting: how observed tokens are counted and priced, in one place.

The usage scan (usage_scan.py) and the dispatch report (session_models.py for a
child's usage, dispatch_log.py for its reference cost) read the same Claude and
Codex transcripts and price the same tokens. Both import these rules, so the
two reports cannot disagree about one child.

Import-free on purpose: session_models sits on the dispatch guard's path and
dispatch_log on every hook that writes a row. Only the cost function loads the
price catalog module, and only its callers, which already need it, call it.
"""

TOKEN_KEYS = ("input", "cache_read", "cache_write", "output")
CLAUDE_USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")
CODEX_USAGE_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
# The catalog rate that prices each of TOKEN_KEYS.
RATE_KEYS = ("prompt", "input_cache_read", "input_cache_write", "completion")

# Codex gaps, named as the usage scan reports them.
MISSING_TOTAL = "missing_cumulative_usage"
MISSING_BASELINE = "missing_initial_delta"
RESET = "cumulative_resets"


def count(value):
    """A token count: a non-negative integer, else 0. Booleans are not counts."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def claude_key(record, message, fallback):
    """The model request one Claude assistant record belongs to.

    Claude writes a request as several records, its content blocks and its
    streaming usage snapshots, under one requestId, or one message id when the
    record has none; `fallback` keys a record that has neither.
    """
    return record.get("requestId") or message.get("id") or fallback


def claude_usage(message):
    """A Claude assistant message's usage in TOKEN_KEYS order, or None when it reports none.
    Claude's cache categories are already separate from input."""
    usage = message.get("usage")
    return claude_values(usage) if isinstance(usage, dict) and usage else None


def claude_values(usage):
    return tuple(count(usage.get(key)) for key in CLAUDE_USAGE_KEYS)


def claude_cache_write_1h(usage):
    """1h ephemeral cache-write tokens inside a Claude usage dict, or 0."""
    if not isinstance(usage, dict):
        return 0
    cc = usage.get("cache_creation")
    return count(cc.get("ephemeral_1h_input_tokens")) if isinstance(cc, dict) else 0


def keep_largest(prior, values):
    """Merge one more snapshot of a request: snapshots are cumulative, so each category keeps its largest."""
    return tuple(max(a, b) for a, b in zip(prior, values)) if prior else tuple(values)


class CodexDeltas:
    """Per-request usage from one Codex rollout's token_count events, fed in file order.

    Totals are cumulative, so a request is the change since the previous total,
    and a repeated total is one event written again. A total that falls is a
    reset: the event's last_token_usage stands in for the request. With neither
    a baseline nor a last usage, the request cannot be established. Feed every
    event, inside a time window or not: earlier events establish the baseline.
    """

    def __init__(self):
        self.previous = None

    def step(self, payload):
        """(delta, gap) for one token_count payload.

        delta is the request's raw (input, cached, cache write, output) in
        CODEX_USAGE_KEYS order, or None when the event adds nothing; pass it to
        codex_request. gap is None or one of MISSING_TOTAL, MISSING_BASELINE
        and RESET. An event without usage info carries rate limits only, which
        Codex sends before the first response; nothing is missing there.
        """
        info = payload.get("info")
        if info is None:
            return None, None
        total = info.get("total_token_usage") if isinstance(info, dict) else None
        last = info.get("last_token_usage") if isinstance(info, dict) else None
        if not isinstance(total, dict):
            return None, MISSING_TOTAL  # repeated last-only events cannot be deduplicated safely
        current = tuple(count(total.get(key)) for key in CODEX_USAGE_KEYS)
        previous, self.previous = self.previous, current
        if current == previous:
            return None, None
        if previous is not None and all(a >= b for a, b in zip(current, previous)):
            return tuple(a - b for a, b in zip(current, previous)), None
        if isinstance(last, dict):
            return tuple(count(last.get(key)) for key in CODEX_USAGE_KEYS), RESET if previous is not None else None
        return None, MISSING_BASELINE


def codex_request(delta):
    """A Codex delta in TOKEN_KEYS order. Codex input includes its cached input,
    which is taken out so the categories are disjoint; output already includes
    reasoning."""
    inp, read, write, output = delta
    return max(0, inp - read - write), read, write, output


# A completion event's own usage, in whichever shape its harness reports:
# Claude's message usage, Codex's token counts, OpenAI chat usage, or the
# plain TOKEN_KEYS names an adapter writes. First listed key wins per category.
EVENT_USAGE_KEYS = {
    "input": ("input_tokens", "input", "prompt_tokens", "inputTokens"),
    "cache_read": ("cache_read_input_tokens", "cache_read", "cached_input_tokens", "cacheRead", "cached_tokens"),
    "cache_write": ("cache_creation_input_tokens", "cache_write", "cache_write_input_tokens", "cacheWrite"),
    "output": ("output_tokens", "output", "completion_tokens", "outputTokens"),
}
# Cached-input keys of the shapes whose input count already includes cached
# input (Codex token counts, OpenAI chat usage); the others report it apart.
INCLUSIVE_CACHE_KEYS = ("cached_input_tokens", "cached_tokens")


def event_usage(mapping):
    """{input, cache_read, cache_write, output} from a completion event's usage, or None when nothing numeric.

    Categories come out disjoint, as everywhere else here: an inclusive
    shape's input has its cached input taken out, as codex_request does.
    Unknown keys are ignored; booleans are not counts.
    """
    if not isinstance(mapping, dict):
        return None
    out, source = {}, {}
    for field, keys in EVENT_USAGE_KEYS.items():
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, float) and value.is_integer():
                value = int(value)  # a JSON 12.0; never NaN or infinity
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                out[field], source[field] = value, key
                break
    if "cache_read" not in out:
        for details_key in ("input_tokens_details", "prompt_tokens_details"):
            details = mapping.get(details_key)
            if isinstance(details, dict):
                value = details.get("cached_tokens")
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    out["cache_read"], source["cache_read"] = value, "cached_tokens"
                    break
    if "input" in out:
        read_sub = out.get("cache_read", 0) if source.get("cache_read") in INCLUSIVE_CACHE_KEYS else 0
        write_sub = out.get("cache_write", 0) if (
            source.get("cache_write") == "cache_write_input_tokens"
            or source.get("cache_read") in INCLUSIVE_CACHE_KEYS
        ) else 0
        if read_sub or write_sub:
            out["input"] = codex_request((out["input"], read_sub, write_sub, 0))[0]
    return out or None


def add_usage(total, part):
    """Sum two usage dicts field-wise; None is the identity."""
    if not part:
        return total
    if not total:
        return dict(part)
    for key, value in part.items():
        total[key] = total.get(key, 0) + value
    return total


PRICE_CATEGORIES = (
    ("input", "prompt"),
    ("cache_read", "input_cache_read"),
    ("cache_write", "input_cache_write"),
    ("cache_write_1h", "input_cache_write_1h"),
    ("output", "completion"),
)


def reference_range(match, amounts, prompt_tokens=None):
    """(low, high, unpriced) for token `amounts` keyed by TOKEN_KEYS (plus optional cache_write_1h), at one catalog match.

    Aligned with pricing._rate(): a model that lists no rate for a cache
    category anywhere falls back to its prompt rate (and missing
    input_cache_write_1h falls back to input_cache_write when priced, else
    prompt). When `prompt_tokens` is given and overrides are prompt-size
    thresholds, the matching tier is selected instead of taking the full range.
    low and high are Decimal USD. A reference estimate from public catalog
    prices, never a bill.
    """
    import pricing
    from decimal import Decimal
    base = match.pricing
    overrides = [v for v in (base.get("overrides") or []) if isinstance(v, dict)]
    rows = [base] + overrides
    if prompt_tokens is not None and not isinstance(prompt_tokens, bool) and isinstance(prompt_tokens, int) and prompt_tokens >= 0:
        steps = pricing._steps(match)
        if steps is not None:
            active = base
            for threshold, override in steps:
                if threshold <= prompt_tokens:
                    active = override
            rows = [active]
    cached = pricing._cached(match)
    has_1h = any("input_cache_write_1h" in row for row in [base] + overrides)
    low, high, unpriced = Decimal(0), Decimal(0), 0
    for key, rate_key in PRICE_CATEGORIES:
        amount = count(amounts.get(key))
        if not amount:
            continue
        effective_key = rate_key
        if rate_key == "input_cache_write_1h" and not has_1h:
            effective_key = "input_cache_write" if "input_cache_write" in cached else "prompt"
        rates = [pricing._rate(row, base, effective_key, cached) for row in rows]
        if None in rates:
            unpriced += amount
            continue
        low += amount * min(rates)
        high += amount * max(rates)
    return low, high, unpriced
