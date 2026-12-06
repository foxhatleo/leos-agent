"""The diagnosis bundle is self-contained, internally consistent, and carries no prompt text.

The reader may not have this repository, so the archive must stand alone; the
JSON and its text rendering must come from one scan so the two never disagree
the way two runs a minute apart do; and a failing component is filed, not
fatal, because a bundle with one missing doctor file is still worth sending.
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import dispatch_log  # noqa: E402


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BundleCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"LEOS_AGENT_LOCAL_PATH": str(self.root / "data"),
                                           "LEOS_AGENT_PRICE_REFRESH": "off", "HOME": str(self.root / "home")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME", "PI_CODING_AGENT_DIR", "OPENCODE_CONFIG_DIR",
                     "OPENCODE_CONFIG", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "OPENCODE_DB"):
            os.environ.pop(name, None)
        self.bundle = load("usage_bundle_test", "usage_bundle.py")
        managed = mock.patch.object(self.bundle.usage_scan.settings_probe, "MANAGED_DIRS", (str(self.root / "managed"),))
        managed.start()
        self.addCleanup(managed.stop)
        (self.root / "work").mkdir()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(str(self.root / "work"))
        absent = {k: str(self.root / "absent" / k) for k in self.bundle.usage_scan.SOURCES}
        sources = mock.patch.dict(self.bundle.usage_scan.SOURCES, absent)
        sources.start()
        self.addCleanup(sources.stop)

    @staticmethod
    def fake_run(results):
        """A stand-in for the bundler's own run() seam, keyed by script basename or
        CLI name; unknown keys succeed. Stubbing the stdlib instead leaked into
        platform.platform(), which shells out via subprocess on macOS."""
        def run(argv, timeout=60):
            key = os.path.basename(str(argv[1])) if len(argv) > 1 and str(argv[1]).endswith(".py") else argv[0]
            default = (0, '{"ok": true}\n', "") if key.endswith(".py") else (0, "ok\n", "")
            return results.get(key, default)
        return run

    def build(self, *args, results=None):
        self.builds = getattr(self, "builds", 0) + 1
        out = self.root / ("bundle%d.zip" % self.builds)
        with mock.patch.object(self.bundle, "run", self.fake_run(results or {})), \
                mock.patch("sys.stdout", new=io.StringIO()) as printed, \
                mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(self.bundle.main(list(args) + ["--out", str(out)]), 0)
        self.assertIn(str(out), printed.getvalue())
        return zipfile.ZipFile(out)


class TestContents(BundleCase):
    def test_the_archive_stands_alone(self):
        names = set(self.build("--since", "7d").namelist())
        for expected in ("README.md", "usage-7d.json", "usage-7d.txt", "environment.txt", "plugin.json",
                         "sources.md", "routing-show.txt", "guard-report.txt", "model-prices.json",
                         "scanner/usage_scan.py", "scanner/accounting.py", "scanner/settings_probe.py",
                         "scanner/dispatch_log.py", "scanner/pricing.py"):
            self.assertIn(expected, names)
        for harness in self.bundle.routing.HARNESSES:
            self.assertIn("doctor-%s.json" % harness, names)
        self.assertFalse(any(n.endswith(".error.txt") for n in names))
        self.assertNotIn("dispatch.jsonl", " ".join(names))

    def test_json_and_text_come_from_the_same_run(self):
        archive = self.build("--since", "7d")
        report = json.loads(archive.read("usage-7d.json"))
        rendered = archive.read("usage-7d.txt").decode("utf-8")
        self.assertEqual(rendered, self.bundle.usage_scan.render(report) + "\n")

    def test_a_shorter_window_adds_the_seven_day_trend(self):
        archive = self.build("--since", "24h")
        names = archive.namelist()
        self.assertIn("usage-24h.json", names)
        self.assertIn("usage-7d.json", names)
        self.assertIn("trend context", archive.read("README.md").decode("utf-8"))
        # and the default window does not duplicate itself
        self.assertNotIn("trend context", self.build("--since", "7d").read("README.md").decode("utf-8"))

    def test_a_failed_component_is_filed_not_fatal(self):
        archive = self.build("--since", "7d", results={"doctor.py": (1, "", "doctor exploded\n")})
        names = archive.namelist()
        self.assertIn("doctor-claude.error.txt", names)
        self.assertNotIn("doctor-claude.json", names)
        self.assertIn("doctor exploded", archive.read("doctor-claude.error.txt").decode("utf-8"))
        self.assertIn("Components that failed", archive.read("README.md").decode("utf-8"))

    def test_a_not_current_installation_is_a_finding_not_a_failure(self):
        """doctor exits 1 when an installation is not current and still prints its
        report. Filing that as an error hid exactly the harnesses worth reading."""
        report = json.dumps({"harness": "x", "installation_current": False})
        archive = self.build("--since", "7d", results={"doctor.py": (1, report, "6 target(s) out of date\n")})
        names = archive.namelist()
        self.assertEqual(archive.read("doctor-claude.json").decode("utf-8"), report)
        self.assertIn("exit 1", archive.read("doctor-claude.exit.txt").decode("utf-8"))
        self.assertIn("out of date", archive.read("doctor-claude.exit.txt").decode("utf-8"))
        self.assertNotIn("doctor-claude.error.txt", names)
        self.assertNotIn("Components that failed", archive.read("README.md").decode("utf-8"))

    def test_environment_records_missing_clis_instead_of_failing(self):
        archive = self.build("--since", "7d", results={"claude": (127, "", "claude: not found on PATH")})
        env = archive.read("environment.txt").decode("utf-8")
        self.assertIn("claude_cli=claude: not found on PATH", env)
        self.assertIn("plugin_version=", env)
        self.assertIn("scan_window=--since 7d", env)

    def test_environment_survives_a_platform_module_failure(self):
        """The line that describes the machine must not be the line that kills the
        bundle. macOS's platform.platform() shells out and can fail."""
        with mock.patch.object(self.bundle.platform, "platform", side_effect=AttributeError("decode")):
            archive = self.build("--since", "7d")
        env = archive.read("environment.txt").decode("utf-8")
        self.assertIn("os=", env)
        self.assertIn("platform.platform failed: AttributeError", env)
        self.assertIn("generated_at_utc=", env)

    def test_the_readme_headline_matches_the_json(self):
        archive = self.build("--since", "7d")
        readme = archive.read("README.md").decode("utf-8")
        report = json.loads(archive.read("usage-7d.json"))
        for name, data in report["harnesses"].items():
            if data.get("status") not in ("ok", "partial"):
                self.assertIn("- %s: %s" % (name, data["status"]), readme)

    def test_headline_handles_none_sessions_from_ccusage(self):
        text = self.bundle.headline({"harnesses": {
            "hermes": {"status": "ok", "source": "ccusage", "sessions": None,
                       "main": {"requests": 2}, "subagent": {"requests": 0}, "reference_cost": {}},
        }})
        self.assertIn("hermes: ccusage, 2 main + 0 subagent request(s)", text)


class TestArguments(BundleCase):
    def run_main(self, *args):
        with mock.patch.object(self.bundle, "run", self.fake_run({})), \
                mock.patch.object(self.bundle, "build", side_effect=AssertionError("scanned")) as built, \
                mock.patch("sys.stdout", new=io.StringIO()), mock.patch("sys.stderr", new=io.StringIO()):
            try:
                self.bundle.main(list(args))
            except SystemExit as exc:
                return exc.code, built
            except AssertionError:
                return "scanned", built
        return 0, built

    def test_bad_since_existing_out_and_missing_parent_fail_before_any_scan(self):
        existing = self.root / "there.zip"
        existing.write_text("keep")
        for args in (("--since", "soon", "--out", str(self.root / "a.zip")),
                     ("--out", str(existing)),
                     ("--out", str(self.root / "no" / "such" / "a.zip"))):
            with self.subTest(args=args):
                code, built = self.run_main(*args)
                self.assertNotIn(code, (0, "scanned"))
                built.assert_not_called()
        self.assertEqual(existing.read_text(), "keep")

    def test_since_case_is_normalized_in_member_names(self):
        archive = self.build("--since", "24H")
        names = archive.namelist()
        self.assertIn("usage-24h.json", names)
        self.assertFalse(any("24H" in n for n in names))

    def test_a_relative_out_is_written_where_it_was_resolved(self):
        with mock.patch.object(self.bundle, "run", self.fake_run({})), \
                mock.patch("sys.stdout", new=io.StringIO()) as printed, mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(self.bundle.main(["--out", "rel.zip"]), 0)
        self.assertTrue(os.path.isabs(printed.getvalue().strip()))
        self.assertTrue((self.root / "work" / "rel.zip").is_file())


class TestFidelity(BundleCase):
    def transcript(self, model, input_tokens):
        projects = self.root / "projects" / "-p"
        projects.mkdir(parents=True, exist_ok=True)
        (projects / "sess.jsonl").write_text(json.dumps({
            "type": "assistant", "requestId": "r1", "sessionId": "s1",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "message": {"id": "m1", "model": model,
                        "usage": {"input_tokens": input_tokens, "cache_read_input_tokens": 0,
                                  "cache_creation_input_tokens": 0, "output_tokens": 0},
                        "content": []}}) + "\n")
        return str(self.root / "projects")

    def test_the_archived_catalog_is_the_one_that_priced_the_report(self):
        """pricing.load() prefers a refreshed local cache over the bundled snapshot.
        Archiving the snapshot regardless meant a bundle could not reproduce its
        own costs. Plant a cache with a sentinel rate; the archive must carry it
        and recompute to the number the report shows."""
        bundled = json.loads((ROOT / "payload" / "model-prices.json").read_text(encoding="utf-8"))
        cache = json.loads(json.dumps(bundled))
        entry = next(m for m in cache["models"] if m["id"] == "anthropic/claude-sonnet-5")
        entry["pricing"]["prompt"] = "0.0000001"
        entry["pricing"].pop("overrides", None)
        cache_path = self.bundle.pricing.cache_path()
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache), encoding="utf-8")
        with mock.patch.dict(self.bundle.usage_scan.SOURCES, {"claude": self.transcript("claude-sonnet-5", 1000)}):
            archive = self.build("--since", "7d")
        archived = json.loads(archive.read("model-prices.json"))
        report = json.loads(archive.read("usage-7d.json"))
        archived_entry = next(m for m in archived["models"] if m["id"] == "anthropic/claude-sonnet-5")
        bundled_entry = next(m for m in bundled["models"] if m["id"] == "anthropic/claude-sonnet-5")
        self.assertEqual(archived_entry["pricing"]["prompt"], "0.0000001")
        self.assertNotEqual(archived_entry["pricing"]["prompt"], bundled_entry["pricing"]["prompt"])
        cost = report["harnesses"]["claude"]["reference_cost"]["claude-sonnet-5"]
        usage = report["harnesses"]["claude"]["model_usage"]["claude-sonnet-5"]
        recomputed = self.bundle.usage_scan.reference_cost("claude-sonnet-5", usage, archived)
        self.assertAlmostEqual(cost["minimum_usd"], recomputed["minimum_usd"])
        self.assertAlmostEqual(cost["minimum_usd"], 1000 * 0.0000001)

    def test_an_unreadable_guard_log_still_yields_an_archive(self):
        """dispatch_log.read() used to sys.exit on I/O trouble, which no Exception
        handler sees: a guard-log path that is a directory produced no archive at
        all. The scan now reports it, the bundle files it, and the rest is written."""
        os.makedirs(dispatch_log.path())
        archive = self.build("--since", "7d")
        names = archive.namelist()
        self.assertIn("usage-7d.json", names)
        self.assertIn("guard-report.error.txt", names)
        report = json.loads(archive.read("usage-7d.json"))
        self.assertIn("error", report["guard"])
        readme = archive.read("README.md").decode("utf-8")
        self.assertIn("Components that failed", readme)
        self.assertIn("guard-report", readme)


class TestPrivacy(BundleCase):
    def test_no_prompt_text_reaches_the_archive(self):
        """The bundle is for someone else's eyes. A brief, a transcript line, or a
        logged prompt head must not survive into any member."""
        secret = "BUNDLE_SECRET_MARKER"
        projects = self.root / "projects" / "-p"
        projects.mkdir(parents=True)
        (projects / "sess.jsonl").write_text(json.dumps({
            "type": "assistant", "requestId": "r1", "sessionId": "s1",
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "message": {"id": "m1", "model": "claude-opus-5",
                        "usage": {"input_tokens": 5, "cache_read_input_tokens": 0,
                                  "cache_creation_input_tokens": 0, "output_tokens": 1},
                        "content": [{"type": "tool_use", "name": "Agent",
                                     "input": {"subagent_type": "leo-standard", "prompt": "do " + secret}}]}}) + "\n")
        dispatch_log.append({"v": 2, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "harness": "claude",
                             "decision": "allow", "agent": "leo-standard", "prompt_text": secret})
        with mock.patch.dict(self.bundle.usage_scan.SOURCES, {"claude": str(self.root / "projects")}):
            archive = self.build("--since", "7d")
        for name in archive.namelist():
            self.assertNotIn(secret.encode("utf-8"), archive.read(name), name)
        # The scan still saw the dispatch: privacy came from what is emitted, not from scanning less.
        report = json.loads(archive.read("usage-7d.json"))
        self.assertEqual(report["routing"]["dispatches"], 1)


if __name__ == "__main__":
    unittest.main()
