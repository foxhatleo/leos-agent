"""Pure dispatch routing shared by harness adapters.

Capability comes from a supported interface, never from the presence of config.
No network, prompts in storage, or guessed model IDs on this path.
"""
import copy

# dispatch_guard is stdlib-only at import; its key list is the one every
# reader of an agent name shares.
from dispatch_guard import agent_name
import pricing
import routing

CAPABILITIES = {
    "claude": {"tools": ("Agent", "Task"), "model_field": "model", "rewrite": True, "profiles": True},
    # Multi-agent v2 namespaces its tools, and Codex hooks see namespace and
    # name joined with no separator: collaboration + spawn_agent.
    "codex": {"tools": ("spawn_agent", "collaborationspawn_agent"), "model_field": "model", "rewrite": False,
              "profiles": True},
    "cursor": {"tools": ("Task", "task"), "model_field": None, "rewrite": False, "profiles": True},
    # OpenCode 1's `task` takes no model; OpenCode 2's `subagent` takes one.
    "opencode": {"tools": ("task", "subagent"), "model_field": None, "rewrite": True, "profiles": True},
    "hermes": {"tools": ("delegate_task",), "model_field": None, "rewrite": False, "profiles": False},
    "pi": {"tools": ("subagent",), "model_field": None, "rewrite": False, "profiles": False},
}
PROFILE_TIERS = {"leo-cheap": "cheap", "leo-standard": "standard", "leo-premium": "premium", "leo-parent": "parent",
                 "leo-runner": "cheap", "leo-executor": "standard", "leo-reviewer": "standard", "leo-lens": "standard"}
# review-pr's read-only lens. Every other profile can edit, so no guard path
# moves a lens to one: where its model cannot be held within the ceiling, the
# guard refuses it and the reviewer covers that area itself (procedure.md).
LENS = "leo-lens"
LENS_REFUSED = ("leo-lens's own model is over the parent's price, and this dispatch cannot name a cheaper one. "
                "Review that area yourself rather than retrying it on a writable profile.")

# Claude's Agent `model` enum. A family alias under a parent of that family
# runs on the parent's exact model, so a parent's own alias is its ceiling.
CLAUDE_ALIASES = routing.CLAUDE_AGENT_MODELS
# Built-in Claude agent types whose definition names no model or `inherit`,
# so an omitted `model` runs them on the parent.
CLAUDE_INHERITING = frozenset(("general-purpose", "claude", "Explore", "Plan"))
# Those whose definition names no model at all (an omitted subagent_type is
# general-purpose). CLAUDE_CODE_SUBAGENT_MODEL is their default; Explore and
# Plan say `inherit`, and a definition's `inherit` outranks the setting.
CLAUDE_UNPINNED = frozenset(("general-purpose", "claude"))
# A fork always runs on the parent's model and shares its prompt cache;
# Claude ignores `model` for it.
CLAUDE_FORK = "fork"

CONFIG_INVALID = "routing-config-invalid"

# OpenCode 2's dispatch tool: {agent, description, prompt, model?, sessionID?,
# background?}. Its `model` is "providerID/modelID", optionally "#variant".
OPENCODE_SUBAGENT = "subagent"


def load_config():
    """(config, error). An invalid routing.json must not switch routing off."""
    try:
        return routing.load(), None
    except (ValueError, OSError) as exc:
        error = exc
    config = {}
    try:
        raw = routing.read_raw()
    except (ValueError, OSError):
        raw = None
    for harness, entry in (raw.items() if isinstance(raw, dict) else ()):
        try:
            config.update(routing.validate({harness: entry}))
        except (ValueError, OSError):
            continue
    return config, error


def hermes_spawn(args):
    """Hermes's own reading of delegate_task: (action or "").strip().lower(),
    where empty means spawn. A truthy non-string never spawns there."""
    action = args.get("action") or ""
    return isinstance(action, str) and action.strip().lower() in ("", "spawn")


def own_profile(agent):
    """Our profile's bare name, or None for any other agent."""
    if not isinstance(agent, str):
        return None
    if agent.startswith("leos-agent:"):
        agent = agent[len("leos-agent:"):]
    return agent if agent in PROFILE_TIERS else None


def tier_for(agent):
    return PROFILE_TIERS.get(own_profile(agent))


MODEL_TIERED = frozenset(("leo-lens",))


def tiered_by_model(agent, harness):
    """Whether the log takes `agent`'s tier on `harness` from the model it runs on."""
    return harness == "claude" and tier_for(agent) is not None and agent.rsplit(":", 1)[-1] in MODEL_TIERED


def run_tier(agent, harness, model, config=None):
    """The tier a dispatch row records for `agent`."""
    tier = tier_for(agent)
    if not isinstance(model, str) or not model or not tiered_by_model(agent, harness):
        return tier
    if config is None:
        config = load_config()[0]
    cheap = routing.tier_model("claude", "cheap", config)
    if cheap == routing.tier_model("claude", "standard", config) or _claude_alias(model) != cheap:
        return tier
    return "cheap"


def dispatch_tool(harness, tool):
    """Whether `tool` is this harness's dispatch tool."""
    cap = CAPABILITIES.get(harness)
    return cap is not None and tool in cap["tools"]


def _claude_alias(parent):
    """The parent's own family alias, or None when its ID names no family."""
    identity = pricing.identity(parent)
    alias = identity[1] if identity and identity[0] == "claude" else None
    return alias if alias in CLAUDE_ALIASES else None


def _claude_cap_or_block(result, args, selected, parent, catalog, inherits, chosen_label="The selected model"):
    """Enforce the parent price ceiling on `selected`; returns True when over-ceiling handled."""
    result["effective_model"] = selected
    result["price"] = pricing.compare(selected, parent, catalog) if parent else None
    status = (result["price"] or {}).get("status")
    if status != "over-ceiling":
        return False
    alias = _claude_alias(parent)
    updated = copy.deepcopy(args)
    if alias:
        updated["model"] = alias
    elif inherits:
        updated.pop("model", None)
    else:
        result.update(
            action="block",
            reason="unsupported-native-model",
            retry=chosen_label + " is over the parent, and the parent's model has no Agent alias to cap it at. "
                                 "Do the work locally.",
        )
        return True
    result["effective_model"] = parent
    if updated == args:
        result["reason"] = "inherits-parent"
    else:
        result.update(action="correct", reason="over-ceiling", updated_input=updated)
    return True


def _claude(result, args, agent, tier, requested, parent, config, catalog, effective_model, default_model=None):
    """Claude's native order: call's `model`, then agent definition, then
    default subagent model, then parent. Enforce the ceiling on every child;
    fill `model` for `leo-*` only when routing.json overrides the shipped default;
    leave built-in Claude agents untouched unless the ceiling is exceeded."""
    if agent == CLAUDE_FORK:
        result.update(reason="fork-inherits-parent", effective_model=parent)
        return result
    if effective_model:
        selected = parent if effective_model == "inherit" else effective_model
        result["effective_model"] = selected
        result["price"] = pricing.compare(selected, parent, catalog) if selected and parent else None
        status = (result["price"] or {}).get("status")
        result["reason"] = ("parent-model-unavailable" if not parent else "over-ceiling" if status == "over-ceiling"
                            else "within-ceiling" if status == "allowed" else "price-unknown")
        return result

    profile = own_profile(agent)
    is_lens = profile == LENS
    is_tier_profile = tier is not None and tier != "parent" and not is_lens

    if is_tier_profile:
        shipped = routing.DEFAULTS["claude"].get(tier)
        entry = routing.profile(config, "claude", tier)
        configured = entry["model"] if entry else None
        tier_target = configured or shipped
        has_override = bool(configured and configured != shipped)
        tier_capped = False
        if requested:
            if requested == "inherit" or pricing.compare(requested, tier_target, catalog)["status"] == "over-ceiling":
                selected = tier_target
                tier_capped = True
            else:
                selected = requested
        else:
            selected = tier_target
        if _claude_cap_or_block(result, args, selected, parent, catalog, inherits=False):
            return result
        status = (result["price"] or {}).get("status")
        if tier_capped:
            if tier_target not in CLAUDE_ALIASES:
                result.update(reason="unsupported-native-model", effective_model=None)
                return result
            updated = copy.deepcopy(args)
            updated["model"] = tier_target
            result.update(action="correct", reason="tier-ceiling", updated_input=updated)
            return result
        if requested:
            result["reason"] = ("parent-model-unavailable" if not parent else
                                "within-ceiling" if status == "allowed" else "price-unknown")
            return result
        if has_override:
            if selected not in CLAUDE_ALIASES:
                result.update(reason="unsupported-native-model", effective_model=None)
                return result
            updated = copy.deepcopy(args)
            updated["model"] = selected
            result.update(action="correct", reason="explicit-tier-default" if parent else "parent-model-unavailable",
                          updated_input=updated)
            return result
        result["reason"] = ("parent-model-unavailable" if not parent else
                            "within-ceiling" if status == "allowed" else "price-unknown")
        return result

    if is_lens:
        shipped_std = routing.DEFAULTS["claude"]["standard"]
        entry = routing.profile(config, "claude", "standard")
        configured = entry["model"] if entry else None
        tier_target = configured or shipped_std
        has_override = bool(configured and configured != shipped_std)
        tier_capped = False
        if requested:
            if requested == "inherit":
                selected = None
            else:
                if _claude_cap_or_block(result, args, requested, parent, catalog, inherits=True):
                    return result
                if pricing.compare(requested, tier_target, catalog)["status"] == "over-ceiling":
                    selected = tier_target
                    tier_capped = True
                else:
                    selected = requested
        elif has_override:
            selected = configured
        else:
            selected = None
        if not selected:
            result.update(reason="inherits-parent" if parent else "parent-model-unavailable", effective_model=parent)
            return result
        if _claude_cap_or_block(result, args, selected, parent, catalog, inherits=True):
            return result
        status = (result["price"] or {}).get("status")
        if tier_capped:
            if tier_target not in CLAUDE_ALIASES:
                result.update(reason="unsupported-native-model", effective_model=None)
                return result
            updated = copy.deepcopy(args)
            updated["model"] = tier_target
            result.update(action="correct", reason="tier-ceiling", updated_input=updated)
            return result
        if requested:
            result["reason"] = ("parent-model-unavailable" if not parent else
                                "within-ceiling" if status == "allowed" else "price-unknown")
            return result
        if selected not in CLAUDE_ALIASES:
            result.update(reason="unsupported-native-model", effective_model=None)
            return result
        updated = copy.deepcopy(args)
        updated["model"] = selected
        result.update(action="correct", reason="explicit-tier-default" if parent else "parent-model-unavailable",
                      updated_input=updated)
        return result

    setting = default_model if agent is None or (isinstance(agent, str) and agent in CLAUDE_UNPINNED) else None
    inherits = not setting and (agent is None or (isinstance(agent, str) and agent in CLAUDE_INHERITING) or tier == "parent")
    selected = requested or setting
    if selected == "inherit":
        selected, inherits = None, True
    if not selected:
        reason = ("inherits-parent" if inherits and parent else
                  "parent-model-unavailable" if inherits else "agent-defined-model")
        result.update(reason=reason, effective_model=parent if inherits else None)
        return result
    chosen_label = "The selected model" if requested or not setting else "CLAUDE_CODE_SUBAGENT_MODEL"
    if _claude_cap_or_block(result, args, selected, parent, catalog, inherits=inherits, chosen_label=chosen_label):
        return result
    status = (result["price"] or {}).get("status")
    if requested:
        result["reason"] = ("parent-model-unavailable" if not parent else
                            "within-ceiling" if status == "allowed" else "price-unknown")
        return result
    result["reason"] = "subagent-model-setting"
    return result


def _opencode_subagent(result, args, agent, parent, config, catalog, native_profiles):
    """OpenCode 2. The child runs on the call's `model`, else its agent's own
    model, else the parent session's. Strip `#variant` from both selected and parent."""
    requested = args.get("model")
    requested = requested.strip() if isinstance(requested, str) and requested.strip() else None
    result["requested_model"] = requested
    if requested is None and agent == "general" and "leo-standard" in native_profiles:
        updated = copy.deepcopy(args)
        updated["agent"] = "leo-standard"
        decision = _opencode_subagent(dict(result), updated, "leo-standard", parent, config, catalog,
                                      native_profiles)
        if decision["action"] == "allow":
            decision.update(action="correct", updated_input=updated)
        return decision
    native = native_profiles.get(agent)
    if requested is None and not isinstance(native, dict):
        result["reason"] = "unconfigured-native-profile"
        return result
    selected = requested or native.get("model") or parent
    if not selected:
        result["reason"] = "parent-model-unavailable"
        return result
    result["effective_model"] = selected
    parent_base = parent.split("#", 1)[0] if isinstance(parent, str) else parent
    if parent_base:
        result["price"] = pricing.compare(selected.split("#", 1)[0], parent_base, catalog)
    status = (result["price"] or {}).get("status")
    if status == "over-ceiling":
        updated = copy.deepcopy(args)
        updated["model"] = parent_base
        result.update(action="correct", reason="over-ceiling", updated_input=updated, effective_model=parent_base)
        return result
    result["reason"] = ("parent-model-unavailable" if not parent else
                        "price-unknown" if status in (None, "unknown") else "within-ceiling")
    return result


def route(harness, tool, args, parent=None, config=None, catalog=None, effective_model=None, native_profiles=None,
          default_model=None):
    """Return an advisory decision; adapters implement only native controls."""
    cap = CAPABILITIES.get(harness)
    result = {"action": "allow", "reason": "not-a-dispatch", "updated_input": None,
              "requested_model": None, "effective_model": None, "price": None}
    if cap is None or tool not in cap["tools"] or not isinstance(args, dict):
        return result
    if harness == "hermes" and not hermes_spawn(args):
        return result
    if config is None:
        config, error = load_config()
        if error is not None:
            result["diagnostic"] = CONFIG_INVALID
    catalog = pricing.load() if catalog is None else catalog
    agent = agent_name(args)
    tier = tier_for(agent)
    native_profiles = native_profiles or {}
    if harness == "opencode" and tool == OPENCODE_SUBAGENT:
        decision = _opencode_subagent(result, args, agent, parent, config, catalog, native_profiles)
        if "diagnostic" in result:
            decision["diagnostic"] = result["diagnostic"]
        return decision
    if harness == "opencode":
        native = native_profiles.get(agent)
        if isinstance(native, dict):
            effective_model = native.get("model") or parent
        if agent == "general" and "leo-standard" in native_profiles:
            updated = copy.deepcopy(args)
            updated["subagent_type"] = "leo-standard"
            decision = route(harness, tool, updated, parent, config, catalog,
                             native_profiles=native_profiles)
            if decision["action"] != "block":
                decision.update(action="correct", updated_input=decision["updated_input"] or updated)
            if "diagnostic" in result:
                decision["diagnostic"] = result["diagnostic"]
            return decision
    field = cap["model_field"]
    requested = args.get(field) if field else None
    requested = requested if isinstance(requested, str) and requested.strip() else None
    result["requested_model"] = requested
    if harness == "claude":
        return _claude(result, args, agent, tier, requested, parent, config, catalog, effective_model, default_model)
    if harness == "codex" and tier and not effective_model:
        if tier == "premium" and not parent:
            result.update(reason="parent-model-unavailable", effective_model=requested)
            return result
        expected = routing.tier_model(harness, tier, config, parent)
        comparison = pricing.compare(expected, parent, catalog) if expected and parent else None
        capped = bool(comparison and comparison["status"] == "over-ceiling")
        if capped:
            expected = parent
        entry = routing.profile(config, harness, tier) or {}
        effort = None if capped else entry.get("effort")
        result.update(effective_model=expected, price=comparison)
        if expected and (requested != expected or (effort and args.get("reasoning_effort") != effort)):
            retry = f"Retry this profile with model={expected!r}"
            if effort:
                retry += f" and reasoning_effort={effort!r}"
            result.update(action="block", reason="tier-selection-required",
                          retry=retry + ". Select a different tier explicitly if the work requires it.")
            return result
    selected = effective_model or requested
    if tier and not selected and harness not in ("cursor", "opencode", "hermes", "pi"):
        selected = routing.tier_model(harness, tier, config, parent)
    if not selected:
        if field and parent:
            selected = routing.tier_model(harness, "standard", config, parent)
        elif field:
            result["reason"] = "parent-model-unavailable"
            return result
        elif harness in ("hermes", "pi", "cursor"):
            result["reason"] = "per-dispatch-routing-unavailable"
            return result
        else:
            result["reason"] = "unconfigured-native-profile"
            return result
    if selected == "inherit":
        selected = parent
    result["effective_model"] = selected
    if selected and parent:
        result["price"] = pricing.compare(selected, parent, catalog)
    over = result["price"] is not None and result["price"]["status"] == "over-ceiling"
    if over:
        selected = parent
        result["effective_model"] = selected
    needs_model = selected and field and (not requested or over)
    lens = own_profile(agent) == LENS
    if effective_model and over and harness == "codex":
        result.update(action="block", reason="profile-over-ceiling", retry=LENS_REFUSED if lens else
                      "Use a model-routed spawn without the overriding native profile, at the current parent model.")
        return result
    if needs_model:
        if cap["rewrite"]:
            updated = copy.deepcopy(args)
            updated[field] = selected
            result.update(action="correct", reason="over-ceiling" if over else "explicit-tier-default",
                          updated_input=updated)
        else:
            result.update(action="block", reason="over-ceiling" if over else "missing-explicit-model",
                          retry=f"Retry with {field}={selected!r} using this harness's supported spawn fields.")
    elif over:
        if lens:
            result.update(action="block", reason="native-profile-over-ceiling", retry=LENS_REFUSED)
        elif harness == "hermes":
            result.update(action="block", reason="native-profile-over-ceiling", retry=(
                "Hermes runs every delegate on delegation.model in config.yaml, which is over the parent, and "
                "delegate_task cannot name another model. Do this work in the current session, or ask the user to "
                "set delegation.model within the parent's price, or unset it so delegates inherit the parent."))
        else:
            result.update(action="block", reason="native-profile-over-ceiling",
                          retry="Do the work locally, or choose a profile within the parent's price.")
    else:
        result["reason"] = ("parent-model-unavailable" if not parent else
                            "price-unknown" if result["price"] is None or result["price"]["status"] == "unknown"
                            else "within-ceiling")
    return result
