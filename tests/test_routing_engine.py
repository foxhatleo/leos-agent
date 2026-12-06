import json
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import pricing
import routing_engine as engine


def with_mythos(catalog):
    """A priced Claude parent whose ID names no family, so it has no Agent alias."""
    return pricing.snapshot({"data": catalog["models"] + [
        {"id": "anthropic/claude-mythos-preview", "pricing": {"prompt": "0.000001", "completion": "0.000005"}}]})


class RoutingEngine(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads(pricing.BUNDLED.read_text())

    def route(self, harness, args, parent, **kw):
        tool = engine.CAPABILITIES[harness]["tools"][0]
        return engine.route(harness, tool, args, parent, config={}, catalog=self.catalog, **kw)

    def test_claude_builtin_agents_stay_untouched_unless_over_ceiling(self):
        for agent in ("general-purpose", "claude", "Explore", "Plan", None):
            with self.subTest(agent=agent):
                args = {"prompt": "Investigate the failure", "run_in_background": True}
                if agent:
                    args["subagent_type"] = agent
                result = self.route("claude", args, "opus")
                self.assertEqual((result["action"], result["reason"], result["updated_input"]),
                                 ("allow", "inherits-parent", None))

    def test_claude_leo_tier_fills_only_when_routing_json_overrides_default(self):
        untouched = self.route("claude", {"subagent_type": "leos-agent:leo-cheap", "prompt": "Scan"}, "opus")
        self.assertEqual((untouched["action"], untouched["reason"], untouched["updated_input"], untouched["effective_model"]),
                         ("allow", "within-ceiling", None, "haiku"))

        overridden = engine.route(
            "claude", "Agent", {"subagent_type": "leos-agent:leo-cheap", "prompt": "Scan"}, "opus",
            config={"claude": {"cheap": {"model": "sonnet", "effort": None}}}, catalog=self.catalog,
        )
        self.assertEqual((overridden["action"], overridden["reason"]), ("correct", "explicit-tier-default"))
        self.assertEqual(overridden["updated_input"]["model"], "sonnet")

    def test_claude_leo_tier_prevents_explicit_higher_model_or_inherit_bypass(self):
        for model in ("sonnet", "opus", "inherit"):
            with self.subTest(model=model):
                res = self.route("claude", {"subagent_type": "leos-agent:leo-cheap", "model": model, "prompt": "x"}, "opus")
                self.assertEqual((res["action"], res["reason"]), ("correct", "tier-ceiling"))
                self.assertEqual(res["updated_input"]["model"], "haiku")
        # Lower explicit model on standard is allowed.
        cheaper = self.route("claude", {"subagent_type": "leos-agent:leo-standard", "model": "haiku", "prompt": "x"}, "opus")
        self.assertEqual((cheaper["action"], cheaper["reason"], cheaper["updated_input"]), ("allow", "within-ceiling", None))

    def test_the_engine_reads_every_agent_key_the_guard_logs(self):
        import dispatch_guard
        for key in dispatch_guard.AGENT_KEYS:
            with self.subTest(key=key):
                result = self.route("codex", {key: "leo-cheap", "message": "x"}, "gpt-6.1-sol")
                self.assertIn("gpt-6-luna", result.get("retry") or "", key)

    def test_cheap_parent_cannot_be_upgraded_by_standard_profile(self):
        result = self.route("claude", {"subagent_type": "leo-standard", "prompt": "Diagnose"}, "haiku")
        self.assertEqual((result["action"], result["reason"]), ("correct", "over-ceiling"))
        self.assertEqual(result["updated_input"]["model"], "haiku")

    def test_explicit_expensive_model_is_clamped(self):
        result = self.route("claude", {"subagent_type": "leo-cheap", "model": "opus"}, "sonnet")
        self.assertEqual(result["updated_input"]["model"], "haiku")
        over_parent = self.route("claude", {"subagent_type": "general-purpose", "model": "opus"}, "sonnet")
        self.assertEqual(over_parent["updated_input"]["model"], "sonnet")

    def test_claude_parent_transcript_id_becomes_a_valid_native_alias(self):
        result = self.route("claude", {"subagent_type": "leo-standard", "model": "sonnet"}, "claude-haiku-4-5-20251001")
        self.assertEqual(result["updated_input"]["model"], "haiku")

    def test_first_claude_dispatch_reports_missing_parent(self):
        result = self.route("claude", {"model": "sonnet"}, None)
        self.assertEqual((result["action"], result["reason"]), ("allow", "parent-model-unavailable"))

    def test_unknown_explicit_model_is_allowed_unchanged(self):
        result = self.route("claude", {"model": "corporate-new-model"}, "haiku")
        self.assertEqual((result["action"], result["reason"], result["updated_input"]), ("allow", "price-unknown", None))

    def test_codex_does_not_emit_unsupported_rewrite_response(self):
        result = self.route("codex", {"message": "Investigate"}, "gpt-6-astra")
        self.assertEqual(result["action"], "block")
        self.assertIn("gpt-6.1-sol", result["retry"])
        self.assertIsNone(result["updated_input"])

    def test_native_codex_profile_precedence_is_respected(self):
        result = self.route("codex", {"model": "gpt-5.6-luna"}, "gpt-5.6-sol", effective_model="gpt-5.6-terra")
        self.assertEqual(result["reason"], "profile-over-ceiling")

    def test_codex_cheap_profile_cannot_silently_use_expensive_parent(self):
        result = self.route("codex", {"agent_type": "leo-cheap", "model": "gpt-6-astra"}, "gpt-6-astra")
        self.assertEqual(result["action"], "block")
        self.assertIn("gpt-6-luna", result["retry"])

    def test_codex_standard_profile_is_capped_to_cheap_parent_and_clears_effort_only_when_capped(self):
        cfg = {"codex": {"standard": {"model": "gpt-5.6-terra", "effort": "high"},
                         "premium": {"model": "gpt-6-astra", "effort": "xhigh"}}}
        capped = engine.route("codex", "spawn_agent", {"agent_type": "leo-standard", "model": "gpt-5.6-terra"},
                              "gpt-5.6-luna", config=cfg, catalog=self.catalog)
        self.assertEqual(capped["action"], "block")
        self.assertIn("gpt-5.6-luna", capped["retry"])
        self.assertNotIn("reasoning_effort", capped["retry"])

        # Configured expected == parent (not capped): effort MUST still be enforced!
        same_parent = engine.route("codex", "spawn_agent", {"agent_type": "leo-premium", "model": "gpt-6-astra"},
                                   "gpt-6-astra", config=cfg, catalog=self.catalog)
        self.assertEqual(same_parent["action"], "block")
        self.assertIn("reasoning_effort='xhigh'", same_parent["retry"])
        allowed = engine.route("codex", "spawn_agent",
                               {"agent_type": "leo-premium", "model": "gpt-6-astra", "reasoning_effort": "xhigh"},
                               "gpt-6-astra", config=cfg, catalog=self.catalog)
        self.assertEqual(allowed["action"], "allow")

    def test_codex_unknown_parent_does_not_force_leo_premium_to_gpt_6_astra(self):
        result = self.route("codex", {"agent_type": "leo-premium", "message": "x"}, None)
        self.assertEqual((result["action"], result["reason"]), ("allow", "parent-model-unavailable"))

    def test_opencode_never_requests_a_nonexistent_model_field(self):
        result = self.route("opencode", {"subagent_type": "general", "prompt": "Investigate"}, "gpt-5.6-sol")
        self.assertEqual((result["action"], result["reason"]), ("allow", "unconfigured-native-profile"))

    def test_hermes_control_action_is_not_a_spawn(self):
        result = self.route("hermes", {"action": "steer", "message": "Stop searching"}, "opus")
        self.assertEqual(result["reason"], "not-a-dispatch")

    def test_premium_defaults_and_parent_ceiling(self):
        claude = self.route("claude", {"subagent_type": "leo-premium"}, "opus")
        self.assertEqual((claude["action"], claude["updated_input"]), ("allow", None))
        capped = self.route("claude", {"subagent_type": "leo-premium"}, "haiku")
        self.assertEqual(capped["updated_input"]["model"], "haiku")
        codex = self.route("codex", {"agent_type": "leo-premium", "model": "gpt-6-astra"}, "gpt-6-astra")
        self.assertEqual(codex["action"], "allow")
        wrong = self.route("codex", {"agent_type": "leo-premium", "model": "gpt-6.1-sol"}, "gpt-6-astra")
        self.assertEqual(wrong["reason"], "tier-selection-required")
        self.assertIn("gpt-6-astra", wrong["retry"])
        capped_codex = self.route("codex", {"agent_type": "leo-premium", "model": "gpt-6.1-sol"}, "gpt-6.1-sol")
        self.assertEqual(capped_codex["action"], "allow")

    def test_a_codex_lens_is_held_to_the_standard_tier(self):
        cheap = self.route("codex", {"agent_type": "leo-lens", "model": "gpt-6-luna", "message": "x"}, "gpt-6-astra")
        self.assertEqual((cheap["action"], cheap["reason"]), ("block", "tier-selection-required"))
        self.assertIn("gpt-6.1-sol", cheap["retry"])
        standard = self.route("codex", {"agent_type": "leo-lens", "model": "gpt-6.1-sol", "message": "x"}, "gpt-6-astra")
        self.assertEqual(standard["action"], "allow")
        as_cheap = self.route("codex", {"agent_type": "leo-cheap", "model": "gpt-6-luna", "message": "x"}, "gpt-6-astra")
        self.assertEqual(as_cheap["action"], "allow")

    def test_only_owned_profiles_are_recognized(self):
        self.assertEqual(engine.tier_for("leos-agent:leo-runner"), "cheap")
        for name in ("leo-made-up", "other:leo-cheap", "path/leo-standard"):
            self.assertIsNone(engine.tier_for(name))


class ClaudeModelOrder(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads(pricing.BUNDLED.read_text())

    def route(self, args, parent, config=None, catalog=None):
        return engine.route("claude", "Agent", dict(args, prompt="Investigate"), parent,
                            config=config or {}, catalog=catalog or self.catalog)

    def test_an_agent_that_pins_its_own_model_is_never_upgraded(self):
        result = self.route({"subagent_type": "other-plugin:haiku-scanner"}, "claude-opus-5-5")
        self.assertEqual((result["action"], result["reason"]), ("allow", "agent-defined-model"))
        self.assertIsNone(result["updated_input"])
        within = self.route({"subagent_type": "other-plugin:haiku-scanner", "model": "haiku"}, "claude-opus-5-5")
        self.assertEqual((within["action"], within["reason"]), ("allow", "within-ceiling"))

    def test_an_explicit_model_over_the_parent_is_still_clamped_for_any_agent(self):
        result = self.route({"subagent_type": "other-plugin:haiku-scanner", "model": "opus"}, "claude-sonnet-5-5")
        self.assertEqual(result["action"], "correct")
        self.assertEqual(result["updated_input"]["model"], "sonnet")

    def test_an_unknown_parent_leaves_unoverridden_agents_untouched(self):
        for agent in ("general-purpose", "leos-agent:leo-cheap", None):
            with self.subTest(agent=agent):
                result = self.route({"subagent_type": agent} if agent else {}, None)
                self.assertEqual((result["action"], result["reason"], result["updated_input"]),
                                 ("allow", "parent-model-unavailable", None))

    def test_codex_parent_level_with_an_unknown_parent_is_not_given_the_standard_tier(self):
        result = engine.route("codex", "spawn_agent", {"message": "x"}, None, config={}, catalog=self.catalog)
        self.assertEqual((result["action"], result["reason"]), ("allow", "parent-model-unavailable"))

    def test_a_parent_without_an_alias_is_inherited_or_blocked_locally(self):
        catalog = with_mythos(self.catalog)
        explicit = self.route({"subagent_type": "general-purpose", "model": "opus"}, "claude-mythos-preview", catalog=catalog)
        self.assertEqual((explicit["action"], explicit["reason"]), ("correct", "over-ceiling"))
        self.assertNotIn("model", explicit["updated_input"])
        default = self.route({"subagent_type": "general-purpose"}, "claude-mythos-preview", catalog=catalog)
        self.assertEqual((default["action"], default["reason"]), ("allow", "inherits-parent"))
        pinned = self.route({"subagent_type": "leos-agent:leo-premium"}, "claude-mythos-preview", catalog=catalog)
        self.assertEqual(pinned["action"], "block")
        self.assertIn("Do the work locally", pinned["retry"])
        self.assertNotIn("leo-parent", pinned["retry"])

    def test_a_lens_keeps_cheap_and_standard_flexibility_and_never_exceeds_standard(self):
        reviewer = "claude-sonnet-5-5"
        for model in ("haiku", "sonnet"):
            with self.subTest(model=model):
                named = self.route({"subagent_type": "leos-agent:leo-lens", "model": model}, reviewer)
                self.assertEqual((named["action"], named["reason"], named["updated_input"]), ("allow", "within-ceiling", None))
        over = self.route({"subagent_type": "leos-agent:leo-lens", "model": "opus"}, reviewer)
        self.assertEqual((over["action"], over["reason"], over["updated_input"]["model"]), ("correct", "over-ceiling", "sonnet"))
        # Under an opus parent, an opus lens is capped to standard (sonnet).
        over_tier = self.route({"subagent_type": "leos-agent:leo-lens", "model": "opus"}, "claude-opus-5-5")
        self.assertEqual((over_tier["action"], over_tier["reason"], over_tier["updated_input"]["model"]),
                         ("correct", "tier-ceiling", "sonnet"))
        # Without a model and no override, leo-lens inherits untouched.
        unnamed = self.route({"subagent_type": "leos-agent:leo-lens"}, "claude-opus-5-5")
        self.assertEqual((unnamed["action"], unnamed["reason"], unnamed["updated_input"]), ("allow", "inherits-parent", None))
        configured = self.route({"subagent_type": "leos-agent:leo-lens"}, "claude-opus-5-5",
                                config={"claude": {"standard": {"model": "haiku", "effort": None}}})
        self.assertEqual((configured["action"], configured["updated_input"]["model"]), ("correct", "haiku"))

    def test_a_fork_runs_on_the_parent_and_is_never_corrected(self):
        for args in ({"subagent_type": "fork"}, {"subagent_type": "fork", "model": "opus"}):
            with self.subTest(args=args):
                result = self.route(args, "claude-sonnet-5-5")
                self.assertEqual((result["action"], result["reason"]), ("allow", "fork-inherits-parent"))
                self.assertIsNone(result["updated_input"])

    def test_bedrock_and_vertex_parents_cap_a_child_at_their_own_alias(self):
        for parent, alias in (("us.anthropic.claude-sonnet-4-5-20250929-v1:0", "sonnet"),
                              ("global.anthropic.claude-sonnet-4-5-20250929-v1:0[1m]", "sonnet"),
                              ("claude-sonnet-4-5@20250929", "sonnet"),
                              ("eu.anthropic.claude-haiku-4-5-20251001-v1:0", "haiku"),
                              ("claude-haiku-4-5@20251001", "haiku")):
            for args in ({"subagent_type": "general-purpose", "model": "opus"}, {"subagent_type": "leos-agent:leo-premium"}):
                with self.subTest(parent=parent, args=args):
                    result = self.route(args, parent)
                    self.assertEqual((result["action"], result["reason"]), ("correct", "over-ceiling"))
                    self.assertEqual(result["updated_input"]["model"], alias)
                    self.assertEqual(result["effective_model"], parent)


class ClaudeSubagentModelSetting(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads(pricing.BUNDLED.read_text())
        self.mythos = with_mythos(self.catalog)

    def route(self, args, parent, setting, catalog=None):
        return engine.route("claude", "Agent", dict(args, prompt="Investigate"), parent, config={},
                            catalog=catalog or self.catalog, default_model=setting)

    def test_unpinned_agents_run_on_the_setting(self):
        for args in ({"subagent_type": "general-purpose"}, {"subagent_type": "claude"}, {}):
            with self.subTest(args=args):
                result = self.route(args, "claude-opus-5-5", "haiku")
                self.assertEqual((result["action"], result["reason"], result["effective_model"]),
                                 ("allow", "subagent-model-setting", "haiku"))

    def test_agents_whose_definition_decides_ignore_the_setting(self):
        for agent in ("Explore", "Plan"):
            with self.subTest(agent=agent):
                result = self.route({"subagent_type": agent}, "claude-opus-5-5", "haiku")
                self.assertEqual((result["action"], result["reason"], result["updated_input"]),
                                 ("allow", "inherits-parent", None))
        cheap = self.route({"subagent_type": "leos-agent:leo-cheap"}, "claude-opus-5-5", "opus")
        self.assertEqual((cheap["action"], cheap["effective_model"], cheap["updated_input"]),
                         ("allow", "haiku", None))

    def test_a_setting_over_the_parent_is_capped_with_the_parents_alias(self):
        for parent in ("claude-sonnet-5-5", "us.anthropic.claude-sonnet-4-5-20250929-v1:0", "claude-sonnet-4-5@20250929"):
            with self.subTest(parent=parent):
                result = self.route({"subagent_type": "general-purpose"}, parent, "opus")
                self.assertEqual((result["action"], result["reason"], result["updated_input"]["model"]),
                                 ("correct", "over-ceiling", "sonnet"))

    def test_without_a_parent_alias_omitting_the_model_would_run_the_setting(self):
        for args in ({"subagent_type": "general-purpose"}, {"subagent_type": "general-purpose", "model": "opus"}):
            with self.subTest(args=args):
                result = self.route(args, "claude-mythos-preview", "opus", catalog=self.mythos)
                self.assertEqual((result["action"], result["reason"]), ("block", "unsupported-native-model"))
                self.assertIn("Do the work locally", result["retry"])
                self.assertNotIn("leo-parent", result["retry"])

    def test_a_lens_inherits_whatever_the_setting_says(self):
        for args in ({"subagent_type": "leos-agent:leo-lens"}, {"subagent_type": "leos-agent:leo-lens", "model": "opus"}):
            with self.subTest(args=args):
                result = self.route(args, "claude-mythos-preview", "opus", catalog=self.mythos)
                self.assertIn(result["action"], ("allow", "correct"))
                self.assertNotIn("model", result["updated_input"] or {})
                self.assertEqual(result["effective_model"], "claude-mythos-preview")


class LensStaysReadOnly(unittest.TestCase):
    WRITABLE_ADVICE = ("leo-parent", "parent-level native agent", "without the overriding native profile")
    TERRA = "openai/gpt-5.6-terra"

    def setUp(self):
        self.catalog = with_mythos(json.loads(pricing.BUNDLED.read_text()))

    def route(self, harness, args, parent, **kw):
        tool = engine.CAPABILITIES[harness]["tools"][0]
        return engine.route(harness, tool, dict(args, prompt="Lens: the auth paths"), parent, config={},
                            catalog=self.catalog, **kw)

    def assertKeepsTheLens(self, result, args, label):
        updated = result["updated_input"] or {}
        for key in ("subagent_type", "agent_type"):
            if key in args:
                self.assertEqual(updated.get(key, args[key]), args[key], label)
        for phrase in self.WRITABLE_ADVICE:
            self.assertNotIn(phrase, result.get("retry") or "", label)

    def test_the_lens_is_the_one_read_only_profile_and_its_definition_inherits(self):
        read_only, inheriting = set(), set()
        for path in sorted((ROOT / "agents").glob("*.md")):
            front = path.read_text(encoding="utf-8").split("---")[1]
            denied = re.search(r"(?m)^disallowedTools:(.*)$", front)
            if denied and {"Edit", "Write"} <= {tool.strip() for tool in denied.group(1).split(",")}:
                read_only.add(path.stem)
            if re.search(r"(?m)^model: inherit$", front) and engine.tier_for(path.stem) != "parent":
                inheriting.add(path.stem)
        self.assertEqual(read_only, {engine.LENS})
        self.assertEqual(inheriting, {engine.LENS})

    def test_claude_never_refuses_a_lens_or_moves_it(self):
        for parent in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-mythos-preview", None):
            for model in (None, "haiku", "sonnet", "opus", "fable"):
                for setting in (None, "opus"):
                    args = {"subagent_type": "leos-agent:leo-lens", **({"model": model} if model else {})}
                    label = "%s under %s, setting %s" % (model, parent, setting)
                    with self.subTest(label):
                        result = self.route("claude", args, parent, default_model=setting)
                        self.assertNotEqual(result["action"], "block", label)
                        self.assertKeepsTheLens(result, args, label)
                        if (result["price"] or {}).get("status") == "over-ceiling":
                            self.assertEqual(result["effective_model"], parent, label)

    def test_profile_harnesses_refuse_a_lens_over_the_parent_rather_than_swap_it(self):
        profiles = {"leo-lens": {"model": self.TERRA}, "leo-standard": {"model": self.TERRA}}
        cases = (
            ("opencode", {"subagent_type": "leo-lens"}, "openai/gpt-5.6-sol", {"native_profiles": profiles}),
            ("cursor", {"subagent_type": "leo-lens"}, "claude-haiku-4-5", {"effective_model": "claude-opus-5"}),
            ("codex", {"agent_type": "leo-lens", "model": "gpt-5.6-luna"}, "gpt-5.6-sol",
             {"effective_model": "gpt-5.6-terra"}),
        )
        for harness, args, parent, kw in cases:
            with self.subTest(harness=harness):
                result = self.route(harness, args, parent, **kw)
                self.assertEqual(result["action"], "block")
                self.assertIsNone(result["updated_input"])
                self.assertEqual(result["retry"], engine.LENS_REFUSED)
                self.assertKeepsTheLens(result, args, harness)

    def opencode2(self, args, parent="openai/gpt-5.6-sol", profiles=None):
        return engine.route("opencode", "subagent", args, parent, config={}, catalog=self.catalog,
                            native_profiles=profiles or {})

    def test_opencode_2_strips_variant_on_both_selected_and_parent(self):
        sol = "openai/gpt-5.6-sol"
        result = self.opencode2({"agent": "leo-cheap", "prompt": "x", "model": self.TERRA + "#high"},
                                parent=sol + "#low", profiles={"leo-cheap": {"model": None}})
        self.assertEqual((result["action"], result["reason"]), ("correct", "over-ceiling"))
        self.assertEqual(result["updated_input"]["model"], sol)
        self.assertEqual(result["effective_model"], sol)

    def test_opencode_2_routes_general_to_the_standard_profile_it_can_see(self):
        profiles = {"general": {"model": None}, "leo-standard": {"model": self.TERRA}}
        result = self.opencode2({"agent": "general", "prompt": "x"}, profiles=profiles)
        self.assertEqual(result["action"], "correct")
        self.assertEqual(result["updated_input"], {"agent": "leo-standard", "prompt": "x", "model": "openai/gpt-5.6-sol"})

    def test_over_ceiling_profiles_block_locally_without_leo_parent(self):
        profiles = {"leo-standard": {"model": self.TERRA}}
        blocked = self.route("opencode", {"subagent_type": "leo-standard"}, "openai/gpt-5.6-sol", native_profiles=profiles)
        self.assertEqual((blocked["action"], blocked["reason"]), ("block", "native-profile-over-ceiling"))
        self.assertIn("Do the work locally", blocked["retry"])
        self.assertNotIn("leo-parent", blocked["retry"])
