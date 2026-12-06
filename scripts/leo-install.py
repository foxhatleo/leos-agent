#!/usr/bin/env python3
"""Install OpenCode integration and safely clean up v12 leos-agent artifacts.

OpenCode 1 receives skill and reference copies with this machine's plugin root
baked in; OpenCode 2 registers skills directly via index.js, so installing there
registers the plugin and takes back unchanged earlier skill copies while keeping
edited ones.

Legacy v12 cleanup (`<harness> --cleanup-v12`) delegates harness uninstallation
verbatim to the frozen v12 snapshot under legacy/v12/ so receipt/ownership
guarantees are preserved without risking user-edited files.

Usage:
    leo-install.py opencode [--dry-run | --uninstall | --check | --rollback] [--force [PATH ...]]
    leo-install.py <harness> --cleanup-v12 [--check | --dry-run] [--purge-state]
"""

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from opencode_skills_render import (  # noqa: E402
	OPENCODE_SKILLS,
	PLUGIN_ROOT_TOKEN,
	PROVENANCE,
	opencode_payload,
)

HARNESSES = ("claude", "codex", "cursor", "hermes", "pi", "opencode")
RECEIPT = "leos-agent-paths.json"
LEGACY_BACKUP = "leos-agent-install-backup.json"
CHECK_PRESERVED = 3
OPENCODE2_SKILLS = "the plugin serves this skill on OpenCode 2; a kept copy overrides it"

OVERRIDES = {
	"claude": "CLAUDE_CONFIG_DIR",
	"codex": "CODEX_HOME",
	"hermes": "HERMES_HOME",
	"pi": "PI_CODING_AGENT_DIR",
	"opencode": "OPENCODE_CONFIG_DIR",
}
SETUP_HINTS = {
	"opencode": "run OpenCode once, or set OPENCODE_CONFIG_DIR (or XDG_CONFIG_HOME) to its config location",
}

# Orphaned v12 data entries in ~/.leos-agent-local (never touches handoffs, reviews,
# review-learnings, review-watcher*, model-prices*, or install-backups).
ORPHANED_V12_STATE = (
	"routing.json",
	"dispatch.jsonl",
	"dispatch.jsonl.1",
	"dispatch.jsonl.lock",
	"handbacks",
	"sessions",
	"bin/statusline",
)


class ConfigError(ValueError):
	"""A harness config location is missing or an override is unusable."""


class Result:
	"""What happened to one target, for the run report."""

	def __init__(self, target, status, detail="", diff=""):
		self.target = target
		self.status = status
		self.detail = detail
		self.diff = diff

	@property
	def changed(self):
		return self.status in ("created", "updated", "removed", "migrated")

	@property
	def failed(self):
		return self.status in ("error", "conflict")

	def line(self, pending):
		status = self.status
		if pending and self.changed:
			status = {
				"created": "to create",
				"updated": "to update",
				"removed": "to remove",
				"migrated": "to migrate",
			}[status]
		suffix = f" ({self.detail})" if self.detail else ""
		return f"  {status:9} {self.target}{suffix}"


def plugin_root():
	env = os.environ.get("LEOS_AGENT_ROOT")
	if env:
		return Path(env).expanduser().resolve()
	return Path(__file__).resolve().parents[1]


def read_version(root):
	try:
		data = json.loads((root / "package.json").read_text(encoding="utf-8"))
		return str(data.get("version") or "unknown")
	except (OSError, ValueError):
		return "unknown"


def read_text(path):
	raw = path.read_bytes()
	text = raw.decode("utf-8")
	crlf = b"\r\n" in raw
	return (text.replace("\r\n", "\n"), crlf)


def default_mode():
	current = os.umask(0)
	os.umask(current)
	return 0o666 & ~current


def encode(text, crlf=False):
	return (text.replace("\n", "\r\n") if crlf else text).encode("utf-8")


def atomic_write(path, text, crlf):
	from install_transaction import ACTIVE
	transaction = ACTIVE.get()
	data = encode(text, crlf)
	if transaction is not None:
		transaction.stage(path, data, path.stat().st_mode & 0o777 if path.is_file() else default_mode())
		return
	if path.is_symlink():
		path = Path(os.path.realpath(path))
	mode = path.stat().st_mode & 0o777 if path.is_file() else default_mode()
	handle, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".leo-install-")
	tmp = Path(tmp_name)
	try:
		with os.fdopen(handle, "wb") as fh:
			fh.write(data)
			fh.flush()
			os.fsync(fh.fileno())
		os.chmod(tmp, mode)
		os.replace(tmp, path)
	except BaseException:
		tmp.unlink(missing_ok=True)
		raise


def unified(path, before, after):
	return "".join(
		difflib.unified_diff(
			before.splitlines(keepends=True),
			after.splitlines(keepends=True),
			fromfile=f"{path} (current)",
			tofile=f"{path} (new)",
		)
	)


def write_if_changed(path, new_text, current, existed, crlf, args, label):
	if existed and current == new_text:
		return Result(label, "unchanged")
	diff = unified(path, current, new_text) if args.dry_run else ""
	if args.writes:
		atomic_write(path, new_text, crlf)
	return Result(label, "updated" if existed else "created", diff=diff)


def owned_copy(text):
	return (
		text.startswith("# Managed by leos-agent.")
		or text.startswith("# Installed by leos-agent.")
		or text.startswith("<!-- Managed by leos-agent. -->")
		or text.startswith("<!-- leos-agent -->")
		or text.startswith("---\n# Managed by leos-agent.\n")
	)


ROOT_DIRS = frozenset(("agents", "agents-claude", "commands", "hooks", "payload", "rules", "scripts", "skills", "skills-claude"))
PATH_TOKEN = re.compile(r'/[^\n"\'`]+')


def candidate_roots(text, limit=64):
	out = []
	for token in PATH_TOKEN.findall(text):
		parts = token.split("/")
		for index, part in enumerate(parts):
			if part in ROOT_DIRS and index > 1:
				root = "/".join(parts[:index])
				if root and root not in out:
					out.append(root)
		if len(out) >= limit:
			return out[:limit]
	return out


def root_variants(text):
	variants = {text}
	for root in candidate_roots(text):
		variants.add(text.replace(root, PLUGIN_ROOT_TOKEN))
	return variants


def digest(data):
	return hashlib.sha256(data).hexdigest()


class Receipt:
	"""What this installer wrote into one harness config directory."""

	def __init__(self, cfg, harness):
		self.cfg = cfg
		self.path = cfg / RECEIPT
		self.data = {}
		if self.path.is_file():
			try:
				data = json.loads(self.path.read_text(encoding="utf-8"))
			except ValueError:
				raise ValueError(f"{display(self.path)} is not valid JSON; fix or delete it, then re-run")
			if not isinstance(data, dict):
				raise ValueError(f"{display(self.path)} is not a leos-agent receipt; fix or delete it, then re-run")
			self.data = data
		files = self.data.get("files")
		self.files = {k: v for k, v in files.items() if isinstance(v, str)} if isinstance(files, dict) else {}
		self.pre_receipt = not isinstance(files, dict)
		self.backup = {}
		if self.pre_receipt:
			for candidate in (backup_path(harness), cfg / LEGACY_BACKUP):
				try:
					entries = json.loads(candidate.read_text()).get("files", [])
					self.backup.update(
						(e["path"], e["after_sha256"])
						for e in entries
						if isinstance(e, dict) and isinstance(e.get("path"), str)
					)
				except (OSError, ValueError, AttributeError, KeyError, TypeError, ConfigError):
					continue
		self.written = {}
		self.covered = set()
		self.meta = None
		dirs = self.data.get("created_dirs")
		self.created_dirs = _strings(dirs) if isinstance(dirs, list) else None
		self.dirs = []

	def key(self, path):
		return Path(os.path.relpath(path, self.cfg)).as_posix()

	def recorded(self, path):
		return self.files.get(self.key(path))

	def record(self, path, text):
		self.written[self.key(path)] = digest(encode(text))

	def evidence(self, path, raw, text):
		if self.recorded(path) == digest(raw):
			return True
		if not self.pre_receipt:
			return False
		if self.backup.get(str(Path(path).resolve())) == digest(raw):
			return True
		listed = self.data.get("instructions")
		return isinstance(listed, list) and str(path) in listed and owned_copy(text)

	def render(self):
		data = {"schema": 1, "files": dict(sorted(self.written.items()))}
		if self.dirs:
			data["created_dirs"] = self.dirs
		if self.meta:
			data.update(self.meta)
		return json.dumps(data, indent=2) + "\n"


def ownership(path, raw, receipt=None, expected=None):
	try:
		text = raw.decode("utf-8")
	except UnicodeDecodeError:
		if receipt is not None and receipt.recorded(path) == digest(raw):
			return "ours"
		if receipt is not None and receipt.recorded(path) is not None:
			return "edited"
		return "foreign"
	if expected is not None and text == expected:
		return "ours"
	if receipt is not None and receipt.evidence(path, raw, text):
		return "ours"
	if owned_copy(text) or (receipt is not None and receipt.recorded(path) is not None):
		return "edited"
	if PROVENANCE in text:
		return "legacy"
	return "foreign"


KEPT = {
	"edited": "edited since leos-agent wrote it",
	"legacy": "an older leos-agent copy, edited since",
	"foreign": "leos-agent did not write it",
}


def force_paths(args):
	"""The paths --force-path names (a list --force, from older callers, counts too)."""
	paths = []
	force = getattr(args, "force", None)
	if isinstance(force, (list, tuple)):
		paths.extend(force)
	paths.extend(getattr(args, "force_path", None) or [])
	return paths


def force_all(args):
	"""Whether a bare --force asks to replace every conflict."""
	force = getattr(args, "force", None)
	return force is True or (isinstance(force, (list, tuple)) and not force)


def forced(args, dest, status):
	paths = force_paths(args)
	if paths:
		target = os.path.realpath(dest)
		return any(os.path.realpath(os.path.abspath(os.path.expanduser(path))) == target for path in paths)
	if force_all(args):
		return status in ("edited", "foreign")
	return False


def install_file_copy(dest, payload, args, receipt=None, label=None):
	label = label or display(dest)
	existed = dest.is_file()
	if dest.exists() and not existed:
		return Result(label, "error", "not a regular file; refusing to replace it")
	if args.uninstall:
		if not existed:
			return Result(label, "unchanged", "not present")
		try:
			expected = payload() if callable(payload) else payload
		except (OSError, ValueError):
			expected = None
		state = ownership(dest, dest.read_bytes(), receipt, expected=expected)
		if state != "ours":
			return Result(label, "preserved", KEPT[state])
		if args.writes:
			remove_file(dest)
		return Result(label, "removed")
	if callable(payload):
		payload = payload()
	current = ""
	if existed:
		raw = dest.read_bytes()
		current = raw.decode("utf-8")
		if current != payload:
			state = ownership(dest, raw, receipt)
			if state == "legacy" and not forced(args, dest, state):
				return Result(label, "preserved", KEPT[state] + f"; delete it, or re-run with --force-path {dest}, "
					"to take this release's copy")
			if state in ("edited", "foreign") and not forced(args, dest, state):
				return Result(label, "conflict", KEPT[state] + "; move your changes elsewhere, or re-run with "
					f"--force-path {dest} to replace it")
	if receipt is not None:
		receipt.record(dest, payload)
	return write_if_changed(dest, payload, current, existed, False, args, label)


def retire_copy(dest, args, receipt=None, label=None, expected=None, why="retired"):
	label = label or display(dest)
	if not dest.is_file():
		return Result(label, "unchanged")
	if callable(expected):
		expected = expected()
	state = ownership(dest, dest.read_bytes(), receipt, expected=expected)
	if state != "ours":
		return Result(label, "preserved", f"{why}: {KEPT[state]}")
	if args.writes:
		remove_file(dest)
	return Result(label, "removed", why)


def display(path):
	path = Path(path)
	try:
		return "~/" + path.relative_to(Path.home()).as_posix()
	except ValueError:
		return str(path)


def override(name):
	value = os.environ.get(name)
	if not value:
		return None
	path = Path(value).expanduser()
	if not path.is_absolute():
		raise ConfigError(f"{name}={value!r} is not an absolute path; set it to one, or unset it")
	return path


def config_dir(harness, home=None):
	home = home or Path.home()
	explicit = override(OVERRIDES[harness]) if harness in OVERRIDES else None
	if explicit is not None:
		return explicit
	if harness == "opencode":
		return (override("XDG_CONFIG_HOME") or home / ".config") / "opencode"
	return {
		"claude": home / ".claude",
		"codex": home / ".codex",
		"cursor": home / ".cursor",
		"hermes": home / ".hermes",
		"pi": home / ".pi" / "agent",
	}[harness]


def require_config_dir(harness, cfg):
	if harness == "opencode" and not cfg.is_dir():
		raise ConfigError(f"{display(cfg)} does not exist, so {harness} is not configured here; "
			f"{SETUP_HINTS[harness]}. leo-install never creates a harness config directory")


def backup_path(harness):
	import state
	root = Path(state._data_root()).expanduser()
	if not root.is_absolute():
		raise ConfigError(f"LEOS_AGENT_LOCAL_PATH={str(root)!r} is not an absolute path; set it to one, or unset it")
	return root / "install-backups" / f"{harness}.json"


def prepare_backup_dir(backup):
	root = backup.parent.parent
	if not root.is_dir():
		os.makedirs(root, mode=0o700, exist_ok=True)
	os.makedirs(backup.parent, mode=0o700, exist_ok=True)
	os.chmod(backup.parent, 0o700)


def remove_file(path):
	from install_transaction import ACTIVE
	transaction = ACTIVE.get()
	if transaction is not None:
		transaction.stage(path, None)
	else:
		path.unlink()


def opencode_config_path(cfg):
	explicit = override("OPENCODE_CONFIG")
	if explicit is not None:
		if not explicit.parent.is_dir():
			raise ConfigError(f"OPENCODE_CONFIG points into {explicit.parent}, which does not exist; "
				"leo-install will not create it")
		return explicit
	jsonc = cfg / "opencode.jsonc"
	return jsonc if jsonc.exists() else cfg / "opencode.json"


def opencode_cache_spec(root):
	parts = Path(root).parts
	if len(parts) < 5 or parts[-1] != PROVENANCE or parts[-2] != "node_modules":
		return None
	if parts[-4] == "packages" and parts[-5] == "opencode":
		spec = parts[-3]
	elif len(parts) >= 6 and parts[-3].isdigit() and parts[-5] == "npm" and parts[-6] == "opencode":
		spec = parts[-4]
	else:
		return None
	if spec == PROVENANCE + "@latest":
		return PROVENANCE
	return spec if is_package_spec(spec) else None


PLUGIN_KEYS = ("plugin", "plugins")
OPENCODE_KEYS = ("instructions",) + PLUGIN_KEYS


def _strings(value):
	return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _entries(value):
	return list(value) if isinstance(value, list) else []


def is_package_spec(name):
	return isinstance(name, str) and (name == PROVENANCE or name.startswith(PROVENANCE + "@"))


def plugin_entry_name(entry):
	if isinstance(entry, str):
		return entry
	if isinstance(entry, list) and entry and isinstance(entry[0], str):
		return entry[0]
	if isinstance(entry, dict) and isinstance(entry.get("package"), str):
		return entry["package"]
	return None


def links_to(name, root):
	if not isinstance(name, str):
		return False
	if name.startswith("file://"):
		from urllib.parse import unquote, urlparse
		name = unquote(urlparse(name).path)
	if not os.path.isabs(name):
		return False
	resolved = Path(root).resolve()
	return Path(os.path.realpath(name)) in (resolved, resolved / "index.js")


def plugin_link(root):
	return Path(root).resolve().as_uri()


def edit_opencode_config(path, cfg, root, args, wanted, ours, created_keys, created_file, note="",
	restore=None, displace=None):
	from jsonc_edit import drop_empty_array, is_empty, properties, update_array
	restore, displace = restore or {}, displace or {}
	label = display(path)
	existed = path.is_file()
	if not existed and not wanted:
		return Result(label, "unchanged", "not present"), None
	current, crlf = read_text(path) if existed else ("{}\n", False)
	_, spans, _ = properties(current)
	created = set(created_keys) | {key for key, values in wanted.items() if values and key not in spans}
	created_file = created_file or not existed
	updated = current
	registration = {}
	for key in OPENCODE_KEYS:
		values = spans.get(key, (None, None, []))[2]
		if not isinstance(values, list):
			raise ValueError(f"{label}: {key} must be an array")
		additions = wanted.get(key, [])
		remove = [v for v in ours.get(key, []) if v not in additions] + list(displace.get(key, []))
		if key == "instructions":
			remove += [v for v in values if v in (str(root / "rules" / "preferences.md"), str(cfg / "leos-agent-routing.md"))]
		updated = update_array(updated, key, additions + list(restore.get(key, [])), remove,
			strings_only=key not in PLUGIN_KEYS)
		registration[key] = [v for v in additions if v in ours.get(key, []) or v not in values]
		if (not wanted or (key == "instructions" and not additions)) and key in created:
			updated = drop_empty_array(updated, key)
	delete = not wanted and created_file and is_empty(updated)
	if delete:
		status, detail = "removed", "leos-agent created it and nothing else is in it"
	elif current == updated:
		status, detail = "unchanged", ""
	else:
		status, detail = ("updated" if existed else "created"), ""
	detail = "; ".join(part for part in (detail, note) if part)
	diff = ""
	if args.dry_run and status != "unchanged":
		diff = unified(path, current if existed else "", "" if delete else updated)
	if args.writes and status != "unchanged":
		if delete:
			remove_file(path)
		else:
			atomic_write(path, updated, crlf)
	registration.update(config=str(path), created_keys=sorted(created), created_config=created_file)
	return Result(label, status, detail, diff=diff), registration


def manage_opencode_config(root, cfg, args, receipt):
	previous = receipt.data
	recorded = previous.get("config")
	recorded = Path(recorded) if isinstance(recorded, str) and os.path.isabs(recorded) else None
	ours = {key: _strings(previous.get(key)) for key in OPENCODE_KEYS}
	created_keys = set(_strings(previous.get("created_keys")))
	created_file = previous.get("created_config") is True
	recorded_displaced = previous.get("displaced") if isinstance(previous.get("displaced"), dict) else {}
	displaced = {key: _entries(recorded_displaced.get(key)) for key in PLUGIN_KEYS}
	if args.uninstall:
		path = recorded or opencode_config_path(cfg)
		return [edit_opencode_config(path, cfg, root, args, {}, ours, created_keys, created_file, restore=displaced)[0]]
	path = opencode_config_path(cfg)
	results = []
	if recorded is not None and recorded != path:
		moved, _ = edit_opencode_config(recorded, cfg, root, args, {}, ours, created_keys, created_file,
			note=f"registration moved to {display(path)}", restore=displaced)
		results.append(moved)
		ours, created_keys, created_file = {}, set(), False
		displaced = {key: [] for key in PLUGIN_KEYS}
	spans = {}
	if path.is_file():
		from jsonc_edit import properties
		spans = properties(read_text(path)[0])[1]
	present = {key: _entries(spans.get(key, (0, 0, []))[2]) for key in PLUGIN_KEYS}
	theirs = [entry for key in PLUGIN_KEYS for entry in present[key] if entry not in ours[key]]
	key = "plugins" if "plugins" in spans else "plugin"
	spec = opencode_cache_spec(root)
	restore = displace = {}
	if spec is not None:
		restore = {k: [e for e in displaced[k] if e not in present[k]] for k in PLUGIN_KEYS}
		registered = any(restore.values()) or any(
			is_package_spec(plugin_entry_name(entry)) or links_to(plugin_entry_name(entry), root) for entry in theirs)
		plugin, remaining = ([] if registered else [spec]), {}
	else:
		plugin = [] if any(links_to(plugin_entry_name(entry), root) for entry in theirs) else [plugin_link(root)]
		displace = {k: [e for e in present[k] if e not in ours[k] and is_package_spec(plugin_entry_name(e))]
			for k in PLUGIN_KEYS}
		remaining = {k: [e for e in displaced[k] if e not in present[k]] + displace[k] for k in PLUGIN_KEYS}
	wanted = {key: plugin}
	result, registration = edit_opencode_config(path, cfg, root, args, wanted, ours, created_keys, created_file,
		restore=restore, displace=displace)
	remaining = {k: v for k, v in remaining.items() if v}
	if remaining:
		registration["displaced"] = remaining
	receipt.meta = registration
	results.append(result)
	return results


def finish_receipt(receipt, args, results):
	out = []
	for rel, recorded in sorted(receipt.files.items()):
		path = receipt.cfg / rel
		normal = os.path.normpath(rel)
		if rel in receipt.covered or os.path.isabs(normal) or normal.split(os.sep)[0] == ".." or not path.is_file():
			continue
		if digest(path.read_bytes()) != recorded:
			out.append(Result(display(path), "preserved", "no longer shipped; edited since leos-agent wrote it"))
			continue
		if args.writes:
			remove_file(path)
		out.append(Result(display(path), "removed", "no longer shipped"))
	if not args.writes or any(r.failed for r in results + out):
		return out
	if args.uninstall:
		if receipt.path.is_file():
			remove_file(receipt.path)
	else:
		from install_transaction import ACTIVE
		transaction = ACTIVE.get()
		base = receipt.cfg.resolve()
		new = {Path(os.path.relpath(d, base)).as_posix() for d in (transaction.missing_dirs() if transaction else ())
			if base in Path(d).parents}
		kept = {d for d in receipt.created_dirs or () if (base / d).is_dir()}
		receipt.dirs = sorted(new | kept)
		text = receipt.render()
		current = receipt.path.read_text(encoding="utf-8") if receipt.path.is_file() else None
		if current != text:
			atomic_write(receipt.path, text, False)
	return out


def _run_opencode_targets(root, args):
	cfg = config_dir("opencode")
	require_config_dir("opencode", cfg)
	receipt = Receipt(cfg, "opencode")
	targets = []

	def copy(dest, payload):
		receipt.covered.add(receipt.key(dest))
		targets.append((display(dest), lambda: install_file_copy(dest, payload, args, receipt, display(dest))))

	def retire(dest, expected=None, why="retired"):
		if dest.is_file():
			receipt.covered.add(receipt.key(dest))
			targets.append((display(dest), lambda: retire_copy(dest, args, receipt, display(dest), expected, why=why)))

	targets.append(("opencode config", lambda: manage_opencode_config(root, cfg, args, receipt)))
	from opencode_version import is_v2
	place = (lambda dest, payload: retire(dest, payload, why=OPENCODE2_SKILLS)) if is_v2() else copy
	for skill_name in OPENCODE_SKILLS:
		for ref in sorted((root / "skills" / skill_name / "reference").glob("*.md")):
			place(cfg / "skills" / skill_name / "reference" / ref.name, lambda s=ref: opencode_payload(s, root))
		src = root / "skills" / skill_name / "SKILL.md"
		place(cfg / "skills" / skill_name / "SKILL.md", lambda s=src: opencode_payload(s, root))

	results = []

	def attempt(label, target):
		try:
			outcome = target()
			results.extend(outcome if isinstance(outcome, list) else [outcome])
		except ValueError as exc:
			results.append(Result(label, "error", str(exc)))
		except UnicodeDecodeError:
			results.append(Result(label, "error", "not valid UTF-8 text; refusing to rewrite it"))
		except OSError as exc:
			results.append(Result(label, "error", exc.strerror or str(exc)))

	for label, target in targets:
		attempt(label, target)
	attempt(display(receipt.path), lambda: finish_receipt(receipt, args, results))
	return results, receipt


def run(harness, root, args):
	if harness != "opencode":
		return [Result(harness, "error", "only opencode requires installation in v13; use --cleanup-v12 to remove v12 artifacts")]
	from install_transaction import ACTIVE, Transaction, pending_path, prune_empty_dirs
	try:
		cfg = config_dir(harness)
		require_config_dir(harness, cfg)
		backup = backup_path(harness)
	except ConfigError as exc:
		return [Result(harness, "error", str(exc))]
	if args.writes and pending_path(backup).exists():
		return [Result(harness, "error", f"an interrupted installation left {display(pending_path(backup))}; "
			f"run leo-install.py {harness} --rollback first")]
	tx = Transaction(backup, boundaries=(cfg, backup.parent))
	token = ACTIVE.set(tx) if args.writes else None
	try:
		results, receipt = _run_opencode_targets(root, args)
		if not args.writes:
			return results
		if any(result.failed for result in results):
			for result in results:
				if result.changed:
					result.status = "skipped"
					result.detail = "transaction aborted; another target needs attention"
			return results
		legacy = cfg / LEGACY_BACKUP
		if tx.changes or legacy.is_file():
			prepare_backup_dir(backup)
		try:
			tx.commit()
		except OSError as exc:
			for result in results:
				if result.changed:
					result.status = "skipped"
					result.detail = "rolled back; a write failed"
			results.append(Result(harness, "error", str(exc)))
			return results
		created = None if receipt is None or receipt.created_dirs is None else \
			[cfg.resolve() / d for d in receipt.created_dirs]
		prune_empty_dirs(tx.changes, cfg, only=created)
		migrate_legacy_backup(legacy, backup, superseded=bool(tx.changes))
		return results
	except (ValueError, OSError) as exc:
		return [Result(harness, "error", str(exc))]
	finally:
		if token is not None:
			ACTIVE.reset(token)


def migrate_legacy_backup(legacy, backup, superseded):
	if not legacy.is_file():
		return
	if not superseded and not backup.exists():
		from install_transaction import replace
		replace(backup, legacy.read_bytes(), 0o600)
	legacy.unlink()


def rollback_source(harness):
	from install_transaction import pending_path
	backup = backup_path(harness)
	candidates = [pending_path(backup), backup]
	try:
		candidates.append(config_dir(harness) / LEGACY_BACKUP)
	except ConfigError:
		pass
	return next((path for path in candidates if path.is_file()), None)


def _orphaned_state_paths():
	import state
	data_root = Path(state._data_root()).expanduser()
	found = []
	for rel in ORPHANED_V12_STATE:
		candidate = data_root / rel
		if candidate.exists() or candidate.is_symlink():
			found.append(candidate)
	return data_root, found


def _cleanup_v12(harness, root, args):
	legacy_root = root / "legacy" / "v12"
	legacy_script = legacy_root / "scripts" / "leo-install.py"
	if not legacy_script.is_file():
		print(f"leo-install: missing frozen v12 snapshot at {legacy_script}", file=sys.stderr)
		return 1

	cfg = config_dir(harness)
	harness_leftovers = False
	if cfg.is_dir():
		env = dict(os.environ, LEOS_AGENT_ROOT=str(legacy_root), LEOS_AGENT_PRICE_REFRESH="off")
		if args.check or args.dry_run:
			snippet = (
				"import importlib.util, json, sys, types; "
				"from pathlib import Path; "
				"root = Path(sys.argv[1]); "
				"spec = importlib.util.spec_from_file_location('v12_install', root / 'scripts' / 'leo-install.py'); "
				"mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
				"f_all = json.loads(sys.argv[3]); f_paths = json.loads(sys.argv[4]); "
				"a = types.SimpleNamespace(dry_run=True, uninstall=True, check=False, force=f_all, force_path=f_paths, writes=False); "
				"res = mod.run(sys.argv[2], root, a); "
				"print('\\n'.join(r.line(pending=True) for r in res)); "
				"sys.exit(json.dumps({'changed': any(r.changed for r in res), 'preserved': any(r.status == 'preserved' for r in res), 'failed': any(r.failed for r in res)}))"
			)
			cmd = [sys.executable, "-c", snippet, str(legacy_root), harness,
				json.dumps(force_all(args)), json.dumps(force_paths(args))]
			proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
			if proc.stdout:
				print(proc.stdout.rstrip())
			try:
				summary = json.loads(proc.stderr.splitlines()[-1]) if proc.stderr else {}
			except (ValueError, IndexError):
				if proc.stderr:
					print(proc.stderr.rstrip(), file=sys.stderr)
				return proc.returncode or 1
			if summary.get("failed"):
				return 1
			harness_leftovers = bool(summary.get("changed") or summary.get("preserved"))
		else:
			cmd = [sys.executable, str(legacy_script), harness, "--uninstall"]
			if force_all(args):
				cmd.append("--force")
			for fpath in force_paths(args):
				cmd.extend(["--force-path", fpath])
			proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
			if proc.stdout:
				print(proc.stdout.rstrip())
			if proc.stderr:
				print(proc.stderr.rstrip(), file=sys.stderr)
			if proc.returncode != 0:
				return proc.returncode
	else:
		print(f"v12 cleanup ({harness}): {display(cfg)} not present; no harness files to remove")

	data_root, orphaned = _orphaned_state_paths()
	if orphaned:
		print(f"\nOrphaned v12 state under {display(data_root)}:")
		for path in orphaned:
			if args.purge_state and args.writes:
				if path.is_dir() and not path.is_symlink():
					shutil.rmtree(path)
				else:
					path.unlink()
				print(f"  removed   {display(path)}")
			else:
				action = "to remove" if (args.purge_state and args.dry_run) else "found"
				print(f"  {action:9} {display(path)}")
		if args.purge_state and args.writes:
			bin_dir = data_root / "bin"
			if bin_dir.is_dir() and not any(bin_dir.iterdir()):
				bin_dir.rmdir()
		if not args.purge_state and not args.check:
			print("Re-run with --purge-state to remove orphaned v12 state (handoffs/reviews/watcher state stay untouched).")

	if args.check:
		if harness_leftovers or orphaned:
			print("\nv12 leftovers remain; run leo-install.py %s --cleanup-v12%s" % (
				harness, " --purge-state" if orphaned else ""))
			return 1
		print("\nno v12 leftovers found")
	return 0


def build_parser():
	parser = argparse.ArgumentParser(
		prog="leo-install.py",
		description="Install OpenCode integration, or safely remove v12 leos-agent artifacts.",
	)
	parser.add_argument("harness", choices=HARNESSES, help="harness name (only opencode installs in v13; others require --cleanup-v12)")
	mode = parser.add_mutually_exclusive_group()
	mode.add_argument("--dry-run", action="store_true", help="show diffs, write nothing")
	mode.add_argument("--uninstall", action="store_true", help="remove owned OpenCode integration files")
	mode.add_argument("--check", action="store_true", help="exit non-zero if anything is out of date or v12 leftovers remain")
	mode.add_argument("--rollback", action="store_true", help="undo the last OpenCode install or uninstall")
	parser.add_argument("--cleanup-v12", action="store_true", help="remove owned v12 artifacts using the frozen legacy/v12 snapshot")
	parser.add_argument("--purge-state", action="store_true", help="with --cleanup-v12, also remove orphaned v12 files in ~/.leos-agent-local")
	parser.add_argument("--force", action="store_true",
		help="replace every conflicting file (not a preserved older copy)")
	parser.add_argument("--force-path", action="append", default=[], metavar="PATH",
		help="replace this file (a conflict or preserved older copy); repeatable")
	return parser


def rewrite_legacy_force(argv):
	"""Accept the old `--force [PATH ...] <harness>` spelling."""
	out = []
	i = 0
	argv = list(argv)
	while i < len(argv):
		tok = argv[i]
		if tok != "--force":
			out.append(tok)
			i += 1
			continue
		i += 1
		paths = []
		while i < len(argv) and not argv[i].startswith("-") and argv[i] not in HARNESSES:
			paths.append(argv[i])
			i += 1
		if paths:
			for path in paths:
				out.extend(["--force-path", path])
		else:
			out.append("--force")
	return out


def main(argv=None):
	parser = build_parser()
	args = parser.parse_args(rewrite_legacy_force(sys.argv[1:] if argv is None else argv))
	args.writes = not (args.dry_run or args.check)

	if args.cleanup_v12:
		if args.uninstall or args.rollback:
			parser.error("--cleanup-v12 cannot be combined with --uninstall or --rollback")
		return _cleanup_v12(args.harness, plugin_root(), args)
	if args.purge_state:
		parser.error("--purge-state requires --cleanup-v12")
	if args.harness != "opencode":
		parser.error(f"{args.harness} uses native plugin discovery in v13; pass --cleanup-v12 to remove v12 artifacts")

	if args.rollback:
		from install_transaction import rollback
		try:
			source = rollback_source(args.harness)
			if source is None:
				print(f"leo-install: nothing to roll back for {args.harness}; no installation backup at "
					f"{display(backup_path(args.harness))}", file=sys.stderr)
				return 1
			boundary = config_dir(args.harness)
			redo = backup_path(args.harness).with_name(f"{args.harness}-redo.json")
			prepare_backup_dir(redo)
			print(f"restored {rollback(source, boundary, redo=redo)} files")
			return 0
		except (ValueError, OSError) as exc:
			print(f"rollback refused: {exc}", file=sys.stderr)
			return 1

	root = plugin_root()
	if not (root / "scripts" / "ghreview.py").is_file():
		sys.exit(f"leo-install: cannot find plugin root from {root}; set LEOS_AGENT_ROOT")

	version = read_version(root)
	results = run(args.harness, root, args)
	if args.uninstall:
		verb = "removing"
	elif args.writes:
		verb = "installing"
	else:
		verb = "would install"
	print(f"leos-agent {version} | {verb} {args.harness}")
	for res in results:
		print(res.line(pending=not args.writes))
		if res.diff:
			print("".join(f"    {ln}" for ln in res.diff.splitlines(keepends=True)))

	changed = [r for r in results if r.changed]
	failed = [r for r in results if r.failed]
	preserved = [r for r in results if r.status == "preserved"]
	if failed:
		print(f"\n{len(failed)} target(s) could not be handled; nothing was written")
		return 1
	if preserved:
		print(f"\n{len(preserved)} file(s) preserved as they are; see above")
	if args.check:
		if changed:
			print(f"\n{len(changed)} target(s) out of date; run leo-install.py {args.harness}")
			return 1
		if preserved:
			print(f"\nnot current: {len(preserved)} preserved file(s) keep an older payload; delete each, "
				f"or rerun leo-install.py {args.harness} --force <path> for the ones to replace")
			return CHECK_PRESERVED
		print("\nup to date")
		return 0
	if args.dry_run:
		print(f"\n{len(changed)} target(s) would change; nothing written")
	else:
		print(f"\n{len(changed)} target(s) changed")
	return 0


if __name__ == "__main__":
	sys.exit(main())
