"""Shared OpenCode skill rendering and YAML frontmatter helpers."""
import re

PROVENANCE = "leos-agent"
PLUGIN_ROOT_TOKEN = "<plugin-root>"
OPENCODE_SKILLS = ("doctor", "review-pr", "handoff", "handon", "tune-routing", "review-usage")

_FRONTMATTER_RE = re.compile(r"---\n(.*?)\n---\n?(.*)", re.DOTALL)
_BLOCK_SCALAR_RE = re.compile(r"^([|>])([+-])?\d*$")


def parse_frontmatter(text):
    """Return (frontmatter, body) with normalized LF line endings, or None."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    match = _FRONTMATTER_RE.match(normalized)
    return match.groups() if match else None


def field(frontmatter, name):
    """Extract a scalar or YAML block-scalar field from frontmatter text."""
    lines = frontmatter.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    pattern = re.compile(rf"^{re.escape(name)}:[ \t]*(.*)$")
    for index, line in enumerate(lines):
        match = pattern.match(line)
        if not match:
            continue
        raw = match.group(1).strip()
        block_match = _BLOCK_SCALAR_RE.match(raw)
        if block_match:
            style = block_match.group(1)
            collected = []
            indent = None
            for sub in lines[index + 1:]:
                if not sub.strip():
                    if indent is not None:
                        collected.append("")
                    continue
                lead = len(sub) - len(sub.lstrip(" "))
                if lead == 0:
                    break
                if indent is None:
                    indent = lead
                collected.append(sub[min(indent, lead):])
            while collected and collected[-1] == "":
                collected.pop()
            if style == ">":
                paragraphs = []
                current = []
                for part in collected:
                    if part == "":
                        if current:
                            paragraphs.append(" ".join(current))
                            current = []
                    else:
                        current.append(part.strip())
                if current:
                    paragraphs.append(" ".join(current))
                return "\n".join(paragraphs).strip()
            return "\n".join(collected).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
            inner = raw[1:-1]
            return inner.replace("''", "'") if raw[0] == "'" else inner
        return raw
    return None


def opencode_payload(src, root, rename_install=False):
    """An OpenCode copy's content: the plugin root baked in, optionally renamed."""
    text = src.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace(PLUGIN_ROOT_TOKEN, str(root))
    if rename_install:
        text = re.sub(r"(?m)^name:\s*install\s*$", "name: leo-install", text, count=1)
    if text.startswith("---\n"):
        text = text.replace("---\n", f"---\n# Managed by {PROVENANCE}.\n", 1)
    else:
        text = f"<!-- Managed by {PROVENANCE}. -->\n" + text
    return text
