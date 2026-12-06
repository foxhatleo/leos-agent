#!/usr/bin/env python3
"""The skills the OpenCode 2 plugin registers, as JSON on stdout."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from opencode_skills_render import OPENCODE_SKILLS, field, opencode_payload, parse_frontmatter  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def skill(skill_id, src, text):
    parsed = parse_frontmatter(text)
    if parsed is None:
        raise ValueError(f"{src} has no frontmatter")
    frontmatter, body = parsed
    info = {"id": skill_id, "name": field(frontmatter, "name") or skill_id, "path": str(src), "content": body}
    description = field(frontmatter, "description")
    if description:
        info["description"] = description
    if (field(frontmatter, "disable-model-invocation") or "").lower() == "true":
        info["autoinvoke"] = False
    return info


def skills(root=ROOT):
    root = Path(root)
    entries = [("leo-install", root / "skills" / "install" / "SKILL.md", True)]
    entries += [(name, root / "skills" / name / "SKILL.md", False) for name in OPENCODE_SKILLS]
    out = []
    for skill_id, src, rename in entries:
        try:
            out.append(skill(skill_id, src, opencode_payload(src, root, rename_install=rename)))
        except (OSError, ValueError):
            continue
    return out


def main():
    json.dump(skills(), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
