"""Behavioral tests for OpenCode installation and v12 cleanup."""

import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_CONFIG_ENV = {
    "CODEX_HOME", "CLAUDE_CONFIG_DIR", "HERMES_HOME", "PI_CODING_AGENT_DIR",
    "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG", "XDG_CONFIG_HOME", "LEOS_AGENT_LOCAL_PATH",
}
_TEST_ENV = None


def setUpModule():
    global _TEST_ENV
    env = {k: v for k, v in os.environ.items() if k not in _CONFIG_ENV}
    env["LEOS_AGENT_PRICE_REFRESH"] = "off"
    _TEST_ENV = mock.patch.dict(os.environ, env, clear=True)
    _TEST_ENV.start()


def tearDownModule():
    _TEST_ENV.stop()


ROOT = Path(__file__).resolve().parent.parent
DIRS = {
    "claude": ".claude", "codex": ".codex", "cursor": ".cursor",
    "hermes": ".hermes", "pi": ".pi/agent", "opencode": ".config/opencode",
}


def load_installer():
    spec = importlib.util.spec_from_file_location("leo_install_test", ROOT / "scripts" / "leo-install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def args(**overrides):
    values = {"dry_run": False, "uninstall": False, "check": False, "force": False, "force_path": [], "writes": True}
    values.update(overrides)
    return types.SimpleNamespace(**values)


def without_opencode(path):
    return os.pathsep.join(
        d for d in path.split(os.pathsep) if d and not os.access(os.path.join(d, "opencode"), os.X_OK)
    )


def isolated(installer, home):
    return (
        mock.patch.object(installer.Path, "home", return_value=home),
        mock.patch.dict(os.environ, {
            "LEOS_AGENT_LOCAL_PATH": str(home / ".leos-agent-local"),
            "PATH": without_opencode(os.environ.get("PATH", "")),
        }),
    )


def tree(base, skip=(".leos-agent-local",)):
    out = {}
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base).as_posix()
        if rel.split("/")[0] in skip:
            continue
        if path.is_symlink():
            out[rel] = ("link", os.readlink(path))
        elif path.is_file():
            out[rel] = ("file", path.read_bytes(), path.stat().st_mode & 0o777)
        else:
            out[rel] = ("dir",)
    return out


class InstallerCase(unittest.TestCase):
    harnesses = ()

    @classmethod
    def setUpClass(cls):
        cls.installer = load_installer()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        for harness in self.harnesses:
            (self.home / DIRS[harness]).mkdir(parents=True, exist_ok=True)

    def cfg(self, harness):
        return self.home / DIRS[harness]

    def run_harness(self, harness, root=ROOT, **overrides):
        home_patch, env_patch = isolated(self.installer, self.home)
        with contextlib.ExitStack() as stack:
            stack.enter_context(home_patch)
            stack.enter_context(env_patch)
            return self.installer.run(harness, root, args(**overrides))

    def by_target(self, results):
        return {r.target: r for r in results}

    def label(self, path):
        return "~/" + Path(path).relative_to(self.home).as_posix()

    def assertClean(self, results, phase=""):
        self.assertFalse(any(r.failed for r in results), f"{phase}: {[(r.target, r.status, r.detail) for r in results]}")

    def cli(self, harness, *flags, env=None):
        environment = {
            **os.environ, "HOME": str(self.home),
            "LEOS_AGENT_LOCAL_PATH": str(self.home / ".leos-agent-local"),
            "LEOS_AGENT_PRICE_REFRESH": "off", "PYTHONDONTWRITEBYTECODE": "1",
            "PATH": without_opencode(os.environ.get("PATH", "")), **(env or {}),
        }
        for name in ("LEOS_AGENT_ROOT", "CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT"):
            environment.pop(name, None)
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "leo-install.py"), harness, *flags],
            env=environment, capture_output=True, text=True, cwd=str(self.home), timeout=60,
        )


class TestOpenCodePayload(InstallerCase):
    harnesses = ("opencode",)

    def test_round_trip_covers_every_copied_file_and_restores_the_tree(self):
        cfg = self.cfg("opencode")
        config = cfg / "opencode.jsonc"
        config.write_text('{\n  // keep comment\n  "theme": "dark"\n}\n', encoding="utf-8")
        before = tree(self.home)

        installed = self.run_harness("opencode")
        self.assertClean(installed, "install")
        self.assertEqual(self.by_target(installed)[self.label(config)].status, "updated")
        self.assertIn("// keep comment", config.read_text(encoding="utf-8"))
        for skill in self.installer.OPENCODE_SKILLS:
            self.assertTrue((cfg / "skills" / skill / "SKILL.md").is_file(), skill)
        # Idempotent second run.
        second = self.run_harness("opencode")
        self.assertClean(second, "second")
        self.assertTrue(all(r.status == "unchanged" for r in second))

        uninstalled = self.run_harness("opencode", uninstall=True)
        self.assertClean(uninstalled, "uninstall")
        self.assertEqual(tree(self.home), before)

    def test_absent_config_is_created_and_deleted_on_uninstall(self):
        cfg = self.cfg("opencode")
        before = tree(self.home)
        self.assertClean(self.run_harness("opencode"), "install")
        self.assertTrue((cfg / "opencode.json").is_file())
        self.assertClean(self.run_harness("opencode", uninstall=True), "uninstall")
        self.assertEqual(tree(self.home), before)

    def test_crlf_config_preserves_crlf(self):
        config = self.cfg("opencode") / "opencode.json"
        config.write_bytes(b'{\r\n  "theme": "dark"\r\n}\r\n')
        self.assertClean(self.run_harness("opencode"), "install")
        self.assertIn(b"\r\n", config.read_bytes())

    def test_copies_carry_absolute_root_and_no_placeholders(self):
        self.assertClean(self.run_harness("opencode"), "install")
        for skill in self.installer.OPENCODE_SKILLS:
            text = (self.cfg("opencode") / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("<plugin-root>", text)
            self.assertIn(str(ROOT), text)

    def test_foreign_skill_copy_conflicts_without_force(self):
        dest = self.cfg("opencode") / "skills" / "review-pr" / "SKILL.md"
        dest.parent.mkdir(parents=True)
        dest.write_text("# Stranger skill\n", encoding="utf-8")
        res = self.run_harness("opencode")
        self.assertEqual(self.by_target(res)[self.label(dest)].status, "conflict")
        self.assertEqual(dest.read_text(encoding="utf-8"), "# Stranger skill\n")

        forced = self.run_harness("opencode", force_path=[str(dest)])
        self.assertClean(forced, "forced")
        self.assertIn("leos-agent", dest.read_text(encoding="utf-8"))

    def test_rollback_restores_prior_config_and_files(self):
        config = self.cfg("opencode") / "opencode.json"
        config.write_text('{"theme": "light"}\n', encoding="utf-8")
        before = tree(self.home)
        self.assertEqual(self.cli("opencode").returncode, 0)
        self.assertTrue((self.cfg("opencode") / "skills" / "review-pr" / "SKILL.md").is_file())
        rb = self.cli("opencode", "--rollback")
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertEqual(tree(self.home), before)

    def test_checkout_displaces_npm_spec_and_uninstall_restores_it(self):
        config = self.cfg("opencode") / "opencode.json"
        config.write_text('{"plugin": ["leos-agent"]}\n', encoding="utf-8")
        self.assertClean(self.run_harness("opencode"), "install")
        plugins = json.loads(config.read_text(encoding="utf-8"))["plugin"]
        self.assertEqual(plugins, [ROOT.resolve().as_uri()])
        self.assertClean(self.run_harness("opencode", uninstall=True), "uninstall")
        self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["plugin"], ["leos-agent"])


class TestOpenCode2Skills(InstallerCase):
    harnesses = ("opencode",)

    def test_opencode_2_skips_copies_and_retires_unchanged_ones(self):
        self.assertClean(self.run_harness("opencode"), "opencode1")
        edited = self.cfg("opencode") / "skills" / "handoff" / "SKILL.md"
        edited.write_text(edited.read_text(encoding="utf-8") + "\n# My custom note\n", encoding="utf-8")
        unchanged = self.cfg("opencode") / "skills" / "review-pr" / "SKILL.md"
        self.assertTrue(unchanged.is_file())

        with mock.patch("opencode_version.is_v2", return_value=True):
            res = self.run_harness("opencode")
        self.assertClean(res, "opencode2")
        self.assertFalse(unchanged.exists())
        self.assertTrue(edited.exists())
        self.assertEqual(self.by_target(res)[self.label(edited)].status, "preserved")


class TestOpenCodeCacheSpec(InstallerCase):
    harnesses = ("opencode",)

    def test_opencode_2_cache_layout_keeps_package_spec(self):
        cache_root = self.home / ".cache" / "opencode" / "npm" / "leos-agent@latest" / "1700000000" / "node_modules" / "leos-agent"
        for rel in ("scripts", "skills"):
            shutil.copytree(ROOT / rel, cache_root / rel, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(ROOT / "package.json", cache_root / "package.json")
        config = self.cfg("opencode") / "opencode.json"
        config.write_text('{"plugins": []}\n', encoding="utf-8")
        self.assertClean(self.run_harness("opencode", root=cache_root), "cache")
        self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["plugins"], ["leos-agent"])


class TestV12Cleanup(InstallerCase):
    harnesses = ("claude", "codex", "cursor", "opencode", "hermes", "pi")

    def run_v12(self, harness, *flags):
        v12 = ROOT / "legacy" / "v12"
        env = {
            **os.environ,
            "HOME": str(self.home),
            "LEOS_AGENT_LOCAL_PATH": str(self.home / ".leos-agent-local"),
            "LEOS_AGENT_PRICE_REFRESH": "off",
            "LEOS_AGENT_ROOT": str(v12),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PATH": without_opencode(os.environ.get("PATH", "")),
        }
        return subprocess.run(
            [sys.executable, str(v12 / "scripts" / "leo-install.py"), harness, *flags],
            env=env, capture_output=True, text=True, cwd=str(self.home), timeout=60,
        )

    def test_cleanup_v12_removes_v12_artifacts_across_harnesses_and_preserves_user_data(self):
        for h in ("claude", "codex", "cursor", "opencode"):
            r = self.run_v12(h)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        # Add orphaned v12 local state plus user data that must survive --purge-state.
        local = self.home / ".leos-agent-local"
        local.mkdir(parents=True, exist_ok=True)
        (local / "routing.json").write_text('{"claude":{"cheap":"haiku"}}\n', encoding="utf-8")
        (local / "dispatch.jsonl").write_text('{"ts":"2026-10-01T00:00:00Z"}\n', encoding="utf-8")
        (local / "bin").mkdir(parents=True, exist_ok=True)
        (local / "bin" / "statusline").write_text("#!/bin/sh\n", encoding="utf-8")
        (local / "handoffs").mkdir(parents=True)
        (local / "handoffs" / "keep.md").write_text("# Keep me\n", encoding="utf-8")
        (local / "review-watcher.json").write_text('{"o/r":{}}\n', encoding="utf-8")
        (local / "reviews").mkdir(parents=True)
        (local / "reviews" / "keep.json").write_text("{}\n", encoding="utf-8")

        # --cleanup-v12 --check flags leftovers before cleanup.
        chk = self.cli("codex", "--cleanup-v12", "--check")
        self.assertEqual(chk.returncode, 1, chk.stdout + chk.stderr)

        for h in ("claude", "codex", "cursor", "opencode"):
            res = self.cli(h, "--cleanup-v12")
            self.assertEqual(res.returncode, 0, f"{h}: {res.stdout}\n{res.stderr}")

        self.assertFalse((self.cfg("codex") / "agents" / "leo-cheap.toml").exists())
        self.assertFalse((self.cfg("cursor") / "agents" / "leo-standard.md").exists())
        self.assertFalse((self.cfg("opencode") / "leos-agent-routing.md").exists())
        self.assertFalse((self.cfg("opencode") / "skills" / "doctor").exists())

        # Purge orphaned state while keeping user handoffs, reviews, and watcher state.
        purged = self.cli("claude", "--cleanup-v12", "--purge-state")
        self.assertEqual(purged.returncode, 0, purged.stdout + purged.stderr)
        self.assertFalse((local / "routing.json").exists())
        self.assertFalse((local / "dispatch.jsonl").exists())
        self.assertFalse((local / "bin" / "statusline").exists())
        self.assertTrue((local / "handoffs" / "keep.md").is_file())
        self.assertTrue((local / "review-watcher.json").is_file())
        self.assertTrue((local / "reviews" / "keep.json").is_file())

        clean = self.cli("codex", "--cleanup-v12", "--check")
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)

    def test_seeded_v12_codex_fixture_cleans_owned_and_keeps_edited(self):
        release = Path(__file__).resolve().parent / "fixtures" / "installs" / "codex-12.2026100906.0"
        shutil.rmtree(self.cfg("codex"))
        shutil.copytree(release / "codex", self.cfg("codex"))
        local = self.home / ".leos-agent-local"
        shutil.copytree(release / "leos-agent-local", local)
        backup = local / "install-backups" / "codex.json"
        backup.write_text(backup.read_text(encoding="utf-8").replace("{home}", str(self.home)), encoding="utf-8")

        mine = self.cfg("codex") / "agents" / "my-helper.toml"
        mine.write_text('name = "my-helper"\n', encoding="utf-8")
        edited = self.cfg("codex") / "agents" / "leo-cheap.toml"
        edited.write_text(edited.read_text(encoding="utf-8") + "\n# user edit\n", encoding="utf-8")

        res = self.cli("codex", "--cleanup-v12")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(mine.is_file())
        self.assertTrue(edited.is_file())
        self.assertFalse((self.cfg("codex") / "agents" / "leo-standard.toml").exists())

    def test_non_opencode_without_cleanup_flag_is_refused(self):
        res = self.cli("claude")
        self.assertEqual(res.returncode, 2)


if __name__ == "__main__":
    unittest.main()
