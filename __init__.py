"""Hermes plugin: deferred skills, one policy section, and session-start price refresh."""
import json
import logging
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

PLUGIN_ROOT = Path(__file__).resolve().parent
HARNESS = "hermes"
logger = logging.getLogger(__name__)
_BLOCK_SCALAR_RE = re.compile(r"^([|>])([+-])?\d*$")


def _python(script, args=(), event=None, timeout=10):
    # Isolate common module names such as state/routing from Hermes's Python
    # process. The same CLI contract is used by the JavaScript adapters.
    return subprocess.run([sys.executable, str(PLUGIN_ROOT / "scripts" / script), *args],
                          input=json.dumps(event or {}), capture_output=True, text=True,
                          timeout=timeout, env={**os.environ, "LEOS_AGENT_HARNESS": HARNESS,
                                                "LEOS_AGENT_ROOT": str(PLUGIN_ROOT)})


def _run_install(*args):
    result = _python("leo-install.py", (HARNESS, *args), timeout=60)
    return (result.stdout + ("\n" + result.stderr if result.stderr.strip() else "")).strip()


def _payload_section(info=None):
    """Hermes freezes this section per session; no dynamic per-turn injection."""
    del info
    try:
        result = _python("emit_payload.py")
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    logger.warning("leos-agent policy bridge failed; inspect plugin diagnostics")
    return ""


def _on_session_start(**_):
    if os.environ.get("LEOS_AGENT_PRICE_REFRESH") == "off" or os.environ.get("EVAL_LEOS_AGENT_PRICE_REFRESH") == "off":
        return
    try:
        subprocess.Popen([sys.executable, str(PLUGIN_ROOT / "scripts/pricing.py"), "refresh"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        logger.warning("leos-agent price refresh could not start")


def _parse_yaml_scalar(lines, start_index, raw_value):
    value = raw_value.strip()
    block_match = _BLOCK_SCALAR_RE.match(value)
    if block_match:
        style = block_match.group(1)
        collected = []
        indent = None
        for line in lines[start_index + 1:]:
            if not line.strip():
                if indent is not None:
                    collected.append("")
                continue
            lead = len(line) - len(line.lstrip(" "))
            if lead == 0:
                break
            if indent is None:
                indent = lead
            collected.append(line[min(indent, lead):])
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
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        return inner.replace("''", "'") if value[0] == "'" else inner
    return value


def _skill_description(skill):
    """The SKILL.md frontmatter description, which Hermes shows the model in place
    of the file's own when register_skill is given one."""
    try:
        text = skill.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except OSError:
        text = ""
    match = re.match(r"---\n(.*?)\n(?:---(?:\n|$)|$)", text, re.DOTALL)
    frontmatter = match.group(1) if match else ""
    lines = frontmatter.splitlines()
    for index, line in enumerate(lines):
        if re.match(r"^description:[ \t]*", line):
            raw = line.split(":", 1)[1]
            parsed = _parse_yaml_scalar(lines, index, raw)
            if parsed:
                return parsed
    return "Leo's " + skill.parent.name + " workflow"


def register(ctx):
    for skill in sorted((PLUGIN_ROOT / "skills").glob("*/SKILL.md")):
        ctx.register_skill("leo-" + skill.parent.name, skill, description=_skill_description(skill))
    ctx.register_hook("on_session_start", _on_session_start)
    section = getattr(ctx, "register_system_prompt_section", None)
    if section is not None:
        section("leos-agent", _payload_section, position="after_memory", max_chars=4000)
    else:
        logger.warning("leos-agent requires a Hermes version supporting system prompt sections")

    def leo_install(args=""):
        try:
            tokens = shlex.split(args)
        except ValueError:
            tokens = args.split()
        return _run_install(*tokens)
    ctx.register_command("leo-install", leo_install, description="Install, check, or remove Leo's Hermes integration.")
