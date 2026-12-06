"""Handoff names cannot escape storage; concurrent creation reserves paths."""
import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "handoff.py"


class HandoffSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = dict(os.environ, HOME=str(self.root / "home"), LEOS_AGENT_LOCAL_PATH=str(self.root / "state"))

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True)

    def test_traversal_and_absolute_names_cannot_delete(self):
        victim = self.root / "victim.md"
        victim.write_text("keep")
        for name in ("../../victim", str(victim.with_suffix("")), "", "../"):
            self.assertNotEqual(self.run_cli("rm", name).returncode, 0)
            self.assertEqual(victim.read_text(), "keep")

    def test_symlinks_are_neither_resolved_nor_listed(self):
        self.run_cli("new", "ordinary")
        victim = self.root / "victim.md"
        victim.write_text("private")
        link = self.root / "state/handoffs/linked.md"
        link.symlink_to(victim)
        self.assertNotEqual(self.run_cli("path", "linked").returncode, 0)
        self.assertNotEqual(self.run_cli("rm", "linked").returncode, 0)
        self.assertNotIn("linked", self.run_cli("list", "--all").stdout)
        self.assertEqual(victim.read_text(), "private")

    def test_parallel_creation_reserves_unique_private_files(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.run_cli("new", "same-name"), range(16)))
        self.assertTrue(all(r.returncode == 0 for r in results))
        paths = [Path(r.stdout.splitlines()[1]) for r in results]
        self.assertEqual(len(set(paths)), 16)
        self.assertTrue(all(p.is_file() and p.stat().st_mode & 0o777 == 0o600 for p in paths))

    def test_a_trailing_newline_never_reserves_an_unlistable_file(self):
        """`$` matches before a final newline, so `match` let "abc\\n" through:
        it reserved "abc\\n.md", then "abc\\n-2.md", which list and rm cannot see."""
        for _ in range(2):
            self.assertNotEqual(self.run_cli("new", "abc\n").returncode, 0)
        handoffs = self.root / "state/handoffs"
        self.assertEqual(list(handoffs.iterdir()) if handoffs.exists() else [], [])
        created = self.run_cli("new", "abc")
        self.assertEqual(created.returncode, 0)
        self.assertEqual(created.stdout.splitlines()[0], "abc")
        for name in ("abc\n", "ab\nc"):
            self.assertNotEqual(self.run_cli("rm", name).returncode, 0)
        self.assertIn("abc", self.run_cli("list", "--all").stdout)

    def test_symlink_directory_is_refused(self):
        (self.root / "state").mkdir()
        (self.root / "external").mkdir()
        (self.root / "state/handoffs").symlink_to(self.root / "external", target_is_directory=True)
        self.assertNotEqual(self.run_cli("new", "outside").returncode, 0)
        self.assertEqual(list((self.root / "external").iterdir()), [])

    def test_exact_name_beats_prefix_and_lookup_is_lowercased(self):
        short = Path(self.run_cli("new", "cache").stdout.splitlines()[1])
        longer = Path(self.run_cli("new", "cache-fix").stdout.splitlines()[1])
        self.assertEqual(self.run_cli("path", "cache").stdout.strip(), str(short))
        self.assertEqual(self.run_cli("path", "CACHE-FIX").stdout.strip(), str(longer))

    def test_hyphen_ending_prefix_resolves_when_unique(self):
        created = Path(self.run_cli("new", "cache-fix").stdout.splitlines()[1])
        found = self.run_cli("path", "cache-")
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertEqual(found.stdout.strip(), str(created))
        self.run_cli("new", "cache-other")
        ambiguous = self.run_cli("path", "cache-")
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertNotIn("\u2014", ambiguous.stderr)
        self.assertNotEqual(self.run_cli("path", "../x").returncode, 0)

    def test_rm_deletes_only_an_exactly_named_handoff(self):
        """`path` resolves a unique prefix for reading; `rm f` must not delete
        flaky-auth-retry just because it is the only name starting with f."""
        created = Path(self.run_cli("new", "flaky-auth-retry").stdout.splitlines()[1])
        self.assertEqual(self.run_cli("path", "flaky").stdout.strip(), str(created))
        for prefix in ("f", "flaky", "flaky-auth-retr"):
            self.assertNotEqual(self.run_cli("rm", prefix).returncode, 0)
            self.assertTrue(created.exists())
        removed = self.run_cli("rm", "flaky-auth-retry")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertFalse(created.exists())

    def test_limit_zero_and_non_utf8_and_root_cwd_and_iso_timestamps(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import handoff
        import state
        self.run_cli("new", "alpha")
        self.assertEqual(self.run_cli("list", "--limit", "0").stdout.strip(), "no handoffs")
        self.assertEqual(self.run_cli("list", "--limit", "-2").stdout.strip(), "no handoffs")
        # Non-UTF-8 file must not crash listing.
        bad = self.root / "state" / "handoffs" / "bad-bytes.md"
        bad.write_bytes(b"---\ncreated: 2026-10-01T12:00:00z\n---\n\xff\xfe\n# broken\n")
        listed = self.run_cli("list", "--all")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        # Root cwd "/" matches child cwds.
        root_note = self.root / "state" / "handoffs" / "from-root.md"
        root_note.write_text("---\ncreated: 2026-10-01T12:00:00+0000\ncwd: /\n---\n# Root work\n", encoding="utf-8")
        filtered = self.run_cli("list")
        self.assertIn("from-root", filtered.stdout)
        # Python 3.9 ISO shapes in age_of().
        for stamp in ("2026-10-01T12:00:00z", "2026-10-01T12:00:00+0000", "2026-10-01T12:00:00.123456789Z"):
            self.assertNotEqual(handoff.age_of(stamp), "?", stamp)
        # state.py hardening: expanduser, empty/dot rejection, bare filename atomic_write.
        with unittest.mock.patch.dict(os.environ, {"HOME": str(self.root / "h"), "LEOS_AGENT_LOCAL_PATH": "~/custom"}):
            self.assertEqual(state._data_root(), str(self.root / "h" / "custom"))
        for bad_name in ("", ".", "..", "a/b"):
            with self.assertRaises(SystemExit):
                state.state_file(bad_name)
        bare_dir = self.root / "bare"
        bare_dir.mkdir()
        old_cwd = os.getcwd()
        try:
            os.chdir(str(bare_dir))
            with state._locked("bare.json"):
                state.atomic_write("bare.json", {"ok": True})
            self.assertEqual(state.load("bare.json"), {"ok": True})
        finally:
            os.chdir(old_cwd)
