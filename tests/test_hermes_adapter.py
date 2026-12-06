import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class HermesAdapter(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("hermes_adapter_test", ROOT / "__init__.py")
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_registration_registers_all_portable_skills_with_descriptions_and_no_hooks(self):
        ctx = Mock()
        self.adapter.register(ctx)
        expected = sorted((ROOT / "skills").glob("*/SKILL.md"))
        self.assertEqual(ctx.register_skill.call_count, len(expected))
        for call in ctx.register_skill.call_args_list:
            self.assertIsInstance(call.args[0], str)
            self.assertTrue(call.args[0].startswith("leo-"))
            self.assertTrue(call.args[1].is_file())
            with self.subTest(skill=call.args[0]):
                self.assertTrue(call.kwargs["description"])
        ctx.register_hook.assert_not_called()
        ctx.register_system_prompt_section.assert_not_called()

    def test_skill_description_handles_crlf_and_yaml_block_scalars(self):
        skill = Path(self.tmp.name) / "demo" / "SKILL.md"
        skill.parent.mkdir()
        skill.write_bytes(b"---\r\nname: demo\r\ndescription: >-\r\n  First line\r\n  second line.\r\n---\r\nBody\r\n")
        self.assertEqual(self.adapter._skill_description(skill), "First line second line.")
        skill.write_bytes(b"---\r\nname: demo\r\ndescription: |\r\n  Line one\r\n  Line two\r\n---\r\nBody\r\n")
        self.assertEqual(self.adapter._skill_description(skill), "Line one\nLine two")

    def test_leo_install_preserves_positional_arguments(self):
        ctx = Mock()
        self.adapter.register(ctx)
        cmd = [c.args[1] for c in ctx.register_command.call_args_list if c.args[0] == "leo-install"][0]
        with patch.object(self.adapter, "_run_install", return_value="ok") as run_install:
            cmd('--cleanup-v12 --force-path "/tmp/my path" --check')
        run_install.assert_called_once_with("--cleanup-v12", "--force-path", "/tmp/my path", "--check")


if __name__ == "__main__":
    unittest.main()
