import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import opencode_skills
import opencode_skills_render


class OpenCodeSkills(unittest.TestCase):
    """What OpenCode 2 registers matches what OpenCode 1 copies to disk."""

    def test_each_skill_matches_opencode_payload(self):
        skills = {s["id"]: s for s in opencode_skills.skills()}
        self.assertEqual(sorted(skills), sorted(opencode_skills_render.OPENCODE_SKILLS))
        for skill_id, info in skills.items():
            with self.subTest(skill=skill_id):
                src = Path(info["path"])
                self.assertTrue(src.is_file())
                self.assertEqual(src.parent.name, skill_id)
                copy = opencode_skills_render.opencode_payload(src, ROOT)
                frontmatter, body = re.match(r"---\n(.*?)\n---\n?(.*)", copy, re.DOTALL).groups()
                self.assertEqual(info["content"], body)
                self.assertNotIn(opencode_skills_render.PLUGIN_ROOT_TOKEN, info["content"])
                self.assertIn(f"name: {info['name']}", frontmatter)
                self.assertTrue(info["description"])
                user_invoked = "disable-model-invocation: true" in frontmatter
                self.assertEqual(info.get("autoinvoke", True), not user_invoked)

    def test_the_script_prints_the_list_as_json(self):
        out = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "opencode_skills.py")],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), opencode_skills.skills())

    def test_handles_crlf_block_scalar_descriptions_and_per_skill_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp)
            for name in opencode_skills_render.OPENCODE_SKILLS:
                d = fake / "skills" / name
                d.mkdir(parents=True)
                if name == "review-usage":
                    (d / "SKILL.md").write_bytes(
                        b"---\r\nname: review-usage\r\ndescription: >-\r\n  First line\r\n  second line.\r\n---\r\nBody\r\n"
                    )
                elif name == "handoff":
                    (d / "SKILL.md").write_text("no frontmatter here\n", encoding="utf-8")
                else:
                    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: ok\n---\nBody\n", encoding="utf-8")
            loaded = {s["id"]: s for s in opencode_skills.skills(fake)}
            self.assertEqual(loaded["review-usage"]["description"], "First line second line.")
            self.assertNotIn("handoff", loaded)
            self.assertIn("review-pr", loaded)

    def test_does_not_import_leo_install(self):
        self.assertNotIn("leo-install.py", (ROOT / "scripts" / "opencode_skills.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
