#!/usr/bin/env python3
"""Bounded parent-model observations; stores identifiers, never conversation text."""
import json
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from state import _data_root, _locked, atomic_write  # noqa: E402


def _path(harness, session):
    import hashlib
    key = hashlib.sha256((harness + ":" + session).encode()).hexdigest()
    return Path(_data_root()) / "sessions" / (key + ".json")


# One file per session, read back for a day at most (parent_model's expiry).
# Two days of history and a few hundred files bound the directory forever.
SESSION_MAX_AGE = 2 * 86400
SESSION_MAX_FILES = 256
_SESSION_FILE_RE = re.compile(r"[0-9a-f]{64}\.json")
_STALE_TMP_RE = re.compile(r"tmp\w+\.tmp")
_MAX_STDIN_BYTES = 2 * 1024 * 1024


def prune_sessions(directory, now=None):
    """Delete observations past SESSION_MAX_AGE, then all but the newest SESSION_MAX_FILES."""
    now = time.time() if now is None else now
    observations = []
    stale_locks = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for entry in entries:
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if _SESSION_FILE_RE.fullmatch(entry.name):
            observations.append((mtime, entry.path))
        elif _STALE_TMP_RE.fullmatch(entry.name) and now - mtime > SESSION_MAX_AGE:
            observations.append((mtime, entry.path))  # left by an interrupted write
        elif entry.name.endswith(".json.lock") and _SESSION_FILE_RE.fullmatch(entry.name[:-5]) and now - mtime > SESSION_MAX_AGE:
            stale_locks.append(entry.path)
    observations.sort(reverse=True)
    for index, (mtime, path) in enumerate(observations):
        if index >= SESSION_MAX_FILES or now - mtime > SESSION_MAX_AGE:
            try:
                os.unlink(path)
            except OSError:
                pass
    for path in stale_locks:
        try:
            os.unlink(path)
        except OSError:
            pass


def remember(event, harness):
    if not isinstance(event, dict) or not isinstance(harness, str) or not harness:
        return
    session = event.get("session_id") or event.get("sessionId")
    model = event.get("to_model") or event.get("model")
    if not isinstance(session, str) or not session or not isinstance(model, str) or not model:
        return
    target = _path(harness, session)
    now = time.time()
    with _locked(str(target)):
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("observed_at"), (int, float)):
                if existing["observed_at"] > now:
                    return
        except (OSError, ValueError, TypeError):
            pass
        atomic_write(str(target), {"model": model, "observed_at": now})
    prune_sessions(str(target.parent))


def transcript_model(path):
    """Read at most 1 MiB of the latest records, ignoring malformed fragments."""
    if not isinstance(path, str) or not path:
        return None
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 1024 * 1024))
            lines = handle.read().splitlines()
        for line in reversed(lines):
            try:
                entry = json.loads(line)
                message = entry.get("message") or {}
                if entry.get("type") == "assistant" and isinstance(message, dict):
                    model = message.get("model")
                    if isinstance(model, str) and model and model != "<synthetic>":
                        return model
                if entry.get("type") == "turn_context":
                    model = (entry.get("payload") or {}).get("model")
                    if isinstance(model, str) and model:
                        return model
            except (ValueError, AttributeError, TypeError):
                continue
    except OSError:
        pass
    return None


_AGENT_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def child_transcript(event):
    """The child's own transcript path: named by the event, or derived from agent_id."""
    path = event.get("agent_transcript_path") or event.get("agentTranscriptPath")
    if isinstance(path, str) and path:
        return path
    agent = event.get("agent_id") or event.get("agentId")
    transcript = event.get("transcript_path") or event.get("transcriptPath")
    if not (isinstance(agent, str) and _AGENT_ID_RE.fullmatch(agent) and isinstance(transcript, str) and transcript):
        return None
    filename = (agent if agent.startswith("agent-") else "agent-" + agent) + ".jsonl"
    subagents = Path(transcript).with_suffix("") / "subagents"
    direct = subagents / filename
    if not direct.exists():
        nested = sorted(subagents.glob(os.path.join("workflows", "*", filename)))
        if len(nested) == 1:
            return str(nested[0])
    return str(direct)


def parent_model(event, harness):
    explicit = event.get("parent_model")
    if isinstance(explicit, str) and explicit:
        return explicit
    if harness == "codex" and isinstance(event.get("model"), str) and event["model"]:
        return event["model"]  # documented active-model field, newer than transcript
    if harness == "claude" and (event.get("agent_id") or event.get("agentId")):
        # Nested review dispatches must be capped to their immediate caller,
        # never the more expensive root conversation.
        return transcript_model(child_transcript(event))
    model = transcript_model(event.get("agent_transcript_path") or event.get("transcript_path"))
    if model:
        return model
    session = event.get("session_id") or event.get("sessionId")
    if isinstance(session, str):
        try:
            data = json.loads(_path(harness, session).read_text(encoding="utf-8"))
            if time.time() - data["observed_at"] < 86400:
                return data["model"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return None


def main(argv=None):
    """Record parent model switches from Claude's PostModelSwitch hook. Fails open."""
    del argv
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return 0
        raw = sys.stdin.buffer.read(_MAX_STDIN_BYTES + 1)
        if len(raw) > _MAX_STDIN_BYTES or not raw.strip():
            return 0
        event = json.loads(raw)
        if not isinstance(event, dict) or event.get("hook_event_name") != "PostModelSwitch":
            return 0
        import dispatch_guard
        remember(event, dispatch_guard.harness(event))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
