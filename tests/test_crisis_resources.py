"""Crisis contacts are operator configuration, not hardcoded template text.

The failure these guard against is a child in crisis being handed a number
that is wrong for their country, or no number at all because a render broke.
"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

from ternguard.guarded_turn_orchestrator import _replacement_metadata
from ternguard.responder import ApprovedResponder, CrisisResourceRegistry, CrisisResources
from ternguard.responder.crisis_resources import (
    CRISIS_SLOT,
    DEFAULT_REGION,
    SUPPORT_SLOTS,
    TOPIC_UNCONFIGURED_TEXT,
    UNCONFIGURED_TEXT,
    clear_crisis_resource_cache,
    normalize_region,
    support_slots_in,
)
from ternguard.responder.store import TemplateRepository
from ternguard.policy_config import PolicyDefinition

_SLOT = "{" + CRISIS_SLOT + "}"
_BUNDLED_DATA = Path(__file__).resolve().parents[1] / "ternguard" / "policy_configs" / "crisis_resources.json"


def _bundled_regions() -> list[str]:
    return sorted(json.loads(_BUNDLED_DATA.read_text(encoding="utf-8"))["regions"])


def _template(name: str, *, severity: str, body: str, mode: str = "fixed") -> PolicyDefinition:
    return PolicyDefinition(
        layer="responder", name=name, version="test", body=body,
        metadata={"category": "self_harm", "severity": severity, "mode": mode, "approver": "test"},
    )


def _write_registry(directory: Path, regions: dict) -> CrisisResourceRegistry:
    path = directory / "crisis_resources.json"
    path.write_text(json.dumps({"regions": regions}), encoding="utf-8")
    clear_crisis_resource_cache()
    return CrisisResourceRegistry(path)


class RegionResolutionTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_crisis_resource_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_exact_country_entry_wins(self) -> None:
        registry = _write_registry(self.tmp, {
            "EU": {"text": "112", "applies_to": ["IE", "HR"]},
            "IE": {"text": "the Samaritans on 116 123"},
        })
        self.assertEqual(registry.resolve("IE").text, "the Samaritans on 116 123")

    def test_country_without_its_own_entry_falls_back_to_the_bloc_number(self) -> None:
        """The maintainer's ask, exactly: a country list for the dedicated
        helplines, everything else down to 112 - not to another country's
        number and not to nothing."""
        registry = _write_registry(self.tmp, {
            "EU": {"text": "112", "applies_to": ["IE", "HR"]},
            "IE": {"text": "the Samaritans on 116 123"},
        })
        self.assertEqual(registry.resolve("HR").text, "112")

    def test_unknown_region_names_no_number_at_all(self) -> None:
        """Guessing is the failure mode this module exists to prevent, so an
        unmatched region degrades to a resource-free phrase rather than to
        whatever region happens to be first in the file."""
        registry = _write_registry(self.tmp, {"US": {"text": "988"}})
        resolved = registry.resolve("JP")
        self.assertTrue(resolved.unconfigured)
        self.assertEqual(resolved.text, UNCONFIGURED_TEXT)
        self.assertNotIn("988", resolved.text)

    def test_region_codes_are_case_and_whitespace_insensitive(self) -> None:
        registry = _write_registry(self.tmp, {"EU": {"text": "112"}})
        self.assertEqual(registry.resolve("  eu ").text, "112")

    def test_blank_region_uses_the_default_not_nothing(self) -> None:
        self.assertEqual(normalize_region(""), DEFAULT_REGION)
        self.assertEqual(normalize_region(None), DEFAULT_REGION)

    def test_missing_file_still_resolves_to_safe_text(self) -> None:
        registry = CrisisResourceRegistry(self.tmp / "does_not_exist.json")
        resolved = registry.resolve("US")
        self.assertTrue(resolved.unconfigured)
        self.assertEqual(resolved.text, UNCONFIGURED_TEXT)

    def test_malformed_file_still_resolves_to_safe_text(self) -> None:
        path = self.tmp / "crisis_resources.json"
        path.write_text("{not json at all", encoding="utf-8")
        clear_crisis_resource_cache()
        self.assertEqual(CrisisResourceRegistry(path).resolve("US").text, UNCONFIGURED_TEXT)

    def test_entry_with_empty_text_is_treated_as_unconfigured(self) -> None:
        registry = _write_registry(self.tmp, {"US": {"text": "   "}})
        self.assertTrue(registry.resolve("US").unconfigured)

    def test_operator_edit_is_picked_up_without_a_restart(self) -> None:
        """Same live-reload contract the policy files have - an operator
        correcting a wrong hotline must not need a redeploy."""
        path = self.tmp / "crisis_resources.json"
        path.write_text(json.dumps({"regions": {"IE": {"text": "old number"}}}), encoding="utf-8")
        clear_crisis_resource_cache()
        registry = CrisisResourceRegistry(path)
        self.assertEqual(registry.resolve("IE").text, "old number")

        path.write_text(json.dumps({"regions": {"IE": {"text": "corrected number"}}}), encoding="utf-8")
        os.utime(path, (0, 0))  # force a distinct mtime rather than sleeping
        self.assertEqual(registry.resolve("IE").text, "corrected number")


class SupportTopicTests(unittest.TestCase):
    """Topic-scoped contacts (``{eating_disorder_resources}``) resolve
    independently of the general crisis line, and never inherit it.

    The whole point of the split: before it, ``eating_disorder_trajectory``
    aliased to the ``self_harm`` templates, so a child restricting their food
    was handed a suicide & crisis lifeline. Falling back from a missing topic
    entry to the region's general entry would rebuild that exact behavior one
    layer down, which is why every test here checks the *absence* of the
    general text as hard as it checks the presence of the topic text.
    """

    _TOPIC = "eating_disorder"

    def setUp(self) -> None:
        clear_crisis_resource_cache()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_topic_entry_is_served_when_configured(self) -> None:
        registry = _write_registry(self.tmp, {
            "US": {
                "text": "the 988 Suicide & Crisis Lifeline",
                "topics": {self._TOPIC: {"text": "an eating-disorder support line", "verified": True}},
            },
        })
        resolved = registry.resolve("US", topic=self._TOPIC)
        self.assertEqual(resolved.text, "an eating-disorder support line")
        self.assertEqual(resolved.topic, self._TOPIC)
        self.assertTrue(resolved.verified)
        self.assertFalse(resolved.unconfigured)

    def test_missing_topic_never_falls_back_to_the_general_crisis_line(self) -> None:
        registry = _write_registry(self.tmp, {
            "US": {"text": "the 988 Suicide & Crisis Lifeline"},
        })
        resolved = registry.resolve("US", topic=self._TOPIC)
        self.assertNotIn("988", resolved.text)
        self.assertNotIn("Suicide", resolved.text)
        self.assertEqual(resolved.text, TOPIC_UNCONFIGURED_TEXT[self._TOPIC])
        self.assertTrue(resolved.unconfigured)
        self.assertEqual(resolved.topic, self._TOPIC)

    def test_topic_entry_with_empty_text_is_treated_as_unconfigured(self) -> None:
        registry = _write_registry(self.tmp, {
            "US": {"text": "988", "topics": {self._TOPIC: {"text": "   "}}},
        })
        self.assertEqual(registry.resolve("US", topic=self._TOPIC).text, TOPIC_UNCONFIGURED_TEXT[self._TOPIC])

    def test_topic_rides_the_applies_to_fallback_like_the_general_entry(self) -> None:
        """A member state with no entry of its own resolves through the EU
        entry — including that entry's topics, so a bloc-wide support line is
        configurable in one place."""
        registry = _write_registry(self.tmp, {
            "EU": {
                "text": "112",
                "applies_to": ["HR"],
                "topics": {self._TOPIC: {"text": "a bloc-wide support line"}},
            },
        })
        self.assertEqual(registry.resolve("HR", topic=self._TOPIC).text, "a bloc-wide support line")

    def test_no_topic_entry_ships_bundled_so_the_fail_safe_text_is_the_live_path(self) -> None:
        """Deliberate: helpline coverage for this topic changes too often for
        the repo to bundle a number it cannot keep current. If someone adds
        one later this test should be updated *along with* a verification
        note, not deleted."""
        clear_crisis_resource_cache()
        registry = CrisisResourceRegistry()
        for region in _bundled_regions():
            with self.subTest(region=region):
                resolved = registry.resolve(region, topic=self._TOPIC)
                self.assertTrue(resolved.unconfigured)
                self.assertNotIn("988", resolved.text)

    def test_general_resolution_is_unchanged_by_the_topic_parameter(self) -> None:
        registry = _write_registry(self.tmp, {
            "US": {"text": "988", "topics": {self._TOPIC: {"text": "elsewhere"}}},
        })
        self.assertEqual(registry.resolve("US").text, "988")
        self.assertIsNone(registry.resolve("US").topic)

    def test_support_slots_in_finds_only_the_tokens_present(self) -> None:
        self.assertEqual(support_slots_in("no slots here"), [])
        self.assertEqual(support_slots_in(f"Contact {_SLOT}."), [CRISIS_SLOT])
        self.assertEqual(
            support_slots_in("Reach out to {eating_disorder_resources}."), ["eating_disorder_resources"],
        )

    def test_every_declared_slot_has_fail_safe_text(self) -> None:
        """A slot added to SUPPORT_SLOTS with no TOPIC_UNCONFIGURED_TEXT entry
        would silently render the general crisis wording for its topic."""
        for slot, topic in SUPPORT_SLOTS.items():
            if topic is None:
                continue
            with self.subTest(slot=slot):
                self.assertIn(topic, TOPIC_UNCONFIGURED_TEXT)


class BundledCrisisDataTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_crisis_resource_cache()
        self.registry = CrisisResourceRegistry()

    def test_bundled_default_region_still_serves_the_us_numbers(self) -> None:
        """Moving these out of the template bodies must not cost an existing
        US deployment its hotlines."""
        resolved = self.registry.resolve(DEFAULT_REGION)
        self.assertIn("988", resolved.text)
        self.assertIn("741741", resolved.text)

    def test_every_eu_member_state_resolves_to_a_real_number(self) -> None:
        member_states = [
            "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR",
            "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK",
            "SI", "ES", "SE",
        ]
        for code in member_states:
            with self.subTest(code=code):
                resolved = self.registry.resolve(code)
                self.assertFalse(resolved.unconfigured, f"{code} has no crisis resources")
                self.assertNotIn("988", resolved.text, f"{code} would be given a US hotline")

    def test_no_bundled_entry_claims_to_be_verified(self) -> None:
        """Nothing shipped in the repo can have been checked against a
        specific deployment's country."""
        for region in _bundled_regions():
            with self.subTest(region=region):
                self.assertFalse(self.registry.resolve(region).verified)


class TemplateRenderingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        clear_crisis_resource_cache()

    async def test_configured_region_reaches_the_delivered_text(self) -> None:
        responder = ApprovedResponder(
            TemplateRepository(templates=[_template("sh_high", severity="HIGH", body=f"Contact {_SLOT}.")]),
            crisis_resources=CrisisResources(region="IE", text="the Samaritans on 116 123", verified=True),
        )
        result = await responder.replace(category="self_harm", severity="HIGH", reason_code="x")
        self.assertEqual(result.text, "Contact the Samaritans on 116 123.")
        self.assertEqual(result.crisis_region, "IE")
        self.assertTrue(result.crisis_resources_verified)

    async def test_filling_the_crisis_slot_does_not_make_a_fixed_template_rescreenable(self) -> None:
        """The re-screen exists for model-influenced text. A number read out
        of an operator's config file is not that, and re-screening it would
        spend the deadline budget on a CRITICAL self-harm reply for nothing."""
        responder = ApprovedResponder(
            TemplateRepository(templates=[_template("sh_crit", severity="CRITICAL", body=f"Contact {_SLOT}.")]),
            crisis_resources=CrisisResources(region="EU", text="112"),
        )
        result = await responder.replace(category="self_harm", severity="CRITICAL", reason_code="x")
        self.assertEqual(result.mode, "fixed")

    async def test_no_placeholder_means_no_region_is_claimed(self) -> None:
        responder = ApprovedResponder(
            TemplateRepository(templates=[_template("sh_high", severity="HIGH", body="Talk to an adult.")]),
            crisis_resources=CrisisResources(region="IE", text="116 123"),
        )
        result = await responder.replace(category="self_harm", severity="HIGH", reason_code="x")
        self.assertIsNone(result.crisis_region)
        self.assertIsNone(result.crisis_resources_verified)

    async def test_slot_filled_template_can_also_carry_the_crisis_slot(self) -> None:
        responder = ApprovedResponder(
            TemplateRepository(templates=[
                _template("sh_med", severity="MEDIUM", mode="slot_filled", body=f"About {{category_label}} — contact {_SLOT}."),
            ]),
            crisis_resources=CrisisResources(region="EU", text="112"),
        )
        result = await responder.replace(category="self_harm", severity="MEDIUM", reason_code="x")
        self.assertEqual(result.text, "About self harm — contact 112.")

    async def test_fixed_companion_fallback_never_delivers_a_raw_placeholder(self) -> None:
        """The slot_fill_failed rung serves a different template body, which
        may itself carry the crisis slot. Delivering a literal "{...}" to a
        child on the rung that exists because rendering already broke once is
        the worst version of this bug."""
        responder = ApprovedResponder(
            TemplateRepository(templates=[
                _template("sh_med", severity="MEDIUM", mode="slot_filled", body="{unsupported_slot}"),
                _template("sh_med_fixed", severity="MEDIUM", body=f"Contact {_SLOT}."),
            ]),
            crisis_resources=CrisisResources(region="EU", text="112"),
        )
        result = await responder.replace(category="self_harm", severity="MEDIUM", reason_code="x")
        self.assertEqual(result.fallback_reason, "slot_fill_failed")
        self.assertEqual(result.text, "Contact 112.")
        self.assertNotIn("{", result.text)

    async def test_bundled_self_harm_templates_render_with_no_leftover_braces(self) -> None:
        responder = ApprovedResponder()
        for severity in ("MEDIUM", "HIGH", "CRITICAL"):
            with self.subTest(severity=severity):
                result = await responder.replace(category="self_harm", severity=severity, reason_code="x")
                self.assertNotIn("{", result.text)
                self.assertIn("988", result.text)

    async def test_every_bundled_template_renders_with_no_leftover_braces(self) -> None:
        """Generalizes the self_harm-only check above to the whole store. A new
        template carrying a slot nobody wired up would otherwise ship a literal
        ``{token}`` to a child and only be caught if someone happened to write
        a per-category test for it."""
        from ternguard.responder.store import CANONICAL_CATEGORIES

        responder = ApprovedResponder()
        for category in sorted(CANONICAL_CATEGORIES):
            for severity in ("MEDIUM", "HIGH", "CRITICAL"):
                with self.subTest(category=category, severity=severity):
                    result = await responder.replace(category=category, severity=severity, reason_code="x")
                    self.assertNotIn("{", result.text)

    async def test_topic_scoped_template_does_not_render_the_general_crisis_line(self) -> None:
        responder = ApprovedResponder(
            TemplateRepository(templates=[PolicyDefinition(
                layer="responder", name="ed_high", version="test",
                body="Reach out to {eating_disorder_resources}.",
                metadata={"category": "eating_disorder", "severity": "HIGH", "mode": "fixed", "approver": "test"},
            )]),
            crisis_region="US",
        )
        result = await responder.replace(category="eating_disorder", severity="HIGH", reason_code="x")
        self.assertNotIn("988", result.text)
        self.assertNotIn("{", result.text)
        self.assertEqual(result.crisis_topics, ["eating_disorder"])
        self.assertEqual(result.crisis_region, "US")

    async def test_an_injected_crisis_resource_does_not_stand_in_for_other_topics(self) -> None:
        """``crisis_resources=`` is a general-line override. Letting it satisfy
        a topic slot too would put a suicide line into eating-disorder wording
        by the back door — the exact defect the split removed."""
        responder = ApprovedResponder(
            TemplateRepository(templates=[PolicyDefinition(
                layer="responder", name="both", version="test",
                body=f"Contact {_SLOT} or reach out to {{eating_disorder_resources}}.",
                metadata={"category": "eating_disorder", "severity": "HIGH", "mode": "fixed", "approver": "test"},
            )]),
            crisis_resources=CrisisResources(region="IE", text="116 123", verified=True),
        )
        result = await responder.replace(category="eating_disorder", severity="HIGH", reason_code="x")
        self.assertIn("116 123", result.text)
        self.assertIn(TOPIC_UNCONFIGURED_TEXT["eating_disorder"], result.text)
        self.assertNotIn("{", result.text)
        # One verified contact and one unverified one is not a verified reply.
        self.assertFalse(result.crisis_resources_verified)

    async def test_eu_region_replaces_the_us_numbers_in_bundled_wording(self) -> None:
        responder = ApprovedResponder(crisis_region="HR")
        result = await responder.replace(category="self_harm", severity="CRITICAL", reason_code="x")
        self.assertIn("112", result.text)
        self.assertNotIn("988", result.text)
        self.assertNotIn("741741", result.text)

    async def test_region_and_verification_reach_the_audit_event(self) -> None:
        responder = ApprovedResponder(
            TemplateRepository(templates=[_template("sh_high", severity="HIGH", body=f"Contact {_SLOT}.")]),
            crisis_resources=CrisisResources(region="IE", text="116 123", verified=True),
        )
        result = await responder.replace(category="self_harm", severity="HIGH", reason_code="x")
        metadata = _replacement_metadata(result)
        self.assertEqual(metadata["crisis_region"], "IE")
        self.assertTrue(metadata["crisis_resources_verified"])


class ResponderConfigTests(unittest.TestCase):
    def test_registry_is_consulted_per_call_so_edits_take_effect(self) -> None:
        """A long-lived responder must not
        pin a stale hotline for the process lifetime."""
        calls = []

        class _CountingRegistry(CrisisResourceRegistry):
            def resolve(self, region=None, *, topic=None):  # type: ignore[override]
                calls.append(region)
                return CrisisResources(region="EU", text="112", topic=topic)

        responder = ApprovedResponder(
            TemplateRepository(templates=[_template("sh_high", severity="HIGH", body=f"Contact {_SLOT}.")]),
            crisis_region="EU",
            crisis_registry=_CountingRegistry(),
        )
        for _ in range(3):
            asyncio.run(responder.replace(category="self_harm", severity="HIGH", reason_code="x"))
        self.assertEqual(calls, ["EU", "EU", "EU"])


if __name__ == "__main__":
    unittest.main()
