"""Stage file changes, validate conflicts first, retain a reversible backup."""
import base64
import contextlib
import contextvars
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile

ACTIVE = contextvars.ContextVar("leo_install_transaction", default=None)


class TransactionError(ValueError):
    pass


Refused = TransactionError


@dataclass(frozen=True)
class Symlink:
    target: str


def snapshot(path):
    """Capture a directory entry without following its final symlink."""
    if path.is_symlink():
        return Symlink(os.readlink(path))
    if not path.exists():
        return None
    if not path.is_file():
        raise TransactionError(f"{path} is not a regular file")
    return path.read_bytes()


def digest(data):
    if isinstance(data, Symlink):
        return "symlink:" + hashlib.sha256(os.fsencode(data.target)).hexdigest()
    return hashlib.sha256(data).hexdigest() if data is not None else None


def replace(path, data, mode=0o600):
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, Symlink):
        # A private directory avoids a name-reuse race when preparing the link.
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".leo-install-") as tmp:
            link = Path(tmp) / "link"
            link.symlink_to(data.target)
            os.replace(link, path)
        return
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".leo-install-")
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def pending_path(backup):
    """Where a commit writes its backup until every replacement has landed."""
    backup = Path(backup)
    return backup.with_name(backup.name + ".pending")


@contextlib.contextmanager
def _locked(backup):
    backup = Path(backup)
    backup.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(backup) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _write_pending_excl(pending, data):
    try:
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise OSError(errno.EEXIST, f"an interrupted installation left {pending}; roll it back "
                      "(leo-install.py <harness> --rollback) before installing again") from None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            pending.unlink()
        raise


class Transaction:
    def __init__(self, backup, boundaries=None):
        """`boundaries`, when given, are the only directories under which a commit
        may create missing parent directories; anything else must already exist."""
        self.backup = Path(backup)
        self.boundaries = None if boundaries is None else [Path(b).resolve() for b in boundaries]
        self.changes = {}
        self.before_modes = {}

    def stage(self, path, data, mode=None, follow_symlinks=True):
        # Preserve intentional dotfile symlinks on a write: resolving means the
        # bytes land on the target and the link keeps pointing there. A DELETE
        # is the opposite -- resolving would unlink the target and leave a
        # dangling link where the caller asked for the link itself to go.
        path = Path(path)
        if not follow_symlinks or isinstance(data, Symlink) or (data is None and path.is_symlink()):
            path = path.parent.resolve() / path.name
        else:
            path = path.resolve()
        original = snapshot(path)
        before_mode = path.stat().st_mode & 0o777 if isinstance(original, bytes) else None
        mode = mode if mode is not None else (before_mode if before_mode is not None else 0o600)
        if original != data:
            self.changes[path] = (original, data, mode)
            self.before_modes[path] = before_mode
        else:
            self.changes.pop(path, None)
            self.before_modes.pop(path, None)

    def _check_parents(self):
        if self.boundaries is None:
            return
        for path, (_, after, _) in self.changes.items():
            parent = Path(path).parent
            if after is None or parent.is_dir():
                continue
            if not any(b.is_dir() and (parent == b or b in parent.parents) for b in self.boundaries):
                raise OSError(errno.ENOENT, f"refusing to create {parent}: it is outside the directories this run may write")

    def missing_dirs(self):
        """Directories this commit would create: the missing parents of its writes."""
        out = set()
        for path, (_, after, _) in self.changes.items():
            if after is None:
                continue
            parent = Path(path).parent
            while not parent.exists() and parent != parent.parent:
                out.add(parent)
                parent = parent.parent
        return out

    def commit(self):
        if not self.changes:
            return
        pending = pending_path(self.backup)
        self._check_parents()
        with _locked(self.backup):
            # A pending backup is the only record of an interrupted commit's original
            # bytes. Overwriting it would make that commit impossible to undo.
            if pending.exists() or pending.is_symlink():
                raise OSError(errno.EEXIST, f"an interrupted installation left {pending}; roll it back "
                              "(leo-install.py <harness> --rollback) before installing again")
            for path, (before, _, _) in self.changes.items():
                current = snapshot(path)
                if current != before:
                    raise OSError(f"concurrent edit at {path}; installation aborted")
            created_dirs = sorted(str(d) for d in self.missing_dirs())
            backup = {"schema": 2 if any(isinstance(value, Symlink)
                      for before, after, _ in self.changes.values() for value in (before, after)) else 1, "files": [
                {"path": str(path), "before": base64.b64encode(before).decode() if isinstance(before, bytes) else None,
                 **({"before_symlink": before.target} if isinstance(before, Symlink) else {}),
                 **({"before_mode": self.before_modes[path]} if self.before_modes.get(path) is not None else {}),
                 "after_sha256": digest(after), "mode": mode}
                for path, (before, after, mode) in self.changes.items()],
                # Only these may be pruned on rollback: an empty directory that was
                # already there belongs to the user.
                "created_dirs": created_dirs}
            # Persist recovery before any target change, under a pending name: the
            # last good backup is replaced only once every write below has landed,
            # so a failed commit cannot cost the ability to undo the previous one.
            # Nothing is transmitted; backups remain private on this machine.
            _write_pending_excl(pending, (json.dumps(backup, indent=2) + "\n").encode())
            applied = []
            try:
                for path, (before, after, mode) in self.changes.items():
                    try:
                        replace(path, after, mode)
                    except OSError as exc:
                        raise OSError(f"could not write {path}: {exc.strerror or exc}") from exc
                    restore_mode = self.before_modes.get(path)
                    applied.append((path, before, restore_mode if restore_mode is not None else mode))
            except BaseException:
                for path, before, restore_mode in reversed(applied):
                    replace(path, before, restore_mode)
                for directory in sorted(created_dirs, key=lambda d: len(Path(d).parts), reverse=True):
                    with contextlib.suppress(OSError):
                        Path(directory).rmdir()
                # Every applied write is undone. Should restoring itself fail, the
                # pending backup stays behind for --rollback to finish the job.
                pending.unlink(missing_ok=True)
                raise
            os.replace(pending, self.backup)


def rollback(backup, boundary=None, redo=None, extra_boundaries=()):
    """Undo an installation. `boundary` bounds the empty-directory cleanup.

    A pending backup beside `backup` belongs to a commit that was interrupted
    part-way; it is undone first, and the last completed backup is kept.
    `redo` is where the rollback's own transient record goes (default: beside
    `backup`).
    """
    backup = Path(backup)
    if pending_path(backup).is_file():
        backup = pending_path(backup)
    try:
        data = json.loads(backup.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise TransactionError(f"invalid installation backup: {exc}") from None
    if not isinstance(data, dict) or data.get("schema") not in (1, 2) or not isinstance(data.get("files"), list):
        raise TransactionError("invalid installation backup")
    redo = Path(redo) if redo is not None else backup.with_name(backup.name.split(".")[0] + "-redo.json")
    tx = Transaction(redo, None if boundary is None else (boundary, backup.parent, redo.parent) + tuple(extra_boundaries))
    for entry in data["files"]:
        if not isinstance(entry, dict):
            raise TransactionError("invalid backup entry")
        for req in ("path", "before", "after_sha256", "mode"):
            if req not in entry:
                raise TransactionError(f"invalid backup entry: missing {req!r}")
        raw_path, raw_before, after_sha = entry["path"], entry["before"], entry["after_sha256"]
        if not isinstance(raw_path, str) or not raw_path:
            raise TransactionError("invalid backup path")
        if raw_before is not None and not isinstance(raw_before, str):
            raise TransactionError("invalid backup content")
        if after_sha is not None and not isinstance(after_sha, str):
            raise TransactionError("invalid backup digest")
        mode = entry.get("before_mode") if entry.get("before_mode") is not None else entry["mode"]
        if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= 0o777:
            raise TransactionError("invalid backup mode")
        if isinstance(entry["mode"], bool) or not isinstance(entry["mode"], int) or not 0 <= entry["mode"] <= 0o777:
            raise TransactionError("invalid backup mode")
        path = Path(raw_path)
        if not path.is_absolute():
            raise TransactionError("backup paths must be absolute")
        current = snapshot(path)
        try:
            original = base64.b64decode(raw_before, validate=True) if raw_before is not None else None
        except ValueError as exc:
            raise TransactionError(f"invalid backup content: {exc}") from None
        if "before_symlink" in entry:
            target = entry["before_symlink"]
            if data["schema"] != 2 or not isinstance(target, str) or not target or "\0" in target or original is not None:
                raise TransactionError("invalid symlink backup")
            original = Symlink(target)
        if current == original:
            continue  # interrupted install had not applied this entry
        if digest(current) != after_sha:
            raise TransactionError(f"{path} changed since installation; refusing rollback")
        tx.stage(path, original, mode, follow_symlinks=False)
    restored = len(tx.changes)
    tx.commit()
    created = data.get("created_dirs")
    prune_empty_dirs(tx.changes, boundary,
                     only=[Path(d) for d in created if isinstance(d, str)] if isinstance(created, list) else None)
    # A completed rollback leaves nothing of its own behind: the redo receipt it
    # just wrote, and the backup it consumed, are both spent.
    tx.backup.unlink(missing_ok=True)
    backup.unlink(missing_ok=True)
    return restored


def prune_empty_dirs(changes, boundary, only=None):
    """Remove directories emptied by a deletion, never past `boundary`.

    `only` names the directories an installation recorded creating; no other
    directory is removed, since an empty one that was already there is the
    user's. Without that record (an install from before it was kept), a direct
    child of `boundary` such as ~/.codex/agents is never removed: it may have
    existed first.
    """
    if boundary is None:
        return
    boundary = Path(boundary).resolve()
    allowed = None if only is None else {Path(d).resolve() for d in only}
    for path, entry in changes.items():
        if entry[1] is not None:
            continue
        parent = Path(path).parent.resolve()
        while parent != boundary and boundary in parent.parents:
            if allowed is not None and parent not in allowed:
                break
            if allowed is None and parent.parent == boundary:
                break
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
