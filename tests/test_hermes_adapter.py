import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


class HermesAdapter(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("hermes_adapter_test", ROOT / "__init__.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"LEOS_AGENT_LOCAL_PATH": self.tmp.name, "LEOS_AGENT_PRICE_REFRESH": "off"})
        env.start(); self.addCleanup(env.stop)

    def test_registration_uses_native_skill_signature_and_one_section_without_guard_hooks(self):
        ctx = Mock()
        self.adapter.register(ctx)
        self.assertEqual(ctx.register_skill.call_count, len(list((ROOT / "skills").glob("*/SKILL.md"))))
        for call in ctx.register_skill.call_args_list:
            self.assertIsInstance(call.args[0], str)
            self.assertTrue(call.args[1].is_file())
            self.assertTrue(call.kwargs["description"])
        ctx.register_system_prompt_section.assert_called_once()
        hook_names = [c.args[0] for c in ctx.register_hook.call_args_list]
        self.assertEqual(hook_names, ["on_session_start"])
        text = self.adapter._payload_section({})
        self.assertIn("Hermes has no per-task model tiers", text)
        self.assertNotIn("The guard checks", text)
        self.assertLess(len(text), 4000)

    def test_skill_description_handles_crlf_and_yaml_block_scalars(self):
        skill = Path(self.tmp.name) / "demo" / "SKILL.md"
        skill.parent.mkdir()
        skill.write_bytes(b"---\r\nname: demo\r\ndescription: >-\r\n  First line\r\n  second line.\r\n---\r\nBody\r\n")
        self.assertEqual(self.adapter._skill_description(skill), "First line second line.")
        skill.write_bytes(b"---\r\nname: demo\r\ndescription: |\r\n  Line one\r\n  Line two\r\n---\r\nBody\r\n")
        self.assertEqual(self.adapter._skill_description(skill), "Line one\nLine two")

    def test_session_start_honors_both_price_refresh_opt_outs(self):
        for var in ("LEOS_AGENT_PRICE_REFRESH", "EVAL_LEOS_AGENT_PRICE_REFRESH"):
            with self.subTest(var=var), patch.dict(os.environ, {var: "off"}, clear=False), \
                    patch.object(self.adapter.subprocess, "Popen") as popen:
                if var == "EVAL_LEOS_AGENT_PRICE_REFRESH":
                    os.environ.pop("LEOS_AGENT_PRICE_REFRESH", None)
                self.adapter._on_session_start()
                popen.assert_not_called()

    def test_leo_install_preserves_positional_arguments(self):
        ctx = Mock()
        self.adapter.register(ctx)
        cmd = [c.args[1] for c in ctx.register_command.call_args_list if c.args[0] == "leo-install"][0]
        with patch.object(self.adapter, "_run_install", return_value="ok") as run_install:
            cmd('--force "/tmp/my path" --check')
        run_install.assert_called_once_with("--force", "/tmp/my path", "--check")
