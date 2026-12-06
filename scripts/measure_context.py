#!/usr/bin/env python3
"""Measure leos-agent's static prompt footprint with a byte-based proxy.

This does not estimate total task cost: tool output, conversation history,
cache state, model choice, and spawned work dominate many real runs. It measures
the repository-controlled text that is always listed or loaded at dispatch, so
regressions remain visible without a tokenizer or network access.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Deliberately tight ceilings. Raise one only with a concrete reason and record
# the before/after output in the change that raises it.
LIMITS = {
	"codex_implicit_skill_metadata_bytes": 600,
	"codex_discoverable_skill_metadata_bytes": 2_200,
	"claude_implicit_skill_metadata_bytes": 800,
	# The roster line Claude Code builds per agent: namespaced type, description,
	# and its "(Tools: ...)" list.
	"claude_agent_description_bytes": 450,
	# Command descriptions are listed alongside skills in Claude Code and Cursor,
	# so they are always-loaded context on the same terms as skill metadata.
	"command_description_bytes": 0,
	"review_dispatch_bytes": 2_200,
	# Deferred, but every review reads it: the reviewer worker's brief names it.
	"review_procedure_bytes": 23_600,
	# Deferred and conditional: read only before staging a blocking finding, and
	# only when the repository has recorded review learnings.
	"review_validation_bytes": 2_900,
	"review_learnings_bytes": 2_200,
	# Read by the parent once a review is staged, to show it and ask; and by a
	# watcher's follow-up round, or a reviewer judging pushback on a thread.
	"review_submit_bytes": 5_450,
	"review_followup_bytes": 3_900,
	# Read when a pass marks its PR watched, a lens runs, a check is proposed or
	# run, or the cross-model lens is considered.
	"review_watch_bytes": 1_360,
	"review_lenses_bytes": 5_300,
	"review_execution_bytes": 2_500,
	"review_cross_model_bytes": 4_200,
	# Claude-only skill bodies, one budget each; a new skill there needs one.
	"attach_pr_body_bytes": 11_200,
	# Portable skill bodies and their references, each limited to its current size plus margin.
	"handoff_skill_body_bytes": 4_800,
	"handon_skill_body_bytes": 3_400,
	"review_blacklist_skill_body_bytes": 1_300,
	"review_usage_skill_body_bytes": 4_000,
	"review_usage_sources_reference_bytes": 5_100,
	"watch_review_skill_body_bytes": 10_200,
}

# Portable skills whose bodies load when the skill is invoked.
PORTABLE_BODY_SKILLS = ("handoff", "handon", "review-blacklist", "review-usage", "watch-review")
# Every skills/*/reference/*.md file needs an entry here and a ceiling above.
REFERENCE_FILES = {
	"review_procedure_bytes": "skills/review-pr/reference/procedure.md",
	"review_validation_bytes": "skills/review-pr/reference/validation.md",
	"review_learnings_bytes": "skills/review-pr/reference/learnings.md",
	"review_submit_bytes": "skills/review-pr/reference/submit.md",
	"review_followup_bytes": "skills/review-pr/reference/followup.md",
	"review_watch_bytes": "skills/review-pr/reference/watch.md",
	"review_lenses_bytes": "skills/review-pr/reference/lenses.md",
	"review_execution_bytes": "skills/review-pr/reference/execution.md",
	"review_cross_model_bytes": "skills/review-pr/reference/cross-model.md",
	"review_usage_sources_reference_bytes": "skills/review-usage/reference/sources.md",
}


def frontmatter(path):
	text = path.read_text(encoding="utf-8")
	match = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.DOTALL)
	if not match:
		raise ValueError(f"{path.relative_to(ROOT)} has no YAML frontmatter")
	return match.group(1), match.group(2)


def field(text, name):
	scripts_dir = str(ROOT / "scripts")
	if scripts_dir not in sys.path:
		sys.path.insert(0, scripts_dir)
	import opencode_skills_render
	return " ".join((opencode_skills_render.field(text, name) or "").splitlines()).strip()


def byte_len(text):
	return len(text.encode("utf-8"))


def skill_metadata_bytes(paths, implicit):
	total = 0
	for path in paths:
		fm, _ = frontmatter(path)
		if implicit(path, fm):
			total += byte_len(field(fm, "name")) + byte_len(field(fm, "description"))
	return total


def codex_implicit(path, _frontmatter):
	policy = path.parent / "agents" / "openai.yaml"
	return not policy.is_file() or re.search(r"(?m)^\s*allow_implicit_invocation:\s*false\b", policy.read_text(encoding="utf-8")) is None


def claude_implicit(_path, fm):
	return re.search(r"(?m)^disable-model-invocation:\s*true\s*$", fm) is None


def claude_agent_listing(path, plugin):
	"""One agent's entry in Claude Code's Agent-tool roster, approximately as it
	renders it: `<plugin>:<name>: <description> (Tools: <tools>)`. The tool list
	is the `tools` field minus `disallowedTools`, or all tools when unrestricted."""
	fm, _ = frontmatter(path)
	split = lambda value: [t.strip() for t in value.split(",") if t.strip()]
	denied = split(field(fm, "disallowedTools"))
	tools = split(field(fm, "tools"))
	if tools:
		shown = ", ".join(t for t in tools if t not in denied)
	elif denied:
		shown = "All tools except " + ", ".join(denied)
	else:
		shown = "All tools"
	return f"{plugin}:{field(fm, 'name')}: {field(fm, 'description')} (Tools: {shown})"


def body_bytes(path):
	text = path.read_text(encoding="utf-8")
	return byte_len(frontmatter(path)[1].strip() if text.startswith("---\n") else text.strip())


def plugin_name():
	"""The plugin's name: plugin.json, else package.json, else 'leos-agent'."""
	for rel in (".claude-plugin/plugin.json", "package.json"):
		try:
			name = json.loads((ROOT / rel).read_text(encoding="utf-8")).get("name")
		except (OSError, ValueError, AttributeError):
			continue
		if isinstance(name, str) and name:
			return name.rsplit("/", 1)[-1]
	return "leos-agent"


def measurements():
	portable = sorted((ROOT / "skills").glob("*/SKILL.md"))
	claude_only = sorted((ROOT / "skills-claude").glob("*/SKILL.md"))
	review_fm, review_body = frontmatter(ROOT / "skills" / "review-pr" / "SKILL.md")
	del review_fm
	plugin = plugin_name()
	claude_agent_bytes = sum(byte_len(claude_agent_listing(path, plugin))
		for path in sorted((ROOT / "agents-claude").glob("*.md")))
	command_paths = sorted((ROOT / "commands").glob("*.md")) + sorted((ROOT / "commands-claude").glob("*.md"))
	command_bytes = 0
	for path in command_paths:
		fm, _ = frontmatter(path)
		command_bytes += byte_len(field(fm, "description"))
	claude_bodies = {f"{path.parent.name.replace('-', '_')}_body_bytes": body_bytes(path) for path in claude_only}
	skill_bodies = {f"{name.replace('-', '_')}_skill_body_bytes": body_bytes(ROOT / "skills" / name / "SKILL.md")
		for name in PORTABLE_BODY_SKILLS}
	reference_bytes = {key: body_bytes(ROOT / rel) for key, rel in REFERENCE_FILES.items()}
	return {
		"codex_implicit_skill_metadata_bytes": skill_metadata_bytes(portable, codex_implicit),
		"codex_discoverable_skill_metadata_bytes": skill_metadata_bytes(portable, lambda *_: True),
		"claude_implicit_skill_metadata_bytes": skill_metadata_bytes(portable + claude_only, claude_implicit),
		"claude_agent_description_bytes": claude_agent_bytes,
		"command_description_bytes": command_bytes,
		"review_dispatch_bytes": byte_len(review_body.strip()),
		**claude_bodies,
		**skill_bodies,
		**reference_bytes,
	}


def build_parser():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
	parser.add_argument("--check", action="store_true", help="fail when a committed ceiling is exceeded")
	return parser


def main(argv=None):
	args = build_parser().parse_args(argv)

	values = measurements()
	unbudgeted = sorted(set(values) - set(LIMITS))
	if args.json:
		print(json.dumps({"measurements": values, "limits": LIMITS}, indent=2, sort_keys=True))
	else:
		print("Static prompt text (UTF-8 bytes; byte/4 is only a rough prose-token proxy)")
		for name, value in values.items():
			limit = f"{LIMITS[name]:5}" if name in LIMITS else " none"
			print(f"  {name:38} {value:5}  limit {limit}")
		print("Codex implicit-invocation policy does not establish hidden metadata: both eligible and all discoverable names/descriptions are counted.")
		print("Excludes harness wrappers, file-path metadata, conversation, tools, cache effects, and child work; these are component budgets, not total injected tokens.")

	over = {name: (value, LIMITS[name]) for name, value in values.items() if name in LIMITS and value > LIMITS[name]}
	if args.check and (over or unbudgeted):
		for name, (value, limit) in over.items():
			print(f"FAIL {name}: {value} > {limit}", file=sys.stderr)
		for name in unbudgeted:
			print(f"FAIL {name}: no ceiling in LIMITS", file=sys.stderr)
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())
