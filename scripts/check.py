#!/usr/bin/env python3
"""Structural checks for the leos-agent repo. Run in CI and before a release.

Each numbered comment in main() states one invariant and why it holds. By topic
(AGENTS.md's summary terms in brackets):

  1, 3     manifests, marketplaces and README carry one version and name
           [version agreement]
  2        each harness's manifest declares only supported v13 components
  4        no retired v12 orchestration directories remain at the plugin root
  5        skills carry name, description, and only portable keys under
           skills/ [skill frontmatter]
  5a-*     installer payloads: provenance, OpenCode root recovery,
           agents-claude/ profiles [installer payloads]
  5b       every skill is user-invoked or deliberately model-invocable, and
           only a model-invocable one carries a short "Use when" trigger
           [invocation split]
  5c       bodies reach plugin files only through <plugin-root>, and every
           referenced path exists [plugin-root references]
  6        manifest paths exist and shipped scripts import cleanly
           [manifest paths]
  7        OpenCode install/uninstall round-trips and --cleanup-v12 clears
           frozen v12 copies [installer idempotency]
  9        no identifying strings: denied tokens (by hash), real home paths and
           the maintainer's name in shipped prompt text [identifying strings]
  11       every script parses with the Python 3.9 grammar [python floor]
  12       every documented script command parses against the script's
           build_parser() [documented commands]
  13       no em dash in shipped prompt text, README, AGENTS.md, or script
           string literals [em dashes]

Stdlib only.
"""

import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "leos-agent"

failures = []
checks = 0


def check(condition, message):
	global checks
	checks += 1
	if not condition:
		failures.append(message)


def load_installer():
	spec = importlib.util.spec_from_file_location("leo_install", ROOT / "scripts" / "leo-install.py")
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


PORTABLE_SKILL_KEYS = frozenset({"name", "description", "disable-model-invocation", "argument-hint"})
BODY_DIRS = ("agents-claude", "skills", "skills-claude")


def frontmatter_keys(text):
	"""Top-level keys of a Markdown file's YAML frontmatter, in order."""
	if not text.startswith("---\n") or text.count("---") < 2:
		return []
	return re.findall(r"(?m)^([A-Za-z0-9_-]+)[ \t]*:", text.split("---", 2)[1])


def non_portable_keys(text):
	return [key for key in frontmatter_keys(text) if key not in PORTABLE_SKILL_KEYS]


def slash_skill_names(frontmatter, skills):
	"""Skill names a frontmatter description spells as `/name` commands."""
	match = re.search(r"(?m)^description:(.*)$", frontmatter)
	names = {skill.parent.name for skill in skills}
	return sorted(name for name in names if match and re.search(r"(?<![\w/])/" + re.escape(name) + r"\b", match.group(1)))


TRIGGER_RE = re.compile(r"\b[Uu]se (?:it |this )?when\b")
MODEL_INVOCABLE_DESCRIPTION_CAP = 300


def frontmatter_description(text):
	"""The description value, with a folded or literal block joined to one line."""
	if not text.startswith("---\n") or text.count("---") < 2:
		return ""
	lines = text.split("---", 2)[1].splitlines()
	for index, line in enumerate(lines):
		match = re.match(r"description:[ \t]*(.*?)\s*$", line)
		if not match:
			continue
		value = match.group(1)
		if value[:1] not in (">", "|"):
			return value.strip("\"'")
		block = []
		for following in lines[index + 1:]:
			if following and not following[0].isspace():
				break
			block.append(following.strip())
		return " ".join(part for part in block if part)
	return ""


def skill_trigger_problems(description, model_invocable):
	"""A model-invocable skill says when to load it, briefly; a user-invoked one
	does not, since the model never chooses it and a trigger would invite that."""
	problems = []
	has_trigger = TRIGGER_RE.search(description) is not None
	if model_invocable:
		if not has_trigger:
			problems.append("model-invocable description needs a 'Use when ...' trigger clause")
		size = len(description.encode("utf-8"))
		if size > MODEL_INVOCABLE_DESCRIPTION_CAP:
			problems.append(f"model-invocable description is {size} bytes, over the {MODEL_INVOCABLE_DESCRIPTION_CAP}-byte cap")
	elif has_trigger:
		problems.append("user-invoked description must not carry a 'Use when ...' trigger clause")
	return problems


def plugin_root_violations(text):
	"""Ways a skill or agent body reaches a plugin file non-portably."""
	problems = []
	if re.search(r"CLAUDE_PLUGIN_ROOT\}?/", text):
		problems.append("builds a path from CLAUDE_PLUGIN_ROOT; write <plugin-root>/... and resolve it first")
	for prefix in re.findall(r'(?:^[ \t]*|[;&|][ \t]*|\b\w+=\S+[ \t]+)python3[ \t]+"?(\S*?)scripts/[\w.-]+\.py', text, re.MULTILINE):
		if prefix != "<plugin-root>/":
			problems.append(f"runs {prefix or './'}scripts/...; every script invocation goes through <plugin-root>/scripts/")
	return problems


# 9. Identifying strings. Digests of "leos-agent-deny-v1:" + a lowercased token
# that must not appear in any text file of the repo.
DENY_PREFIX = "leos-agent-deny-v1:"
DENY_SHA256 = frozenset({
	"0dcdf1d7af920e171ba3dc3b0418934759bfb6cb518e0f51e4cfb6e5dec46eb3",
	"68e576077dc2715ede8756b3d7963e766f1329b37b69c9f784ebe15f7d22b02c",
	"f413302b04ff57c72a2e699ea939895312449e674ac39fa8264035277c9f5c65",
	"4912806a9eb72882c617c294865d825b59c1aa7ec0aba32fcaef2ebbba7b0852",
	"a1c6748d6fe92eb7c4bf78308cf18045801ba5852987418a84732d59ea474ea0",
	"e81615314d70b022c16710f36ee6caac5b76d1a608763747759a807e3bac9848",
	"0d27418c2b083dcaef97dfaa19fee1525658864ace0cb8619e05b35291336d52",
	"f5d25be253619988bca47ba55d45d61e1d8a8210db8bd7840723c225f4c7613d",
	"c1a0228e55e823d94ea93e1d1a407a6d7b325e621d9de2d6042785a667903e4d",
	"fcb6effa98ec7dc294b90c9e69b84026c6fc1f34de8178a49ca53e422cdfc649",
})
TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
PROMPT_DIRS = ("skills", "skills-claude", "agents-claude")
PROMPT_DOCS = ("README.md", "AGENTS.md")
HOME_PATH_RE = re.compile(r"/Users/(?!<|you\b|me\b)[A-Za-z0-9._-]+/")
OWNER_NAME_RE = re.compile(r"\bLeo(?:'s)?\b")


def deny_digest(word):
	return hashlib.sha256((DENY_PREFIX + word.lower()).encode("utf-8")).hexdigest()


def token_words(token):
	parts = [p for p in re.split(r"[-_]", token) if p]
	words = {token}
	for i in range(len(parts)):
		for j in range(i + 1, len(parts) + 1):
			words.add("-".join(parts[i:j]))
	return words


def repo_text_files(root):
	root = Path(root)
	paths = None
	if (root / ".git").exists():
		env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
		run = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
			cwd=root, env=env, capture_output=True)
		if run.returncode == 0:
			paths = sorted({p for p in run.stdout.decode("utf-8", "replace").split("\0") if p})
	if paths is None:
		paths = sorted(
			str(f.relative_to(root)) for f in root.rglob("*")
			if f.is_file() and not {".git", "node_modules"} & set(f.relative_to(root).parts)
		)
	out = []
	for rel in paths:
		parts = Path(rel).parts
		if parts and parts[0] == "legacy":
			continue
		if (root / rel).is_file():
			out.append(rel)
	return out


def identifying_string_problems(root, deny=None):
	"""File:line problems for denied tokens, real home paths, and the maintainer's
	name in prompt text. Messages never repeat the offending text."""
	root = Path(root)
	deny = DENY_SHA256 if deny is None else deny
	problems = []
	for rel in repo_text_files(root):
		try:
			data = (root / rel).read_bytes()
			if b"\0" in data:
				continue
			text = data.decode("utf-8")
		except (OSError, UnicodeDecodeError):
			continue
		posix = Path(rel).as_posix()
		is_prompt = any(posix == d or posix.startswith(d + "/") for d in PROMPT_DIRS)
		check_paths = is_prompt or posix in PROMPT_DOCS
		for number, line in enumerate(text.splitlines(), 1):
			hashed = {deny_digest(word) for tok in TOKEN_RE.findall(line) for word in token_words(tok)}
			if hashed & deny:
				problems.append(f"{posix}:{number}: contains a denied identifying token (see DENY_SHA256 in scripts/check.py)")
			if check_paths and HOME_PATH_RE.search(line):
				problems.append(f"{posix}:{number}: names a real home directory; write /Users/<you>/")
			if is_prompt and OWNER_NAME_RE.search(line):
				problems.append(f"{posix}:{number}: names the maintainer in prompt text; write 'the user'")
	return problems


# 11. Python floor. Parse every script with the 3.9 grammar.
PYTHON_FLOOR = (3, 9)


def python_floor_problems(root):
	problems = []
	for path in sorted((Path(root) / "scripts").glob("*.py")):
		try:
			ast.parse(path.read_text(encoding="utf-8"), filename=path.name, feature_version=PYTHON_FLOOR)
		except SyntaxError as exc:
			problems.append(f"scripts/{path.name}:{exc.lineno}: not Python {PYTHON_FLOOR[0]}.{PYTHON_FLOOR[1]} syntax: {exc.msg}")
	return problems


# 12. Documented commands. Every documented `<plugin-root>/scripts/X.py` command parses against X.build_parser().
COMMAND_DIRS = ("skills", "skills-claude")
COMMAND_RE = re.compile(r'python3 "<plugin-root>/scripts/([\w-]+)\.py"')
FENCE_RE = re.compile(r"\s*(`{3,}|~{3,})")
HEX40 = "a" * 40
PLACEHOLDERS = {
	"N": "1", "P": "1", "ID": "1", "SHA": HEX40, "FULL_SHA": HEX40, "PREV": HEX40, "HEAD": HEX40,
	"TOKEN": "c" * 32, "OWNER/REPO": "o/r", "FILE": "/tmp/x", "FP": "none", "EVENT": "COMMENT", "CMD": "x",
}
ANGLE_PLACEHOLDERS = {"<harness>": "claude"}
PARTIAL_COMMANDS = frozenset()


def documented_commands(text):
	lines = text.splitlines()
	found = []
	fence = None
	for index, line in enumerate(lines):
		marker = FENCE_RE.match(line)
		if marker:
			char = marker.group(1)[0]
			if fence is None:
				fence = char
			elif char == fence:
				fence = None
			continue
		for match in COMMAND_RE.finditer(line):
			rest = line[match.end():]
			if fence is None and line[:match.start()].count("`") % 2 == 1:
				following = index + 1
				while "`" not in rest and following < len(lines) and lines[following].strip():
					rest += " " + lines[following].strip()
					following += 1
				rest = rest.split("`", 1)[0]
			else:
				following = index + 1
				while rest.rstrip().endswith("\\") and following < len(lines):
					rest = rest.rstrip()[:-1] + " " + lines[following].strip()
					following += 1
			found.append((index + 1, match.group(1), rest))
	return found


def command_argv(rest):
	previous = None
	while previous != rest:
		previous, rest = rest, re.sub(r"\[[^\[\]]*\]", " ", rest)
	for placeholder, value in ANGLE_PLACEHOLDERS.items():
		rest = rest.replace(placeholder, value)
	rest = re.sub(r"<[^<>\n]*>", "x", rest)
	rest = rest.replace("$SCRATCH", "/tmp/x")
	rest = re.sub(r"PRRT_(?:\u2026|\.\.\.)", "PRRT_x", rest)
	lexer = shlex.shlex(rest, posix=True, punctuation_chars=True)
	lexer.whitespace_split = True
	argv = []
	for token in lexer:
		if set(token) <= set("();<>|&"):
			break
		if token in ("...", "\u2026"):
			continue
		argv.append(PLACEHOLDERS.get(token, token))
	return argv


def load_script(path):
	spec = importlib.util.spec_from_file_location("check_cli_" + path.stem.replace("-", "_"), path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def documented_command_problems(root):
	root = Path(root)
	scripts = str(root / "scripts")
	added = scripts not in sys.path
	if added:
		sys.path.insert(0, scripts)
	try:
		return _documented_command_problems(root)
	finally:
		if added:
			sys.path.remove(scripts)


def _documented_command_problems(root):
	parsers = {}
	problems = []
	for base in COMMAND_DIRS:
		for doc in sorted((root / base).rglob("*.md")):
			rel = doc.relative_to(root).as_posix()
			for number, script, rest in documented_commands(doc.read_text(encoding="utf-8")):
				path = root / "scripts" / f"{script}.py"
				if (rel, script) in PARTIAL_COMMANDS or not path.is_file():
					continue
				if script not in parsers:
					try:
						parsers[script] = load_script(path).build_parser
					except AttributeError:
						parsers[script] = None
				if parsers[script] is None:
					problems.append(f"{rel}:{number}: scripts/{script}.py has no build_parser(); add one")
					continue
				argv = command_argv(rest)
				err = io.StringIO()
				try:
					with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
						parsers[script]().parse_args(argv)
				except SystemExit as exc:
					if exc.code:
						said = [l for l in err.getvalue().splitlines() if "error:" in l]
						reason = said[-1].split("error:", 1)[1].strip() if said else f"exit {exc.code}"
						problems.append(f"{rel}:{number}: {script}.py {' '.join(argv)}: {reason}")
	return problems


# 13. Em dashes. Prompt text, docs and what scripts print read as a person
# wrote them, and these two dashes are the tell.
DASHES = ("\u2014", "\u2015")
DASH_DETECTORS = {
	"scripts/check.py": {"DASHES"},
	"scripts/ghreview.py": {"EM_DASHES"},
}


def em_dash_problems(root):
	root = Path(root)
	problems = []
	docs = [root / rel for rel in PROMPT_DOCS]
	for base in PROMPT_DIRS:
		docs.extend(sorted(p for p in (root / base).rglob("*") if p.is_file()))
	for doc in docs:
		try:
			text = doc.read_text(encoding="utf-8")
		except (OSError, UnicodeDecodeError):
			continue
		for number, line in enumerate(text.splitlines(), 1):
			if any(dash in line for dash in DASHES):
				problems.append(f"{doc.relative_to(root).as_posix()}:{number}: em dash; rewrite the sentence")
	for path in sorted((root / "scripts").glob("*.py")):
		rel = f"scripts/{path.name}"
		try:
			tree = ast.parse(path.read_text(encoding="utf-8"))
		except SyntaxError:
			continue
		skip = set()
		for node in ast.walk(tree):
			if isinstance(node, ast.Assign) and any(
				isinstance(t, ast.Name) and t.id in DASH_DETECTORS.get(rel, ()) for t in node.targets):
				skip.update(id(n) for n in ast.walk(node.value))
		for node in ast.walk(tree):
			if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip
				and any(dash in node.value for dash in DASHES)):
				problems.append(f"{rel}:{node.lineno}: string literal holds an em dash; rewrite it")
	return sorted(set(problems), key=lambda p: (p.split(":")[0], int(p.split(":")[1])))


def main():
	installer = load_installer()
	canonical = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
	check(re.fullmatch(r"\d+\.\d+\.\d+", canonical) is not None, f"package.json version {canonical!r} is not strict semver")

	# 1. Every manifest agrees on version and name.
	for rel in (
		".antigravity-plugin/plugin.json",
		".claude-plugin/plugin.json",
		".codex-plugin/plugin.json",
		".cursor-plugin/plugin.json",
	):
		data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
		check(data.get("version") == canonical, f"{rel}: version {data.get('version')!r} != {canonical!r}")
		check(data.get("name") == NAME, f"{rel}: name {data.get('name')!r} != {NAME!r}")

	yaml_text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
	yaml_version = re.search(r"^version:\s*['\"]?([^'\"\s]+)", yaml_text, re.MULTILINE)
	check(yaml_version is not None and yaml_version.group(1) == canonical, f"plugin.yaml: version != {canonical!r}")
	yaml_name = re.search(r"^name:\s*['\"]?([^'\"\s]+)", yaml_text, re.MULTILINE)
	check(yaml_name is not None and yaml_name.group(1) == NAME, f"plugin.yaml: name != {NAME!r}")
	check(re.search(r"(?m)^provides_hooks:\s*\[\s*\]\s*$", yaml_text) is not None,
		"plugin.yaml: must declare provides_hooks: []")

	# 2. Manifest shape and retired orchestration directories.
	for retired in ("agents", "rules", "hooks", "commands", "pi-extension.js", "evals", "evals-write"):
		check(not (ROOT / retired).exists(), f"{retired}: retired v12 surface must stay removed")

	claude_manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
	declared_hooks = claude_manifest.get("hooks")
	check(not declared_hooks, ".claude-plugin/plugin.json: must not declare hooks")
	expected_agents = ["./agents-claude/leo-lens.md", "./agents-claude/leo-reviewer.md"]
	declared_agents = claude_manifest.get("agents")
	check(
		isinstance(declared_agents, list) and sorted(declared_agents) == expected_agents,
		f".claude-plugin/plugin.json: agents must be {expected_agents!r}",
	)

	codex = json.loads((ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
	check(not codex.get("hooks"), ".codex-plugin/plugin.json: must not declare hooks")
	check(codex.get("description"), ".codex-plugin/plugin.json: description is required")
	check(codex.get("author", {}).get("name"), ".codex-plugin/plugin.json: author.name is required")
	interface = codex.get("interface", {})
	for field in ("displayName", "shortDescription", "longDescription", "developerName", "category"):
		check(interface.get(field), f".codex-plugin/plugin.json: interface.{field} is required")

	# 3. Marketplaces parse, name this plugin, and carry no stale version.
	for rel in (".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json"):
		data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
		plugins = data.get("plugins", [])
		check(len(plugins) == 1, f"{rel}: expected exactly one plugin entry")
		if plugins:
			entry = plugins[0]
			check(entry.get("name") == NAME, f"{rel}: plugin name != {NAME!r}")
			if rel.startswith(".claude-plugin") or "version" in entry:
				check(entry.get("version") == canonical, f"{rel}: plugin version {entry.get('version')!r} != {canonical!r}")

	readme = (ROOT / "README.md").read_text(encoding="utf-8")
	stale = {v for v in re.findall(r"\b\d+\.\d+\.\d+\b", readme) if v != canonical}
	check(not stale, f"README.md mentions non-current version(s): {sorted(stale)}")

	# 5. Skills exist and carry the portable frontmatter subset.
	skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
	check(len(skills) >= 1, "skills/: no SKILL.md found; the plugin must ship at least one skill")
	for skill in skills + sorted((ROOT / "skills-claude").glob("*/SKILL.md")):
		text = skill.read_text(encoding="utf-8")
		check(text.startswith("---\n"), f"{skill.relative_to(ROOT)}: missing frontmatter")
		fm = text.split("---", 2)[1] if text.count("---") >= 2 else ""
		check(re.search(r"^name:", fm, re.MULTILINE) is not None, f"{skill.relative_to(ROOT)}: needs name")
		check(re.search(r"^description:", fm, re.MULTILINE) is not None, f"{skill.relative_to(ROOT)}: needs description")
		if skill.parent.parent.name == "skills":
			extra = non_portable_keys(text)
			check(not extra, f"{skill.relative_to(ROOT)}: non-portable frontmatter {extra}; Claude-only keys "
				"belong under skills-claude/")
			slashed = slash_skill_names(fm, skills)
			check(not slashed, f"{skill.relative_to(ROOT)}: description names {slashed} as slash commands; "
				"say 'the <name> skill' so it reads on every harness")

	# 6. Declared manifest paths exist, and shipped scripts import cleanly.
	for rel, keys in (
		(".claude-plugin/plugin.json", ("agents", "skills")),
		(".cursor-plugin/plugin.json", ("skills",)),
		(".codex-plugin/plugin.json", ("skills",)),
	):
		data = json.loads((ROOT / rel).read_text(encoding="utf-8"))
		for key in keys:
			value = data.get(key)
			for declared in (value if isinstance(value, list) else [value] if value else []):
				check((ROOT / declared).exists(), f"{rel}: {key} points at {declared}, which does not exist")

	for name in (
		"accounting", "ghreview", "handoff", "opencode_skills", "opencode_skills_render",
		"opencode_version", "pricing", "resolve_attach_target", "review_learnings",
		"review_peer", "review_worktree", "settings_probe", "state", "usage_bundle",
		"usage_scan", "watch_review",
	):
		path = ROOT / "scripts" / f"{name}.py"
		check(path.is_file(), f"scripts/{name}.py is missing")
		if path.is_file():
			try:
				spec = importlib.util.spec_from_file_location(f"check_{name}", path)
				module = importlib.util.module_from_spec(spec)
				spec.loader.exec_module(module)
			except Exception as exc:
				check(False, f"scripts/{name}.py does not import: {type(exc).__name__}: {exc}")

	# 5a-copies. Copied OpenCode skills carry PROVENANCE and match skills/.
	all_portable_skills = {p.parent.name for p in sorted((ROOT / "skills").glob("*/SKILL.md"))}
	check(
		set(installer.OPENCODE_SKILLS) == all_portable_skills,
		f"OPENCODE_SKILLS {set(installer.OPENCODE_SKILLS)!r} != skills/ {all_portable_skills!r}",
	)
	copied = []
	for name in installer.OPENCODE_SKILLS:
		copied.append(f"skills/{name}/SKILL.md")
		copied.extend(str(p.relative_to(ROOT)) for p in sorted((ROOT / "skills" / name / "reference").glob("*.md")))
	for rel in sorted(set(copied)):
		path = ROOT / rel
		check(path.is_file(), f"{rel}: the installer copies this file, but it does not exist")
		if path.is_file():
			check(installer.PROVENANCE in path.read_text(encoding="utf-8"),
				f"{rel}: must contain {installer.PROVENANCE!r} so the installer recognises its own copy")

	# 5a-roots. OpenCode <plugin-root> recovery round-trip across awkward paths.
	for root_text in ("/home/leo/.local/share/leos-agent", "/opt/agents/leos-agent",
		"/Users/leo/Library/Application Support/leos-agent"):
		for rel in sorted(set(copied)):
			if not (ROOT / rel).is_file():
				continue
			source = installer.opencode_payload(ROOT / rel, installer.PLUGIN_ROOT_TOKEN)
			baked = installer.opencode_payload(ROOT / rel, root_text)
			recovered = [baked.replace(r, installer.PLUGIN_ROOT_TOKEN) for r in installer.candidate_roots(baked)]
			check(
				baked == source or source in recovered,
				f"{rel}: candidate_roots cannot recover the plugin root baked in under {root_text!r}",
			)

	# 5a-agents. Claude review profiles live in agents-claude/.
	claude_agents = sorted((ROOT / "agents-claude").glob("*.md"))
	check([p.stem for p in claude_agents] == ["leo-lens", "leo-reviewer"],
		f"agents-claude/: expected leo-lens and leo-reviewer, found {[p.stem for p in claude_agents]}")
	for agent in claude_agents:
		rel = agent.relative_to(ROOT)
		text = agent.read_text(encoding="utf-8")
		check(text.startswith("---\n"), f"{rel}: missing frontmatter")
		fm = text.split("---", 2)[1] if text.count("---") >= 2 else ""
		name_match = re.search(r"^name:\s*(\S+)", fm, re.MULTILINE)
		check(name_match is not None and name_match.group(1) == agent.stem, f"{rel}: frontmatter name must be {agent.stem!r}")
		check(re.search(r"^description:", fm, re.MULTILINE) is not None, f"{rel}: needs description")
		check(re.search(r"^tools:\s*\S", fm, re.MULTILINE) is not None, f"{rel}: needs an explicit tools allowlist")
		if agent.stem == "leo-lens":
			check("do not spawn further agents" in text.lower(),
				f"{rel}: lens body must keep its no-delegation sentence")

	# 5c. Plugin-root references.
	for base in BODY_DIRS:
		for doc in sorted((ROOT / base).rglob("*.md")):
			text = doc.read_text(encoding="utf-8")
			problems = plugin_root_violations(text)
			check(not problems, f"{doc.relative_to(ROOT)}: " + "; ".join(problems))
			for ref in sorted({r.rstrip(".") for r in re.findall(r"<plugin-root>/([\w./-]+)", text)}):
				check((ROOT / ref).exists(), f"{doc.relative_to(ROOT)}: <plugin-root>/{ref} does not exist")

	# 5b. Invocation split & Codex policy files.
	MODEL_INVOCABLE = {"review-pr", "handon"}
	for skill in sorted((ROOT / "skills").glob("*/SKILL.md")) + sorted((ROOT / "skills-claude").glob("*/SKILL.md")):
		rel = skill.relative_to(ROOT)
		skill_text = skill.read_text(encoding="utf-8")
		fm = skill_text.split("---", 2)[1]
		name_match = re.search(r"^name:\s*(\S+)", fm, re.MULTILINE)
		name = name_match.group(1) if name_match else skill.parent.name
		disabled = re.search(r"^disable-model-invocation:\s*true", fm, re.MULTILINE) is not None
		if name in MODEL_INVOCABLE:
			check(not disabled, f"{rel}: {name} is meant to be model-invocable; remove disable-model-invocation")
		else:
			check(disabled, f"{rel}: needs `disable-model-invocation: true`, or add {name!r} to MODEL_INVOCABLE in check.py")
		for problem in skill_trigger_problems(frontmatter_description(skill_text), not disabled):
			check(False, f"{rel}: {problem}")
		if skill.parent.parent.name == "skills":
			openai_yaml = skill.parent / "agents" / "openai.yaml"
			if name in MODEL_INVOCABLE:
				if openai_yaml.exists():
					text = openai_yaml.read_text(encoding="utf-8")
					check("allow_implicit_invocation: false" not in text,
						f"{openai_yaml.relative_to(ROOT)}: {name} is meant to be model-invocable")
			else:
				check(openai_yaml.is_file(), f"{openai_yaml.relative_to(ROOT)}: explicit-only Codex skill policy is missing")
				if openai_yaml.is_file():
					text = openai_yaml.read_text(encoding="utf-8")
					check(
						re.search(r"(?m)^policy:\s*\n\s+allow_implicit_invocation:\s*false\s*$", text) is not None,
						f"{openai_yaml.relative_to(ROOT)}: needs policy.allow_implicit_invocation false",
					)

	# 7. OpenCode installer idempotency & frozen v12 cleanup check.
	check((ROOT / "legacy" / "v12" / "scripts" / "leo-install.py").is_file(), "legacy/v12/scripts/leo-install.py is missing")

	def snapshot(base):
		return {p.relative_to(base).as_posix(): (p.read_bytes() if p.is_file() else None)
			for p in sorted(base.rglob("*")) if not p.is_symlink()}

	with tempfile.TemporaryDirectory(prefix="leo check ") as tmp:
		sandbox = Path(tmp)
		oc_cfg = sandbox / "opencode"
		oc_cfg.mkdir()
		(sandbox / "home").mkdir()
		user_config = '{\n  // keep this comment\n  "theme": "dark",\n}\n'
		(oc_cfg / "opencode.jsonc").write_text(user_config)
		env = {k: v for k, v in os.environ.items() if k not in ("OPENCODE_CONFIG", "CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT")}
		env.update(
			HOME=str(sandbox / "home"), CODEX_HOME=str(sandbox / "codex"), OPENCODE_CONFIG_DIR=str(oc_cfg),
			CLAUDE_CONFIG_DIR=str(sandbox / "claude"), HERMES_HOME=str(sandbox / "hermes"),
			PI_CODING_AGENT_DIR=str(sandbox / "pi"), XDG_CONFIG_HOME=str(sandbox / "xdg"),
			LEOS_AGENT_LOCAL_PATH=str(sandbox / "data"), LEOS_AGENT_ROOT=str(ROOT),
			LEOS_AGENT_PRICE_REFRESH="off", PYTHONDONTWRITEBYTECODE="1",
			PATH=os.pathsep.join(
				d for d in os.environ.get("PATH", "").split(os.pathsep)
				if d and not os.access(os.path.join(d, "opencode"), os.X_OK)
			),
		)

		def install(harness, *flags, run_env=None):
			result = subprocess.run([sys.executable, str(ROOT / "scripts" / "leo-install.py"), harness, *flags],
				env=run_env or env, cwd=str(sandbox), capture_output=True, text=True, timeout=60)
			check(result.returncode == 0, f"leo-install.py {harness} {' '.join(flags)} exited {result.returncode}: "
				f"{(result.stdout + result.stderr).strip()[-400:]}")
			return result

		def verify_roundtrip(label, run_env=None):
			before = snapshot(oc_cfg)
			install("opencode", run_env=run_env)
			installed = snapshot(oc_cfg)
			check(installed != before, f"installer idempotency ({label}): the install wrote nothing")
			rerun = install("opencode", run_env=run_env)
			check(snapshot(oc_cfg) == installed, f"installer idempotency ({label}): a rerun changed bytes")
			check("\n0 target(s) changed" in rerun.stdout, f"installer idempotency ({label}): a rerun reported changes")
			install("opencode", "--check", run_env=run_env)
			install("opencode", "--uninstall", run_env=run_env)
			check(snapshot(oc_cfg) == before, f"installer idempotency ({label}): uninstall did not restore bytes")

		verify_roundtrip("opencode")
		v2_bin = sandbox / "opencode-v2-bin"
		v2_bin.mkdir()
		stub = v2_bin / "opencode"
		stub.write_text("#!/bin/sh\necho 'opencode v2.0.26'\n", encoding="utf-8")
		stub.chmod(0o755)
		env_v2 = {**env, "PATH": str(v2_bin) + (os.pathsep + env["PATH"] if env["PATH"] else "")}
		verify_roundtrip("opencode-v2", run_env=env_v2)
		check((oc_cfg / "opencode.jsonc").read_text() == user_config, "uninstall changed the user's JSONC")
		install("claude", "--cleanup-v12", "--check")

	# 9. No identifying strings.
	for problem in identifying_string_problems(ROOT):
		check(False, f"identifying strings: {problem}")
	check(True, "identifying strings")

	# 11. Python 3.9 floor.
	for problem in python_floor_problems(ROOT):
		check(False, f"python floor: {problem}")
	check(True, "python floor")

	# 12. Documented commands parse against build_parser().
	for problem in documented_command_problems(ROOT):
		check(False, f"documented command: {problem}")
	check(True, "documented commands")

	# 13. No em dash in shipped prompt text, README, AGENTS.md, or script strings.
	for problem in em_dash_problems(ROOT):
		check(False, f"em dashes: {problem}")
	check(True, "em dashes")

	print(f"checked {checks} invariant(s)")
	if failures:
		for message in failures:
			print(f"FAIL {message}", file=sys.stderr)
		return 1
	print("all checks passed")
	return 0


if __name__ == "__main__":
	if len(sys.argv) == 3 and sys.argv[1] == "--deny-hash":
		print(deny_digest(sys.argv[2]))
		sys.exit(0)
	sys.exit(main())
