"""Behavioral tests for the opt-in cross-model review lens.

The peer CLIs are stand-in executables that reproduce what the real ones do
at this boundary (checked against their sources and docs): `codex login
status` exits 0 when logged in; `codex exec` reads the prompt from stdin for
`-`, prints a config summary with `model:` and `provider:` lines on stderr,
and writes its last message to the `-o` file; `claude auth status --json`
prints loggedIn/authMethod and exits 0 when logged in; `claude -p
--output-format json` prints one result object with `result`, `is_error`,
`total_cost_usd` and `modelUsage` keyed by the serving model.
"""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
spec = importlib.util.spec_from_file_location("review_peer_test", ROOT / "scripts" / "review_peer.py")
peer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(peer)

from test_ghreview import FakeGitHub, text_file  # noqa: E402

FAKE_CLI = r'''#!%(python)s
import json, os, sys, time
from pathlib import Path
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
cfg_path = Path(%(cfg_path)r)
cfg = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
prompt = sys.stdin.read() if (args[:1] == ["exec"] or "-p" in args) else ""
with open(%(log_path)r, "a") as fh:
    fh.write(json.dumps({"cli": name, "args": args, "stdin": prompt, "cwd": os.getcwd(),
                         "cwd_entries": os.listdir("."), "env": dict(os.environ)}) + "\n")
ok = cfg.get("FAKE_PEER_AUTH", "1") == "1"
reply = cfg.get("FAKE_PEER_REPLY", '{"status": "done", "findings": [], "gaps": []}')
model = cfg.get("FAKE_PEER_MODEL", "gpt-x" if name == "codex" else "claude-x")
if name == "codex" and args[:2] == ["login", "status"]:
    sys.stderr.write("Logged in using ChatGPT\n" if ok else "Not logged in\n")
    sys.exit(0 if ok else 1)
if name == "codex" and args[:1] == ["exec"]:
    time.sleep(float(cfg.get("FAKE_PEER_SLEEP", "0")))
    sys.stderr.write("OpenAI Codex v0.0.0\n--------\nworkdir: %%s\nmodel: %%s\nprovider: openai\n"
                     "approval: never\nsandbox: read-only\n--------\nuser\n%%s\n" %% (os.getcwd(), model, prompt[:40]))
    with open(args[args.index("-o") + 1], "w") as fh:
        fh.write(reply)
    print(reply)
    sys.exit(0)
if name == "claude" and args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": ok, "authMethod": "claude.ai" if ok else "none", "apiProvider": "firstParty"}))
    sys.exit(0 if ok else 1)
if name == "claude" and "-p" in args:
    time.sleep(float(cfg.get("FAKE_PEER_SLEEP", "0")))
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": reply,
                      "total_cost_usd": 0.12, "modelUsage": {model: {"inputTokens": 10, "outputTokens": 99}}}))
    sys.exit(0)
sys.exit(64)
'''

SHA = "1" * 40
FILES = [text_file("src/a.py", "@@ -1,1 +1,2 @@\n ctx\n+risky()"),
         text_file("package-lock.json", "@@ -1 +1 @@\n-x\n+y")]


class PeerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.jsonl"
        sandbox = {key: str(self.tmp / key.lower()) for key in (
            "HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME", "PI_CODING_AGENT_DIR",
            "OPENCODE_CONFIG_DIR", "XDG_CONFIG_HOME", "LEOS_AGENT_LOCAL_PATH")}
        sandbox["OPENCODE_CONFIG"] = str(self.tmp / "opencode.json")
        patcher = mock.patch.dict(os.environ, sandbox)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.github = FakeGitHub(SHA, FILES)
        gh = mock.patch.object(subprocess, "run", self.github.run)
        gh.start()
        self.addCleanup(gh.stop)

    def install(self, *names):
        for name in names:
            path = self.bin / name
            path.write_text(FAKE_CLI % {"python": sys.executable,
                                        "cfg_path": str(self.tmp / "fake_cfg.json"),
                                        "log_path": str(self.log)})
            path.chmod(0o755)

    def env(self, host, **extra):
        env = {"PATH": str(self.bin), "HOME": os.environ["HOME"]}
        if host == "claude":
            env["CLAUDECODE"] = "1"
        elif host == "codex":
            env["CODEX_THREAD_ID"] = "thread"
        fake_cfg = {}
        for k, v in extra.items():
            if k.startswith("FAKE_PEER_"):
                fake_cfg[k] = v
            else:
                env[k] = v
        (self.tmp / "fake_cfg.json").write_text(json.dumps(fake_cfg))
        return env

    def which(self, name):
        return shutil.which(name, path=str(self.bin))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def run_peer(self, host, target=None, user_enabled=True, context=None, **extra):
        out = self.tmp / "peer.json"
        args = types.SimpleNamespace(repo="owner/repo", pr=1, commit=SHA, out=str(out), target=target,
                                     context=context, user_enabled=user_enabled)
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            peer.cmd_run(args, env=self.env(host, **extra), which=self.which)
        return json.loads(out.read_text()), stderr.getvalue()


class TestOptIn(PeerCase):
    def test_nothing_is_sent_or_even_probed_unless_the_user_enabled_it(self):
        self.install("codex", "claude")
        artifact, _ = self.run_peer("claude", user_enabled=False)
        self.assertEqual(artifact["status"], "skipped")
        self.assertIn("disabled", artifact["reason"])
        self.assertEqual(self.calls(), [])

    def test_the_machine_setting_enables_it_and_says_what_leaves(self):
        self.install("codex")
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            peer.main(["config", "--enable"])
        self.assertIn("sends the pinned PR diff", stderr.getvalue())
        artifact, _ = self.run_peer("claude", user_enabled=False)
        self.assertEqual((artifact["status"], artifact["enabled_by"]), ("done", "machine setting"))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            peer.main(["config", "--disable"])
        self.assertEqual(self.run_peer("claude", user_enabled=False)[0]["status"], "skipped")


class TestRouteSelection(PeerCase):
    def test_a_missing_cli_or_a_missing_login_is_a_skip(self):
        artifact, _ = self.run_peer("claude")
        self.assertIn("not installed", artifact["reason"])
        self.install("codex")
        artifact, _ = self.run_peer("claude", FAKE_PEER_AUTH="0")
        self.assertIn("no login", artifact["reason"])
        self.assertFalse(any(c["args"][:1] == ["exec"] for c in self.calls()))

    def test_the_hosts_own_family_is_never_the_peer(self):
        self.install("codex", "claude")
        artifact, _ = self.run_peer("claude", target="claude")
        self.assertEqual(artifact["status"], "skipped")
        self.assertIn("own model family", artifact["reason"])

    def test_an_unattested_host_needs_a_named_target_and_never_verifies_independence(self):
        self.install("codex")
        self.assertIn("unattested", self.run_peer(None)[0]["reason"])
        artifact, _ = self.run_peer(None, target="codex")
        self.assertEqual(artifact["status"], "done")
        self.assertFalse(artifact["independence_verified"])

    def test_a_peer_whose_cli_reports_the_hosts_family_is_not_independent(self):
        self.install("codex")
        artifact, _ = self.run_peer("claude", FAKE_PEER_MODEL="claude-x-via-proxy")
        self.assertEqual(artifact["status"], "done")
        self.assertFalse(artifact["independence_verified"])


class TestCodexRoute(PeerCase):
    REPLY = json.dumps({"status": "done", "gaps": ["runtime config unknown"], "findings": [
        {"path": "src/a.py", "line": 2, "side": "RIGHT", "severity": "major", "confidence": 85,
         "note": "risky() raises on empty input"},
        {"path": "elsewhere.py", "line": 1, "note": "a path that was never sent"},
        {"path": "src/a.py", "line": "2", "note": "line is not a number"}]})

    def test_a_claude_host_sends_the_pinned_patches_to_a_read_only_codex(self):
        self.install("codex")
        artifact, stderr = self.run_peer("claude", FAKE_PEER_REPLY=self.REPLY)
        call = next(c for c in self.calls() if c["args"][:1] == ["exec"])
        args = call["args"]
        for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        # A read-only sandbox still lets a command read any local file, so the
        # tools that could are switched off; web search too.
        disabled = {args[i + 1] for i, a in enumerate(args) if a == "--disable"}
        self.assertTrue({"shell_tool", "unified_exec", "view_image", "multi_agent"} <= disabled, disabled)
        self.assertIn('web_search="disabled"', [args[i + 1] for i, a in enumerate(args) if a == "-c"])
        self.assertEqual(args[-1], "-")
        self.assertEqual(call["cwd_entries"], [])
        self.assertFalse(os.path.exists(call["cwd"]))  # removed after the run
        self.assertIn("+risky()", call["stdin"])
        self.assertNotIn("package-lock.json", call["stdin"])
        self.assertEqual((artifact["status"], artifact["model_actual"], artifact["provider"]),
                         ("done", "gpt-x", "openai"))
        self.assertTrue(artifact["independence_verified"])
        self.assertFalse(artifact["counts_as_coverage"])
        self.assertEqual([f["note"] for f in artifact["findings"]], ["risky() raises on empty input"])
        self.assertEqual(artifact["dropped"], 2)
        self.assertEqual(artifact["sent_paths"], ["src/a.py"])
        self.assertIn("sending %d bytes of Owner/Repo#1" % artifact["bytes_sent"], stderr)

    def test_the_untrusted_block_is_fenced_with_a_fresh_marker(self):
        self.install("codex")
        self.run_peer("claude")
        self.run_peer("claude")
        fences = []
        for call in (c for c in self.calls() if c["args"][:1] == ["exec"]):
            marker = next(line for line in call["stdin"].splitlines() if line.startswith("<<UNTRUSTED-"))
            self.assertEqual(call["stdin"].count(marker), 3)  # named once in the rules, then open and close
            fences.append(marker)
        self.assertNotEqual(fences[0], fences[1])

    def test_patches_over_the_input_cap_are_listed_as_not_sent(self):
        self.install("codex")
        self.github.files = [text_file("big.py", "@@ -1 +1,2 @@\n x\n+" + "y" * 500),
                             text_file("small.py", "@@ -1 +1 @@\n-a\n+b")]
        from state import atomic_write, state_file
        atomic_write(state_file("review-peer"), {"max_input_bytes": 200})
        artifact, _ = self.run_peer("claude")
        self.assertEqual(artifact["sent_paths"], ["small.py"])
        self.assertEqual(artifact["not_sent"], [{"path": "big.py", "reason": "over the input cap"}])

    def test_a_reply_that_is_not_the_requested_json_is_a_failure(self):
        self.install("codex")
        artifact, _ = self.run_peer("claude", FAKE_PEER_REPLY="I looked and it seems fine.")
        self.assertEqual(artifact["status"], "failed")
        self.assertEqual(artifact["findings"], [])

    def test_a_peer_that_overruns_its_time_limit_is_stopped(self):
        self.install("codex")
        from state import atomic_write, state_file
        atomic_write(state_file("review-peer"), {"timeout": 1})
        started = time.time()
        artifact, _ = self.run_peer("claude", FAKE_PEER_SLEEP="30")
        self.assertLess(time.time() - started, 15)
        self.assertEqual(artifact["status"], "failed")
        self.assertIn("timed out", artifact["reason"])


class TestClaudeRoute(PeerCase):
    def test_a_codex_host_uses_claude_without_tools_and_with_a_spending_cap(self):
        self.install("claude")
        reply = json.dumps({"status": "done", "findings": [
            {"path": "src/a.py", "line": 2, "severity": "blocking", "confidence": 95, "note": "crash"}]})
        artifact, _ = self.run_peer("codex", FAKE_PEER_REPLY=reply)
        args = next(c for c in self.calls() if "-p" in c["args"])["args"]
        self.assertEqual(args[args.index("--tools") + 1], "")
        for flag in ("--safe-mode", "--no-session-persistence"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--output-format") + 1], "json")
        self.assertEqual(args[args.index("--max-budget-usd") + 1], "2.00")
        self.assertEqual((artifact["model_actual"], artifact["cost_usd"]), ("claude-x", 0.12))
        self.assertTrue(artifact["independence_verified"])
        self.assertEqual(artifact["findings"][0]["severity"], "blocking")


class TestOutPath(PeerCase):
    def run_main(self, out):
        argv = ["run", "-R", "owner/repo", "-n", "1", "--commit", SHA, "--out", out, "--user-enabled"]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                peer.main(argv)
        return raised.exception.code

    def test_a_relative_out_is_refused_before_any_subprocess(self):
        with mock.patch.object(subprocess, "run") as run, mock.patch.object(subprocess, "Popen") as popen:
            self.assertEqual(self.run_main("peer.json"), 2)
        run.assert_not_called()
        popen.assert_not_called()
        self.assertEqual(self.calls(), [])

    def test_an_out_inside_the_repository_or_without_a_parent_is_refused(self):
        self.install("codex")
        repo = self.tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        (repo / "sub").mkdir()
        old = os.getcwd()
        os.chdir(str(repo))
        self.addCleanup(os.chdir, old)
        self.assertEqual(self.run_main(str(repo / "sub" / "peer.json")), 2)
        self.assertEqual(self.run_main(str(self.tmp / "missing" / "peer.json")), 2)
        self.assertEqual(self.calls(), [])
        self.assertFalse((repo / "sub" / "peer.json").exists())


def alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True


class TestProcessGroup(PeerCase):
    def overrun(self, script, grace):
        pidfile = self.tmp / "grandchild.pid"
        argv = ["/bin/sh", "-c", script % str(pidfile)]
        with mock.patch.object(peer, "KILL_GRACE", grace):
            with self.assertRaises(TimeoutError):
                peer.invoke(argv, "", str(self.tmp), 1, dict(os.environ))
        pid = int(pidfile.read_text())
        deadline = time.time() + 5
        while alive(pid) and time.time() < deadline:
            time.sleep(0.05)
        self.addCleanup(lambda: alive(pid) and os.kill(pid, 9))
        return pid

    def test_a_timeout_kills_the_peers_grandchildren(self):
        pid = self.overrun("sleep 60 & echo $! > %s; wait", 5)
        self.assertFalse(alive(pid))

    def test_a_peer_that_ignores_sigterm_is_killed_after_the_grace(self):
        pid = self.overrun("trap '' TERM; (trap '' TERM; exec sleep 60) & echo $! > %s; wait", 1)
        self.assertFalse(alive(pid))

    def test_a_descendant_left_behind_by_an_exiting_peer_is_killed(self):
        # The peer itself exits on SIGTERM; its child ignores SIGTERM and has
        # closed its pipes, so communicate() returns while it still runs.
        pid = self.overrun("(trap '' TERM; exec sleep 60 </dev/null >/dev/null 2>&1) & echo $! > %s; wait", 1)
        self.assertFalse(alive(pid))


class TestDetect(PeerCase):
    def test_detect_reports_the_route_without_sending_anything(self):
        self.install("codex")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            peer.cmd_detect(types.SimpleNamespace(target=None, user_enabled=True),
                            env=self.env("claude", CODEX_SANDBOX_NETWORK_DISABLED="1"), which=self.which)
        decision = json.loads(out.getvalue())
        self.assertEqual((decision["status"], decision["target"], decision["host_family"]),
                         ("ready", "codex", "claude"))
        self.assertIn("escalation", decision["note"])
        self.assertEqual([c["args"] for c in self.calls()], [["login", "status"]])


class TestSecurityHardening(PeerCase):
    def scratch_dir(self):
        d = Path(os.environ["LEOS_AGENT_LOCAL_PATH"]) / "reviews" / "scratch"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def test_context_accepts_regular_file_in_scratch_and_strips_unsafe_chars(self):
        self.install("codex")
        ctx = self.scratch_dir() / "req.txt"
        ctx.write_text("line1\x1b[31m\u202e\x00\nline2\t" + ("a" * 9000))
        artifact, _ = self.run_peer("claude", context=str(ctx))
        self.assertEqual(artifact["status"], "done")
        stdin = next(c for c in self.calls() if c["args"][:1] == ["exec"])["stdin"]
        self.assertIn("line1\nline2\t", stdin)
        self.assertNotIn("\x1b", stdin)
        self.assertNotIn("\u202e", stdin)
        self.assertNotIn("\x00", stdin)

    def test_context_refuses_files_and_symlinks_outside_scratch(self):
        self.install("codex")
        outside = self.tmp / "secret.txt"
        outside.write_text("secret")
        with self.assertRaisesRegex(ValueError, "scratch"):
            self.run_peer("claude", context=str(outside))
        symlink = self.scratch_dir() / "link.txt"
        symlink.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "scratch"):
            self.run_peer("claude", context=str(symlink))
        with self.assertRaisesRegex(ValueError, "scratch"):
            self.run_peer("claude", context=str(self.scratch_dir()))

    def test_private_and_internal_repos_fail_closed_unless_owner_allowed(self):
        self.install("codex")
        for vis in ("private", "internal", "unexpected", None):
            self.github.visibility = vis
            artifact, _ = self.run_peer("claude")
            self.assertEqual(artifact["status"], "skipped", vis)
            self.assertIn("allowed_owners", artifact["reason"])
        # API error during visibility check also fails closed
        self.github.visibility = "public"
        self.github.failures.append((lambda args: args == ["api", "repos/Owner/Repo"], "HTTP 403\n"))
        artifact, _ = self.run_peer("claude")
        self.assertEqual(artifact["status"], "skipped")
        # Owner in allowed_owners (case-insensitive) permits private repo
        from state import atomic_write, state_file
        self.github.visibility = "private"
        atomic_write(state_file("review-peer"), {"enabled": True, "allowed_owners": ["OWNER"]})
        artifact, _ = self.run_peer("claude", user_enabled=False)
        self.assertEqual(artifact["status"], "done")

    def test_config_refuses_allowed_owners_and_invalid_budget_or_timeout(self):
        from state import atomic_write, state_file
        atomic_write(state_file("review-peer"), {"allowed_owners": ["keep-me"]})
        for argv in (["config", "--allowed-owners", "evil"],
                     ["config", "--max-budget-usd", "0"],
                     ["config", "--max-budget-usd", "-1"],
                     ["config", "--max-budget-usd", "nan"],
                     ["config", "--max-budget-usd", "inf"],
                     ["config", "--timeout", "0"],
                     ["config", "--timeout", "-5"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                peer.main(argv)
            self.assertEqual(ctx.exception.code, 2, argv)
        with contextlib.redirect_stdout(io.StringIO()):
            peer.main(["config", "--enable"])
        self.assertEqual(peer.load_settings()["allowed_owners"], ["keep-me"])
        # Hand-edited bool timeout/budget in settings is also rejected on run
        self.install("codex")
        atomic_write(state_file("review-peer"), {"timeout": True})
        with self.assertRaisesRegex(ValueError, "timeout"):
            self.run_peer("claude")

    def test_diff_and_peer_output_strip_control_bidi_and_ansi_chars(self):
        self.install("codex")
        self.github.files = [text_file("src/\x1b[31ma\u202e.py", "@@ -1 +1,2 @@\n ctx\n+\x1b[2Jbad\u202e")]
        reply = json.dumps({
            "status": "done",
            "gaps": ["gap\x1b[31m\u202e\nnext"],
            "findings": [
                {"path": "src/\x1b[31ma\u202e.py", "line": 2, "severity": "major",
                 "note": "fail\x1b[31m\u202e\x00here", "fix": "fix\x1b[0m\u2066it"},
                {"path": "src/\x1b[31ma\u202e.py", "line": 2, "note": "\x1b[31m\u202e"},
            ],
        })
        artifact, _ = self.run_peer("claude", FAKE_PEER_REPLY=reply)
        stdin = next(c for c in self.calls() if c["args"][:1] == ["exec"])["stdin"]
        self.assertNotIn("\x1b", stdin)
        self.assertNotIn("\u202e", stdin)
        self.assertEqual(len(artifact["findings"]), 1)
        self.assertEqual(artifact["findings"][0]["note"], "failhere")
        self.assertEqual(artifact["findings"][0]["fix"], "fixit")
        self.assertEqual(artifact["gaps"], ["gap next"])
        self.assertEqual(artifact["dropped"], 1)

    def test_codex_exec_receives_minimal_sanitized_env(self):
        self.install("codex")
        artifact, _ = self.run_peer(
            "claude",
            CODEX_HOME="/tmp/codex",
            OPENAI_API_KEY="sk-openai",
            LANG="en_US.UTF-8",
            LC_ALL="C.UTF-8",
            GH_TOKEN="ghp_secret",
            GITHUB_TOKEN="ghs_secret",
            AWS_SECRET_ACCESS_KEY="aws_secret",
            ANTHROPIC_API_KEY="sk-ant",
        )
        self.assertEqual(artifact["status"], "done")
        child_env = next(c for c in self.calls() if c["args"][:1] == ["exec"])["env"]
        for kept in ("PATH", "HOME", "CODEX_HOME", "OPENAI_API_KEY", "LANG", "LC_ALL"):
            self.assertIn(kept, child_env)
        for stripped in ("GH_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "ANTHROPIC_API_KEY"):
            self.assertNotIn(stripped, child_env)

    def test_bare_relative_out_filename_does_not_crash(self):
        self.install("codex")
        old_cwd = os.getcwd()
        os.chdir(str(self.tmp))
        try:
            args = types.SimpleNamespace(repo="owner/repo", pr=1, commit=SHA, out="bare-peer.json",
                                         target=None, context=None, user_enabled=True)
            with self.assertRaises(ValueError):
                peer.cmd_run(args, env=self.env("claude"), which=self.which)
            self.assertFalse((self.tmp / "bare-peer.json").exists())
        finally:
            os.chdir(old_cwd)

    def test_malformed_peer_findings_and_gaps_do_not_crash(self):
        findings, gaps, dropped = peer.clean_findings({
            "findings": [{"path": ["not-a-str"], "line": 1, "note": "bad"}, "str-item"],
            "gaps": 123,
        }, {"a.py"})
        self.assertEqual((findings, gaps, dropped), ([], [], 2))
        findings2, gaps2, dropped2 = peer.clean_findings({"findings": 42, "gaps": [None, "ok"]}, {"a.py"})
        self.assertEqual((findings2, gaps2, dropped2), ([], ["ok"], 0))

    def test_claude_peer_env_keeps_oauth_bedrock_vertex_and_proxy_vars(self):
        child = peer.peer_env({
            "PATH": "/usr/bin",
            "CLAUDE_CODE_OAUTH_TOKEN": "tok",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "AWS_REGION": "us-west-2",
            "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/creds.json",
            "XDG_CONFIG_HOME": "/tmp/xdg",
            "ALL_PROXY": "socks5://127.0.0.1:1080",
            "OPENAI_API_KEY": "sk-openai",
            "GH_TOKEN": "ghp_secret",
        }, "claude")
        for kept in ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "AWS_REGION",
                     "GOOGLE_APPLICATION_CREDENTIALS", "XDG_CONFIG_HOME", "ALL_PROXY"):
            self.assertIn(kept, child)
        self.assertNotIn("OPENAI_API_KEY", child)
        self.assertNotIn("GH_TOKEN", child)


if __name__ == "__main__":
    unittest.main()
