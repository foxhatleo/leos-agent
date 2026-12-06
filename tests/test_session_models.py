"""Parent observations are bounded, model-only, and honor native event precedence."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import session_models


class ModelObservations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {"LEOS_AGENT_LOCAL_PATH": str(self.root)})
        env.start(); self.addCleanup(env.stop)

    def transcript(self, model):
        path = self.root / (model + ".jsonl")
        path.write_text(json.dumps({"type": "assistant", "message": {"model": model, "content": "PRIVATE_PROMPT"}}) + "\n")
        return str(path)

    def test_active_codex_event_beats_stale_transcript(self):
        self.assertEqual(session_models.parent_model({"model": "gpt-5.6-luna", "transcript_path": self.transcript("gpt-6-astra")}, "codex"), "gpt-5.6-luna")

    def test_transcript_ignores_fragments_and_synthetic_models(self):
        path = self.root / "child.jsonl"
        path.write_text('x' * (1024 * 1024 + 100) + '\n' + json.dumps({"type": "assistant", "message": {"model": "haiku"}}) + '\n' + json.dumps({"type": "assistant", "message": {"model": "<synthetic>"}}))
        self.assertEqual(session_models.transcript_model(str(path)), "haiku")

    def test_session_observations_expire(self):
        with patch.object(session_models.time, "time", return_value=1):
            session_models.remember({"session_id": "s", "model": "haiku"}, "claude")
        with patch.object(session_models.time, "time", return_value=90000):
            self.assertIsNone(session_models.parent_model({"session_id": "s"}, "claude"))

    def test_remember_keeps_newer_timestamp_when_older_arrives_late(self):
        with patch.object(session_models.time, "time", return_value=200):
            session_models.remember({"session_id": "s", "model": "sonnet"}, "claude")
        with patch.object(session_models.time, "time", return_value=100):
            session_models.remember({"session_id": "s", "model": "opus"}, "claude")
        with patch.object(session_models.time, "time", return_value=250):
            self.assertEqual(session_models.parent_model({"session_id": "s"}, "claude"), "sonnet")

    def test_cli_records_post_model_switch_and_caps_stdin(self):
        event = {"hook_event_name": "PostModelSwitch", "session_id": "sw1", "to_model": "claude-haiku-5-5"}
        raw = json.dumps(event).encode("utf-8")
        stdin = io.TextIOWrapper(io.BytesIO(raw))
        with patch.object(sys, "stdin", stdin), patch.dict(os.environ, {"LEOS_AGENT_HARNESS": "claude"}):
            self.assertEqual(session_models.main([]), 0)
        self.assertEqual(session_models.parent_model({"session_id": "sw1"}, "claude"), "claude-haiku-5-5")

        # Oversized stdin fails open without overwriting.
        oversized = b"x" * (2 * 1024 * 1024 + 10)
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(oversized))):
            self.assertEqual(session_models.main([]), 0)
        self.assertEqual(session_models.parent_model({"session_id": "sw1"}, "claude"), "claude-haiku-5-5")

    def test_session_observations_are_pruned_by_age_and_count(self):
        directory = self.root / "sessions"
        directory.mkdir()
        now = int(session_models.time.time())
        aged = []
        for n in range(session_models.SESSION_MAX_FILES + 40):
            path = directory / ("%064x.json" % n)
            path.write_text("{}")
            stamp = now - (3 * 86400 if n < 10 else n)
            os.utime(path, (stamp, stamp))
            aged.append(path)
        stale_tmp = directory / "tmpabc123.tmp"
        stale_tmp.write_text("{")
        os.utime(stale_tmp, (now - 3 * 86400,) * 2)
        foreign = directory / "notes.txt"
        foreign.write_text("mine")
        os.utime(foreign, (now - 30 * 86400,) * 2)
        session_models.remember({"session_id": "fresh", "model": "haiku"}, "claude")
        self.assertEqual(len(list(directory.glob("*.json"))), session_models.SESSION_MAX_FILES)
        self.assertTrue(session_models._path("claude", "fresh").exists())
        self.assertFalse((directory / ("%064x.json" % (session_models.SESSION_MAX_FILES + 39))).exists())
        self.assertFalse(any(path.exists() for path in aged[:10]))
        self.assertFalse(stale_tmp.exists())
        self.assertTrue(foreign.exists())

    def test_nested_claude_uses_immediate_caller_not_root(self):
        root = self.transcript("opus")
        child = self.root / "opus" / "subagents" / "agent-child.jsonl"
        child.parent.mkdir(parents=True)
        child.write_text(json.dumps({"type": "assistant", "message": {"model": "haiku"}}))
        event = {"agent_id": "child", "transcript_path": root}
        self.assertEqual(session_models.parent_model(event, "claude"), "haiku")
        child.unlink()
        self.assertIsNone(session_models.parent_model(event, "claude"))

    def test_a_workflow_childs_transcript_is_found_under_its_run(self):
        parent = self.root / "wf.jsonl"
        child = self.root / "wf" / "subagents" / "workflows" / "wf_1" / "agent-w1.jsonl"
        child.parent.mkdir(parents=True)
        child.write_text(json.dumps({"type": "assistant", "message": {"model": "haiku"}}))
        event = {"agent_id": "w1", "transcript_path": str(parent)}
        self.assertEqual(session_models.child_transcript(event), str(child))
        self.assertEqual(session_models.transcript_model(session_models.child_transcript(event)), "haiku")
        self.assertEqual(session_models.child_transcript({"agent_id": "w2", "transcript_path": str(parent)}),
                         str(self.root / "wf" / "subagents" / "agent-w2.jsonl"))

    def test_child_transcript_refuses_unsafe_ids(self):
        self.assertIsNone(session_models.child_transcript({"agent_id": "../etc", "transcript_path": "/t.jsonl"}))
        self.assertIsNone(session_models.child_transcript({"agent_id": "ok"}))
        self.assertEqual(session_models.child_transcript({"agentId": "ok", "transcriptPath": "/t.jsonl"}),
                         str(Path("/t") / "subagents" / "agent-ok.jsonl"))
        self.assertEqual(session_models.child_transcript({"agentTranscriptPath": "/c.jsonl", "agent_id": "x"}), "/c.jsonl")
