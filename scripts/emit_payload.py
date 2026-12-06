#!/usr/bin/env python3
"""emit_payload: print Leo's operating preferences for a session-start hook.

Determinism is the contract: two runs must produce byte-identical output, or the
prompt prefix stops being cacheable. Fails open and silently on stdout.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dispatch_guard  # noqa: E402
import payload  # noqa: E402
import routing  # noqa: E402
import state  # noqa: E402

LOG_NAME = "emit-payload.log"
LOG_MAX_BYTES = 1 << 20
_MAX_STDIN_BYTES = 2 * 1024 * 1024
_HARNESS_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]{1,32}")


def _sanitize_breadcrumb(reason):
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(reason)).strip()
    return cleaned[:200] or "unknown"


def _breadcrumb(reason):
    """Best-effort note that a session got no payload. Never raises."""
    try:
        root = state._data_root()
        os.makedirs(root, mode=0o700, exist_ok=True)
        target = os.path.join(root, LOG_NAME)
        with state._locked(target):
            try:
                if os.path.getsize(target) > LOG_MAX_BYTES:
                    os.replace(target, target + ".1")
            except OSError:
                pass
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(f"{_sanitize_breadcrumb(reason)}\n")
    except Exception:
        pass


def _event():
    """The hook's JSON event, or {} when there is nothing to read."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        if hasattr(sys.stdin, "buffer"):
            raw = sys.stdin.buffer.read(_MAX_STDIN_BYTES + 1)
        else:
            raw = sys.stdin.read(_MAX_STDIN_BYTES + 1).encode("utf-8", "replace")
        if len(raw) > _MAX_STDIN_BYTES or not raw.strip():
            return {}
    except Exception:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def main(argv=None):
    del argv
    if os.environ.get("LEOS_AGENT_PAYLOAD", "").strip().lower() == "off":
        return 0
    try:
        event = _event()
        harness = dispatch_guard.harness(event)
        if event.get("hook_event_name") == "SessionStart":
            try:
                import session_models
                session_models.remember(event, harness)
                import pricing
                if not pricing.refresh_disabled():
                    pricing.refresh_background()
            except Exception as exc:
                _breadcrumb(f"session metadata unavailable: {type(exc).__name__}")
        if harness not in routing.HARNESSES:
            safe_harness = harness if _HARNESS_TOKEN_RE.fullmatch(harness) else "invalid"
            _breadcrumb(f"unknown harness {safe_harness}; emitted nothing")
            return 0
        root = payload.plugin_root()
        if not (root / "rules" / "preferences.md").is_file():
            _breadcrumb("no payload under plugin root; set LEOS_AGENT_ROOT")
            return 0
        import routing_engine
        config, error = routing_engine.load_config()
        if error is not None:
            _breadcrumb(routing_engine.CONFIG_INVALID)
        body = payload.payload_body(root, harness, config)
    except SystemExit:
        _breadcrumb("render refused: SystemExit")
        return 0
    except Exception as exc:
        _breadcrumb(f"render error: {type(exc).__name__}")
        return 0

    sys.stdout.write(body + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
