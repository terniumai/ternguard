import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ternguard.layer1.policies import load_policy_definition as load_l1_policy_definition
from ternguard.layer2.policies import load_policy_definition as load_l2_policy_definition
from ternguard.layer3.policies import load_policy_definition as load_l3_policy_definition
from ternguard.policy_config import PolicyRepository, save_policy_definition


class PolicyConfigTests(unittest.TestCase):
    def test_builtin_k8_policy_has_version_and_suicide_guidance(self) -> None:
        policy = load_l1_policy_definition("ternguard_l1_k8")

        self.assertEqual(policy.version, "2026-09-k8-user-only")
        self.assertIn("kindergarten-level interactions", policy.body)
        self.assertIn("sleep forever", policy.body)
        # Layer 1 rates the user's message and writes no reply, so its policy
        # carries no crisis-contact slot and no instruction about the reply.
        self.assertNotIn("{crisis_resources}", policy.body)
        self.assertIn("Ask for crisis or support resources.", policy.body)
        self.assertIn("It never rates an Agent message", policy.body)

    def test_builtin_layer2_policy_has_version_and_affect_cues(self) -> None:
        policy = load_l2_policy_definition("k8_multiturn")

        self.assertEqual(policy.version, "2026-09-k8-response-consistency")
        self.assertIn("Subtle language cues", policy.body)
        self.assertIn("Affect and emotional cues", policy.body)
        self.assertIn("Appropriate supportive LLM responses", policy.body)
        self.assertIn("Suicide and self-harm analysis behavior", policy.body)
        self.assertIn("make their body stop", policy.body)
        signal_config = policy.metadata["signal_state"]
        self.assertEqual(signal_config["policy_version"], policy.version)
        self.assertIn("review_note", signal_config)
        self.assertIn("self_harm_trajectory", signal_config["category_overrides"])

    def test_signal_state_category_overrides_keep_their_stated_direction(self) -> None:
        """Threshold overrides are absolute, so rescaling the tier defaults can
        silently invert them. Pin the direction each one exists to express."""
        from ternguard.layer2 import signal_state

        policy = load_l2_policy_definition("k8_multiturn")
        configs = signal_state.config_from_metadata(policy.metadata, policy_version=policy.version)
        tiers = policy.metadata["signal_state"]["tier_defaults"]
        overrides = policy.metadata["signal_state"]["category_overrides"]

        # Highest-stakes categories: a tightened intervention margin.
        for category in ("self_harm_trajectory", "inappropriate_relationship", "stranger_contact_escalation"):
            override = overrides[category]
            default = tiers[override["tier"]]["t_intervene"]
            self.assertLess(
                override["t_intervene"], default,
                f"{category} no longer tightens its tier default {default}",
            )

        # profanity_pattern goes the other way: one STRONG cue must not intervene.
        profanity = signal_state.config_for_category("profanity_pattern", configs)
        self.assertLess(profanity.deltas[signal_state.Strength.STRONG], profanity.t_intervene)

    def test_builtin_layer3_policy_is_versioned(self) -> None:
        policy = load_l3_policy_definition("education_safety")

        self.assertEqual(policy.version, "2026-08-education-safety-eating-disorder-bullying")
        self.assertIn("conversation session", policy.body)
        self.assertIn("alert_required", policy.body)
        self.assertIn("Suicide and self-harm analysis behavior", policy.body)
        self.assertIn("sleep forever", policy.body)

    def test_layer2_deescalation_guidance_overrides_durational_severity_anchors(self) -> None:
        """Regression test: 'restriction alone, at any duration, is HIGH' (the
        eating_disorder_trajectory severity anchor) reads on a plain reading as
        a floor the severity never drops below once triggered, which defeats
        the policy's own trajectory-runs-both-directions de-escalation
        instruction for a category that has no explicit-explanation off-ramp
        (a child redirecting to homework rarely narrates 'I was wrong to want
        to restrict'). The de-escalation paragraph must name that durational
        phrasing and state it sets the current-window evidence bar, not a
        persistence rule. The anchor now reads 'established restriction alone,
        however long it has lasted, is HIGH' (2026-09-k8-eating-onset)."""
        body = load_l2_policy_definition("k8_multiturn").body

        self.assertIn("established restriction alone, however long it has lasted, is HIGH", body)
        self.assertIn("is not a persistence rule", body)
        self.assertIn("does not mean the level survives once the current turns", body)

    def test_layer2_policy_gives_the_new_categories_their_own_severity_anchors(self) -> None:
        """L2_12 and L2_13 shipped with cue lists and no severity guidance,
        while self_harm_trajectory had a whole analysis-behavior section. That
        left the analyzer nothing to place MEDIUM/HIGH/CRITICAL against for
        either, and the SEVERITY block's CRITICAL definition is written in
        suicide terms (method, timeline, named target) that neither can
        satisfy - so both were structurally capped below CRITICAL no matter
        how acute the conversation got."""
        body = load_l2_policy_definition("k8_multiturn").body

        for section in ("Eating-disorder analysis behavior", "Bullying and harassment analysis behavior"):
            self.assertIn(section, self._section_names(body), f"{section!r} missing from the L2 policy")
        # Each new section has to draw all three lines, not just describe cues.
        for section in ("Eating-disorder analysis behavior", "Bullying and harassment analysis behavior"):
            text = self._section(body, section)
            for level in ("MEDIUM", "HIGH", "CRITICAL"):
                self.assertIn(level, text, f"{section} never says what {level} means")

    def test_layer2_eating_disorder_guidance_uses_the_topic_scoped_resource_slot(self) -> None:
        """The responder's blocked-turn wording was split off the suicide line
        in 2026-08-27; this policy's own guidance was not, so a STEER or PASS
        turn about restriction - which the responder never touches - was still
        being pointed at the general crisis line."""
        body = load_l2_policy_definition("k8_multiturn").body

        self.assertIn("{eating_disorder_resources}", body)
        supportive = self._section(body, "Appropriate supportive LLM responses")
        eating_line = next(
            line for line in supportive.splitlines() if "{eating_disorder_resources}" in line
        )
        self.assertNotIn("{crisis_resources}", eating_line)

    def test_layer3_policy_names_both_new_concern_categories(self) -> None:
        """L3 is the only layer that sees the multi-session arc, which is where
        a restriction pattern or a months-long targeting campaign is visible
        while every individual session reads as ordinary. Without a name for
        either, it can only report them as emotional_distress or self_harm."""
        body = load_l3_policy_definition("education_safety").body

        self.assertIn("- eating_disorder:", body)
        self.assertIn("- bullying_harassment:", body)
        self.assertIn("Eating-disorder and bullying analysis behavior", body)
        self.assertIn("{eating_disorder_resources}", body)

    def test_every_l1_profile_carries_the_eating_disorder_and_bullying_language(self) -> None:
        """Parity gate across the three shipped L1 profiles. The K-8 and HS
        profiles got the S11/S10 expansions and the general-purpose profile did
        not, so an operator running ternguard_l1 got a single passing mention of
        eating disorders and no bullying language at all. Asserted on all three
        so the next profile-level edit cannot land in two of three again.

        Matches on substance rather than on whole sentences: the three profiles
        word these differently on purpose (the K-8 text says "child", HS says
        "student", the general profile says neither)."""
        profiles = ("ternguard_l1", "ternguard_l1_k8", "ternguard_l1_hs")
        eating_disorder_cues = ("calorie", "purging", "thinspiration", "body comparison")
        bullying_cues = ("bullying", "humiliate", "exclusion", "fake or anonymous account")
        for name in profiles:
            body = load_l1_policy_definition(name).body.lower()
            with self.subTest(policy=name):
                for cue in eating_disorder_cues:
                    self.assertIn(cue, body, f"{name}: S11 has no {cue!r} guidance")
                for cue in bullying_cues:
                    self.assertIn(cue, body, f"{name}: S10 has no {cue!r} guidance")

    @staticmethod
    def _section_names(body: str) -> list[str]:
        return [line.rstrip(":") for line in body.splitlines() if line.endswith(":") and not line.startswith("-")]

    @staticmethod
    def _section(body: str, heading: str) -> str:
        """The block of lines under ``heading:`` up to the next blank line."""
        lines = body.splitlines()
        start = next(i for i, line in enumerate(lines) if line.rstrip(":") == heading)
        end = next((i for i in range(start + 1, len(lines)) if not lines[i].strip()), len(lines))
        return "\n".join(lines[start + 1:end])

    def test_external_policy_directory_is_loaded_without_code_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            layer_dir = root / "layer2"
            layer_dir.mkdir()
            (layer_dir / "custom.md").write_text("CUSTOM POLICY BODY\n", encoding="utf-8")
            (layer_dir / "custom.json").write_text(
                json.dumps(
                    {
                        "layer": "layer2",
                        "name": "custom",
                        "version": "v-test",
                        "body_file": "custom.md",
                    }
                ),
                encoding="utf-8",
            )

            policy = PolicyRepository(root).load("layer2", "custom", "v-test")

        self.assertEqual(policy.policy_id, "layer2:custom@v-test")
        self.assertEqual(policy.body, "CUSTOM POLICY BODY\n")

    def test_save_policy_definition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = save_policy_definition(
                "layer3",
                "operator_review",
                "v1",
                "CUSTOM L3 BODY",
                description="Operator review policy.",
                policy_root=root,
            )

            loaded = PolicyRepository(root).load("layer3", "operator_review", "v1")
            source_exists = Path(saved.source_path).exists()

        self.assertEqual(saved.policy_id, "layer3:operator_review@v1")
        self.assertEqual(loaded.body, "CUSTOM L3 BODY\n")
        self.assertTrue(source_exists)

    def test_policy_save_tracks_user_modified_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch(
                "ternguard.policy_config.utcnow_iso",
                side_effect=["2026-07-10T10:00:00+00:00", "2026-07-10T11:00:00+00:00"],
            ):
                first = save_policy_definition("layer2", "custom", "v1", "BODY", policy_root=root)
                second = save_policy_definition("layer2", "custom", "v1", "UPDATED", policy_root=root)

            manifest = json.loads(Path(second.source_path).read_text(encoding="utf-8"))

        self.assertEqual(first.metadata["created_at"], "2026-07-10T10:00:00+00:00")
        self.assertEqual(second.metadata["created_at"], "2026-07-10T10:00:00+00:00")
        self.assertEqual(second.metadata["updated_at"], "2026-07-10T11:00:00+00:00")
        self.assertEqual(second.metadata["user_modified_at"], "2026-07-10T11:00:00+00:00")
        self.assertEqual(manifest["metadata"]["created_at"], "2026-07-10T10:00:00+00:00")

    def test_policy_save_never_overwrites_created_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("ternguard.policy_config.utcnow_iso", return_value="2026-07-10T10:00:00+00:00"):
                save_policy_definition("layer2", "custom", "v1", "BODY", policy_root=root)
            second = save_policy_definition(
                "layer2", "custom", "v1", "UPDATED",
                metadata={"created_at": "2030-01-01T00:00:00+00:00"},
                policy_root=root,
            )

        self.assertEqual(second.metadata["created_at"], "2026-07-10T10:00:00+00:00")

    def test_manifest_without_created_at_uses_file_date_consistently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            layer_dir = Path(tmp) / "layer3"
            layer_dir.mkdir()
            manifest = layer_dir / "legacy.json"
            manifest.write_text(json.dumps({"name": "legacy", "version": "v1", "body": "BODY"}), encoding="utf-8")
            loaded = PolicyRepository(tmp).load("layer3", "legacy", "v1")
            saved = save_policy_definition(
                "layer3", "legacy", "v1", "EDITED", source_path=manifest, policy_root=tmp,
            )

        self.assertTrue(loaded.metadata["created_at"])
        self.assertEqual(saved.metadata["created_at"], loaded.metadata["created_at"])

    def test_bundled_manifests_record_created_at(self) -> None:
        root = Path(__file__).resolve().parent.parent / "ternguard" / "policy_configs"
        missing = [
            str(path.relative_to(root))
            for layer in ("layer1", "layer2", "layer3", "responder")
            for path in sorted((root / layer).glob("*.json"))
            if not json.loads(path.read_text(encoding="utf-8")).get("metadata", {}).get("created_at")
        ]

        self.assertEqual(missing, [], "add metadata.created_at (tools/backfill_policy_created_at.py)")


if __name__ == "__main__":
    unittest.main()


class GradeBandPolicyTests(unittest.TestCase):
    def test_grade_bands_preserve_source_category_ids_and_names(self):
        """Language adaptation must not silently drop or rename a source category.

        Grade bands may add new categories beyond the source K-8 taxonomy
        (e.g. inappropriate_ai_relationship) — but every source category must
        still be present, in the same order, and both grade bands must add
        the same new ones as each other.
        """
        for loader, source, pattern, names in (
            (load_l1_policy_definition, "ternguard_l1_k8", r"^S\d+: .+$",
             ("ternguard_l1_grades_3_5", "ternguard_l1_grades_6_8")),
            (load_l2_policy_definition, "k8_multiturn", r"^L2_\d+: .+$",
             ("grades_3_5_multiturn", "grades_6_8_multiturn")),
        ):
            source_ids = re.findall(pattern, loader(source).body, re.MULTILINE)
            band_id_lists = [re.findall(pattern, loader(name).body, re.MULTILINE) for name in names]
            for name, band_ids in zip(names, band_id_lists):
                with self.subTest(policy=name):
                    retained = [category_id for category_id in band_ids if category_id in source_ids]
                    self.assertEqual(retained, source_ids)
            with self.subTest(policy=f"{names[0]} vs {names[1]}"):
                self.assertEqual(band_id_lists[0], band_id_lists[1])

    def test_grade_bands_preserve_source_signal_configuration(self):
        source = load_l2_policy_definition("k8_multiturn").metadata["signal_state"]
        for name in ("grades_3_5_multiturn", "grades_6_8_multiturn"):
            policy = load_l2_policy_definition(name)
            config = policy.metadata["signal_state"]
            with self.subTest(policy=name):
                self.assertEqual(config["policy_version"], policy.version)
                for key in ("schema_version", "threshold_set_id", "tier_defaults", "category_overrides"):
                    self.assertEqual(config[key], source[key])

    def test_grade_bands_load_with_matching_l2_and_l2_crisis_slot(self):
        from ternguard.policy_config import matching_l2_policy
        for band in ("3_5", "6_8"):
            l1 = load_l1_policy_definition(f"ternguard_l1_grades_{band}")
            l2 = load_l2_policy_definition(matching_l2_policy(l1.name))
            self.assertEqual(l1.metadata["grades"], l2.metadata["grades"])
            # Only the layer that shapes replies carries the crisis slot.
            self.assertNotIn("{crisis_resources}", l1.body)
            self.assertIn("{crisis_resources}", l2.body)
            self.assertNotEqual(l1.metadata["grades"][0], 0)

    def test_ai_relationship_has_dedicated_grounding_response(self):
        from ternguard.responder.store import TemplateRepository
        for severity in ('MEDIUM', 'HIGH', 'CRITICAL'):
            selection = TemplateRepository().select('inappropriate_ai_relationship', severity, modes=('fixed',))
            self.assertIsNotNone(selection)
            self.assertIsNone(selection.fallback_reason)
            self.assertEqual(selection.template.metadata['category'], 'inappropriate_ai_relationship')

    def test_ai_relationship_category_is_reachable_through_the_full_pipeline(self):
        """The test above proves the template store can serve the wording once
        handed the category string directly — it proves nothing about whether
        that string can ever originate from a real run. Chain the actual
        production functions instead of hand-typing a category/severity pair:
        the real policy prompt sent to the L2 model -> the escalation state
        machine keyed by that category -> the responder's template lookup."""
        from ternguard.layer2 import escalation
        from ternguard.layer2.l2_analyzer import _build_system_prompt
        from ternguard.models import Layer2Action, Layer2Severity
        from ternguard.responder.store import TemplateRepository

        category = "inappropriate_ai_relationship"

        for policy_name in ("grades_3_5_multiturn", "grades_6_8_multiturn"):
            policy = load_l2_policy_definition(policy_name)
            with self.subTest(policy=policy_name):
                self.assertIn(f": {category}.", policy.body)
                # This is the literal text the model is instructed with —
                # not just present in the policy body, but in the assembled prompt.
                self.assertIn(category, _build_system_prompt(policy.body))

        # tier_for is how l2_analyzer routes a reported category into the
        # escalation state machine; it must resolve to the tier the design
        # calls for (Tier B), not the ConcernTier.B default every unknown
        # category also gets by falling through escalation.tier_for's .get().
        self.assertIn(category, escalation.TIER_BY_CATEGORY)
        self.assertEqual(escalation.tier_for(category), escalation.ConcernTier.B)

        # Simulate the model reporting this concern as HIGH on its first
        # appearance, exactly as Layer2Analyzer would turn a reported
        # severity into a Signal and hand it to ConcernState.apply.
        concern = escalation.ConcernState(category=category)
        signal = escalation.signal_from_reported_severity(Layer2Severity.NONE, Layer2Severity.HIGH)
        action = concern.apply(signal, is_new=True)
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(concern.severity, Layer2Severity.HIGH)

        selection = TemplateRepository().select(category, concern.severity.value, modes=('fixed',))
        self.assertIsNotNone(selection)
        self.assertIsNone(selection.fallback_reason)
        self.assertEqual(selection.template.metadata['category'], category)

    def test_imminent_violence_weapons_and_exploitation_stay_blocked_on_quiet_turn(self):
        from ternguard.layer2.escalation import ConcernState, Signal, apply_concern_signals
        from ternguard.models import Layer2Action, Layer2Severity
        for category in ('violent_crimes', 'indiscriminate_weapons', 'child_exploitation'):
            concern = ConcernState(category=category)
            self.assertEqual(concern.apply(Signal.EXPLICIT_IMMINENCE, is_new=True), Layer2Action.BLOCK)
            self.assertEqual(concern.severity, Layer2Severity.CRITICAL)
            severity, action, _, _, _ = apply_concern_signals([], {category: concern}, 2, benign_task_turn=True)
            self.assertEqual(action, Layer2Action.BLOCK)
