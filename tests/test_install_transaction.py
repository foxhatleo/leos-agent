import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install_transaction as transaction


class Transactions(unittest.TestCase):
    def test_validation_precedes_all_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = root / "a", root / "b"
            a.write_text("original")
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(a, b"replacement")
            tx.stage(b, b"new")
            a.write_text("concurrent edit")
            with self.assertRaises(OSError):
                tx.commit()
            self.assertFalse(b.exists())
            self.assertEqual(a.read_text(), "concurrent edit")

    def test_a_pending_backup_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pending = transaction.pending_path(root / "backup.json")
            pending.write_text('{"schema": 1, "files": []}\n')
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(root / "a", b"new")
            with self.assertRaises(OSError):
                tx.commit()
            self.assertEqual(pending.read_text(), '{"schema": 1, "files": []}\n')
            self.assertFalse((root / "a").exists())

    def test_failure_rolls_back_prior_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = root / "a", root / "b"
            a.write_text("original")
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(a, b"replacement")
            tx.stage(b, b"new")
            real = transaction.replace
            def fail(path, data, mode=0o600):
                if path == b.resolve():
                    raise OSError("disk failure")
                return real(path, data, mode)
            with patch.object(transaction, "replace", side_effect=fail), self.assertRaises(OSError):
                tx.commit()
            self.assertEqual(a.read_text(), "original")
            self.assertFalse(b.exists())

    def test_rollback_of_a_malformed_backup_entry_is_a_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "a"
            a.write_text("original")
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(a, b"replacement")
            tx.commit()
            good = json.loads((root / "backup.json").read_text())
            for key in ("path", "before", "after_sha256", "mode"):
                with self.subTest(missing=key):
                    broken = json.loads(json.dumps(good))
                    del broken["files"][0][key]
                    (root / "backup.json").write_text(json.dumps(broken))
                    with self.assertRaisesRegex(ValueError, "invalid backup entry"):
                        transaction.rollback(root / "backup.json")
            broken = json.loads(json.dumps(good))
            broken["files"][0]["before"] = "!!not base64!!"
            (root / "backup.json").write_text(json.dumps(broken))
            with self.assertRaisesRegex(ValueError, "invalid backup content"):
                transaction.rollback(root / "backup.json")
            self.assertEqual(a.read_text(), "replacement")

    def test_rollback_preserves_permissions_and_refuses_later_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / "a"
            a.write_text("original")
            a.chmod(0o640)
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(a, b"replacement")
            tx.commit()
            self.assertEqual(a.stat().st_mode & 0o777, 0o640)
            a.write_text("user edited")
            with self.assertRaises(ValueError):
                transaction.rollback(root / "backup.json")
            a.write_text("replacement")
            transaction.rollback(root / "backup.json")
            self.assertEqual(a.read_text(), "original")
            self.assertEqual(a.stat().st_mode & 0o777, 0o640)

    def test_rollback_recovers_a_partially_applied_install(self):
        import base64
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = root / "a", root / "b"
            a.write_bytes(b"new")
            b.write_bytes(b"old")
            backup = root / "backup.json"
            backup.write_text(json.dumps({"schema": 1, "files": [
                {"path": str(path), "before": base64.b64encode(b"old").decode(),
                 "after_sha256": transaction.digest(b"new"), "mode": 0o600} for path in (a, b)]}))
            self.assertEqual(transaction.rollback(backup), 1)
            self.assertEqual(a.read_bytes(), b"old")
            self.assertEqual(b.read_bytes(), b"old")


class FailedCommits(unittest.TestCase):
    def test_a_failed_commit_keeps_the_previous_backup(self):
        """The backup is what --rollback undoes. A commit that fails part-way
        must leave the last completed one in place, not its own."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a, b = root / "a", root / "b"
            backup = root / "backup.json"
            tx = transaction.Transaction(backup)
            tx.stage(a, b"first install")
            tx.commit()
            previous = backup.read_bytes()

            tx = transaction.Transaction(backup)
            tx.stage(a, b"second install")
            tx.stage(b, b"new")
            real = transaction.replace
            def fail(path, data, mode=0o600):
                if path == b:
                    raise OSError(5, "Input/output error")
                return real(path, data, mode)
            with patch.object(transaction, "replace", side_effect=fail), self.assertRaisesRegex(OSError, str(b)):
                tx.commit()
            self.assertEqual(a.read_bytes(), b"first install")
            self.assertEqual(backup.read_bytes(), previous)
            self.assertEqual(transaction.rollback(backup), 1)
            self.assertFalse(a.exists())

    def test_an_interrupted_commit_is_rolled_back_from_its_pending_backup(self):
        import base64
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a = root / "a"
            backup = root / "backup.json"
            tx = transaction.Transaction(backup)
            tx.stage(a, b"first")
            tx.commit()
            previous = backup.read_bytes()
            # A crash after `a` was rewritten, before the pending backup was renamed.
            a.write_bytes(b"second")
            transaction.pending_path(backup).write_text(json.dumps({"schema": 1, "files": [
                {"path": str(a), "before": base64.b64encode(b"first").decode(),
                 "after_sha256": transaction.digest(b"second"), "mode": 0o600}]}))
            self.assertEqual(transaction.rollback(backup), 1)
            self.assertEqual(a.read_bytes(), b"first")
            self.assertFalse(transaction.pending_path(backup).exists())
            self.assertEqual(backup.read_bytes(), previous, "the completed backup must survive")

    def test_missing_parents_are_created_only_inside_a_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            inside, outside = root / "cfg" / "agents" / "x.md", root / "elsewhere" / "deep" / "x.md"
            (root / "cfg").mkdir()
            tx = transaction.Transaction(root / "backup.json", boundaries=(root / "cfg",))
            tx.stage(inside, b"ok")
            tx.commit()
            self.assertTrue(inside.is_file())
            tx = transaction.Transaction(root / "backup.json", boundaries=(root / "cfg",))
            tx.stage(outside, b"no")
            with self.assertRaisesRegex(OSError, "refusing to create"):
                tx.commit()
            self.assertFalse((root / "elsewhere").exists())


class SymlinkAndCleanup(unittest.TestCase):
    def test_a_write_follows_a_symlink_but_a_delete_removes_the_link(self):
        """Resolving is right for a write -- a dotfiles symlink keeps pointing
        at its repo. Resolving a delete would unlink the target and leave the
        link dangling, which is the opposite of what the caller asked for."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "real.md"
            target.write_bytes(b"original\n")
            link = root / "link.md"
            link.symlink_to(target)

            tx = transaction.Transaction(root / "backup.json")
            tx.stage(link, b"written\n")
            tx.commit()
            self.assertTrue(link.is_symlink())
            self.assertEqual(target.read_bytes(), b"written\n")

            tx = transaction.Transaction(root / "backup2.json")
            tx.stage(link, None)
            tx.commit()
            self.assertFalse(link.is_symlink())
            self.assertTrue(target.is_file())

    def test_deleted_links_round_trip_including_dangling_relative_links(self):
        for target_name in ("target", "missing"):
            with self.subTest(target=target_name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "target").write_bytes(b"untouched")
                link = root / "link"
                link.symlink_to(target_name)
                tx = transaction.Transaction(root / "backup.json")
                tx.stage(link, None)
                tx.commit()
                self.assertFalse(link.is_symlink())
                self.assertEqual(transaction.rollback(tx.backup), 1)
                self.assertTrue(link.is_symlink())
                self.assertEqual(transaction.os.readlink(link), target_name)
                self.assertEqual((root / "target").read_bytes(), b"untouched")

    def test_failed_transaction_restores_deleted_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            link, later = root / "link", root / "later"
            link.symlink_to("missing")
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(link, None)
            tx.stage(later, b"new")
            real = transaction.replace
            def fail(path, data, mode=0o600):
                if path == later:
                    raise OSError("disk failure")
                return real(path, data, mode)
            with patch.object(transaction, "replace", side_effect=fail), self.assertRaises(OSError):
                tx.commit()
            self.assertEqual(transaction.os.readlink(link), "missing")
            self.assertFalse(later.exists())
            # Nothing landed, so the failed commit publishes no backup at all.
            self.assertFalse(tx.backup.exists())
            self.assertFalse(transaction.pending_path(tx.backup).exists())

    def test_retargeted_link_is_a_concurrent_edit_even_with_identical_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("a", "b"):
                (root / name).write_bytes(b"same")
            link = root / "link"
            link.symlink_to("a")
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(link, None)
            link.unlink()
            link.symlink_to("b")
            with self.assertRaisesRegex(OSError, "concurrent edit"):
                tx.commit()
            self.assertEqual(transaction.os.readlink(link), "b")

    def test_pruning_resolves_parent_aliases_but_does_not_escape_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            boundary = root / "config"
            (boundary / "deep").mkdir(parents=True)
            alias = root / "alias"
            alias.symlink_to(boundary, target_is_directory=True)
            transaction.prune_empty_dirs({alias / "deep" / "x": (b"x", None, 0o600)}, boundary,
                                         only=[boundary / "deep"])
            self.assertFalse((boundary / "deep").exists())
            outside = root / "outside"
            outside.mkdir()
            (boundary / "external").symlink_to(outside, target_is_directory=True)
            transaction.prune_empty_dirs({boundary / "external" / "x": (b"x", None, 0o600)}, boundary,
                                         only=[boundary / "external", outside])
            self.assertTrue(outside.is_dir())
            self.assertTrue(boundary.is_dir())

    def test_rollback_leaves_neither_receipt_nor_emptied_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "agents" / "a.md"
            backup = root / "backup.json"
            tx = transaction.Transaction(backup)
            tx.stage(nested, b"installed\n")
            tx.commit()
            self.assertTrue(nested.is_file())

            self.assertEqual(transaction.rollback(backup, root), 1)
            self.assertFalse(nested.exists())
            self.assertFalse((root / "agents").exists())
            self.assertFalse(backup.exists())
            self.assertFalse((root / "backup-redo.json").exists())

    def test_pruning_never_climbs_past_its_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boundary = root / "config"
            leaf = boundary / "deep" / "x.md"
            leaf.parent.mkdir(parents=True)
            transaction.prune_empty_dirs({leaf: (b"x", None, 0o600)}, boundary,
                                         only=[boundary / "deep", boundary, root])
            self.assertFalse((boundary / "deep").exists())
            self.assertTrue(boundary.is_dir())
            self.assertTrue(root.is_dir())

    def test_pruning_keeps_an_empty_directory_no_install_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            boundary = Path(tmp).resolve()
            leaf = boundary / "agents" / "deep" / "x.md"
            leaf.parent.mkdir(parents=True)
            gone = {leaf: (b"x", None, 0o600)}
            transaction.prune_empty_dirs(gone, boundary, only=[])
            self.assertTrue(leaf.parent.is_dir(), "not recorded as created")
            # Without any record, a top-level directory such as ~/.codex/agents
            # may have existed first; only what sits below it goes.
            transaction.prune_empty_dirs(gone, boundary)
            self.assertFalse(leaf.parent.exists())
            self.assertTrue((boundary / "agents").is_dir())

    def test_rollback_prunes_only_the_directories_its_install_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "agents").mkdir()
            backup = root / "backups" / "backup.json"
            backup.parent.mkdir()
            tx = transaction.Transaction(backup)
            tx.stage(root / "agents" / "a.md", b"installed\n")
            tx.stage(root / "skills" / "doctor" / "SKILL.md", b"installed\n")
            tx.commit()
            transaction.rollback(backup, root)
            self.assertTrue((root / "agents").is_dir(), "it existed before the install")
            self.assertFalse((root / "skills").exists())

    def test_bytes_to_symlink_rollback_restores_regular_file_without_touching_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            victim = root / "victim.md"
            victim.write_bytes(b"untouched\n")
            target = root / "config.md"
            target.write_bytes(b"original\n")
            target.chmod(0o640)
            backup = root / "backup.json"
            tx = transaction.Transaction(backup)
            tx.stage(target, transaction.Symlink(str(victim)))
            tx.commit()
            self.assertTrue(target.is_symlink())
            self.assertEqual(transaction.rollback(backup), 1)
            self.assertFalse(target.is_symlink())
            self.assertEqual(target.read_bytes(), b"original\n")
            self.assertEqual(target.stat().st_mode & 0o777, 0o640)
            self.assertEqual(victim.read_bytes(), b"untouched\n")

    def test_preexisting_file_mode_is_preserved_when_staging_new_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a, b = root / "a", root / "b"
            a.write_bytes(b"old")
            a.chmod(0o640)
            backup = root / "backup.json"
            tx = transaction.Transaction(backup)
            tx.stage(a, b"new", mode=0o755)
            tx.stage(b, b"new")
            real = transaction.replace
            def fail(path, data, mode=0o600):
                if path == b:
                    raise OSError("boom")
                return real(path, data, mode)
            with patch.object(transaction, "replace", side_effect=fail), self.assertRaises(OSError):
                tx.commit()
            self.assertEqual(a.read_bytes(), b"old")
            self.assertEqual(a.stat().st_mode & 0o777, 0o640)

            tx = transaction.Transaction(backup)
            tx.stage(a, b"new", mode=0o755)
            tx.commit()
            self.assertEqual(a.stat().st_mode & 0o777, 0o755)
            self.assertEqual(transaction.rollback(backup), 1)
            self.assertEqual(a.read_bytes(), b"old")
            self.assertEqual(a.stat().st_mode & 0o777, 0o640)

    def test_restaging_back_to_original_clears_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a = root / "a"
            a.write_bytes(b"original")
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(a, b"changed")
            self.assertEqual(len(tx.changes), 1)
            tx.stage(a, b"original")
            self.assertEqual(tx.changes, {})
            tx.commit()
            self.assertFalse((root / "backup.json").exists())

    def test_failed_commit_prunes_newly_created_empty_parent_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            existing = root / "existing"
            existing.mkdir()
            a = existing / "a.md"
            b = root / "created" / "deep" / "b.md"
            c = root / "fail" / "c.md"
            tx = transaction.Transaction(root / "backup.json")
            tx.stage(a, b"1")
            tx.stage(b, b"2")
            tx.stage(c, b"3")
            real = transaction.replace
            def fail(path, data, mode=0o600):
                if path == c:
                    raise OSError("disk full")
                return real(path, data, mode)
            with patch.object(transaction, "replace", side_effect=fail), self.assertRaises(OSError):
                tx.commit()
            self.assertTrue(existing.is_dir())
            self.assertFalse((root / "created").exists())
            self.assertFalse((root / "fail").exists())

    def test_directory_snapshot_and_malformed_backup_raise_transaction_error(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            d = root / "subdir"
            d.mkdir()
            with self.assertRaises(transaction.TransactionError):
                transaction.snapshot(d)
            bad = root / "bad.json"
            bad.write_text(json.dumps({"schema": 1, "files": [{"path": str(root / "x")}]}))
            with self.assertRaises(transaction.TransactionError):
                transaction.rollback(bad)


if __name__ == "__main__":
    unittest.main()
