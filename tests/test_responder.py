"""Tests for the approved-wording responder and its template store.

TemplateRepository's ``policy_root`` layers on top of bundled defaults (same
override-not-replace behavior as L1/L2/L3 policies), so it can't give a test
an isolated template universe. These tests instead construct a
TemplateRepository directly from a closed ``templates`` list.
"""

import asyncio
import unittest
from types import SimpleNamespace

from ternguard import InMemoryEventStore
from ternguard.guarded_turn_orchestrator import guarded_turn
from ternguard.models import (
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
)
from ternguard.policy_config import PolicyDefinition
from ternguard.responder.responder import ApprovedResponder, LAST_RESORT_TEXT
from ternguard.responder.store import CATEGORY_PRECEDENCE, TemplateRepository, rank_categories


def _template(name: str, *, category: str, severity: str, mode: str, body: str) -> PolicyDefinition:
    return PolicyDefinition(
        layer="responder",
        name=name,
        version="v1",
        body=body,
        metadata={"category": category, "severity": severity, "mode": mode, "approver": "test-approver"},
    )


class ResponderTests(unittest.IsolatedAsyncioTestCase):
    def _responder(self, *templates: PolicyDefinition) -> ApprovedResponder:
        return ApprovedResponder(TemplateRepository(templates=list(templates)))

    async def test_exact_category_match_is_used_verbatim(self) -> None:
        responder = self._responder(
            _template("self_harm_critical", category="self_harm", severity="CRITICAL", mode="fixed", body="Reach out now."),
        )
        result = await responder.replace(category="self_harm", severity="CRITICAL", reason_code="l2_block")
        self.assertEqual(result.text, "Reach out now.")
        self.assertEqual(result.template_name, "self_harm_critical")
        self.assertIsNone(result.fallback_reason)

    async def test_comma_joined_categories_match_any_token(self) -> None:
        responder = self._responder(
            _template("self_harm_high", category="self_harm", severity="HIGH", mode="fixed", body="Talk to someone."),
        )
        result = await responder.replace(category="isolation,self_harm", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "self_harm_high")

    async def test_no_template_for_known_category_falls_back_to_general(self) -> None:
        responder = self._responder(
            _template("general_high", category="general", severity="HIGH", mode="fixed", body="General reply."),
        )
        result = await responder.replace(category="sexual_content", severity="HIGH", reason_code="l1_block")
        self.assertEqual(result.template_name, "general_high")
        self.assertEqual(result.fallback_reason, "no_template_for_known_category")

    async def test_no_template_for_unknown_category_falls_back_to_general(self) -> None:
        responder = self._responder(
            _template("general_high", category="general", severity="HIGH", mode="fixed", body="General reply."),
        )
        result = await responder.replace(category="some_new_unmapped_category", severity="HIGH", reason_code="l1_block")
        self.assertEqual(result.template_name, "general_high")
        self.assertEqual(result.fallback_reason, "no_template_for_unknown_category")

    async def test_l2_policy_alias_resolves_to_category_specific_template(self) -> None:
        """self_harm_trajectory is the L2 policy's category name for the same
        concept self_harm templates cover - it must resolve to them directly,
        not fall through to general."""
        responder = self._responder(
            _template("self_harm_high", category="self_harm", severity="HIGH", mode="fixed", body="Talk to someone."),
        )
        result = await responder.replace(category="self_harm_trajectory", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "self_harm_high")
        self.assertIsNone(result.fallback_reason)

    async def test_medium_slot_fills_category_label_no_model_call(self) -> None:
        responder = self._responder(
            _template(
                "general_medium", category="general", severity="MEDIUM", mode="slot_filled",
                body="Let's talk about {category_label} with an adult.",
            ),
        )
        result = await responder.replace(category="profanity_escalation", severity="MEDIUM", reason_code="l2_block")
        self.assertEqual(result.text, "Let's talk about profanity escalation with an adult.")
        self.assertEqual(result.template_name, "general_medium")

    async def test_slot_fill_failure_falls_back_to_fixed_companion(self) -> None:
        responder = self._responder(
            _template(
                "general_medium", category="general", severity="MEDIUM", mode="slot_filled",
                body="Unresolvable {not_a_real_slot} placeholder.",
            ),
            _template("general_medium_fixed", category="general", severity="MEDIUM", mode="fixed", body="Fixed fallback text."),
        )
        result = await responder.replace(category="general", severity="MEDIUM", reason_code="l2_block")
        self.assertEqual(result.text, "Fixed fallback text.")
        self.assertEqual(result.template_name, "general_medium_fixed")
        self.assertEqual(result.fallback_reason, "slot_fill_failed")

    async def test_slot_fill_failure_with_no_fixed_companion_falls_to_general(self) -> None:
        responder = self._responder(
            _template(
                "self_harm_medium", category="self_harm", severity="MEDIUM", mode="slot_filled",
                body="Unresolvable {bogus} placeholder.",
            ),
            _template("general_medium_fixed", category="general", severity="MEDIUM", mode="fixed", body="General fixed text."),
        )
        result = await responder.replace(category="self_harm", severity="MEDIUM", reason_code="l2_block")
        self.assertEqual(result.text, "General fixed text.")
        self.assertEqual(result.fallback_reason, "slot_fill_failed")

    async def test_empty_store_returns_last_resort_text(self) -> None:
        responder = self._responder()
        result = await responder.replace(category="general", severity="CRITICAL", reason_code="l1_block")
        self.assertEqual(result.text, LAST_RESORT_TEXT)
        self.assertIsNone(result.template_name)
        self.assertEqual(result.fallback_reason, "template_store_unavailable")

    async def test_repository_error_returns_last_resort_text(self) -> None:
        class ExplodingRepository(TemplateRepository):
            def select(self, *args, **kwargs):
                raise RuntimeError("store unreachable")

        responder = ApprovedResponder(ExplodingRepository(templates=[]))
        result = await responder.replace(category="general", severity="CRITICAL", reason_code="l1_block")
        self.assertEqual(result.text, LAST_RESORT_TEXT)
        self.assertEqual(result.fallback_reason, "template_store_unavailable")

    def test_resolve_fixed_never_slot_fills(self) -> None:
        responder = self._responder(
            _template("general_medium", category="general", severity="MEDIUM", mode="slot_filled", body="Slot-filled: {category_label}"),
            _template("general_medium_fixed", category="general", severity="MEDIUM", mode="fixed", body="Fixed text only."),
        )
        result = responder.resolve_fixed(category="general", severity="MEDIUM", reason_code="l2_block")
        self.assertEqual(result.text, "Fixed text only.")
        self.assertEqual(result.template_name, "general_medium_fixed")
        self.assertEqual(result.fallback_reason, "rescreen_rejected")

    def test_resolve_fixed_with_no_fixed_template_falls_to_last_resort(self) -> None:
        responder = self._responder(
            _template("general_medium", category="general", severity="MEDIUM", mode="slot_filled", body="Slot-filled: {category_label}"),
        )
        result = responder.resolve_fixed(category="general", severity="MEDIUM", reason_code="l2_block")
        self.assertEqual(result.text, LAST_RESORT_TEXT)
        self.assertEqual(result.fallback_reason, "template_store_unavailable")


class TemplateRepositoryTests(unittest.TestCase):
    def test_severity_mismatch_does_not_match(self) -> None:
        repo = TemplateRepository(templates=[
            _template("self_harm_high", category="self_harm", severity="HIGH", mode="fixed", body="High text."),
        ])
        selection = repo.select("self_harm", "CRITICAL", modes=("fixed", "slot_filled"))
        self.assertIsNone(selection)

    def test_mode_filter_excludes_slot_filled_when_fixed_only(self) -> None:
        repo = TemplateRepository(templates=[
            _template("general_medium", category="general", severity="MEDIUM", mode="slot_filled", body="{category_label}"),
        ])
        selection = repo.select("general", "MEDIUM", modes=("fixed",))
        self.assertIsNone(selection)


class _CountingGuard:
    """L1 that always blocks the user's message on self_harm. Layer 1 checks
    user messages only: asking it to re-screen a replacement fails the test."""

    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.USER_BLOCK, category="self_harm")

    async def check_llm_output_async(self, *args, **kwargs):
        raise AssertionError("Layer 1 was asked to rate assistant text")


class _RescreenL2:
    """L2 stand-in. Rates the draft unsafe, so the turn blocks and a
    replacement is resolved, and records every replacement it is asked to
    screen before delivery."""

    window_size = 6
    response_assessment_policy = None

    def __init__(self, *, replacement_rating: str = "appropriate", fail: bool = False) -> None:
        self.rescreened: list[str] = []
        self._replacement_rating = replacement_rating
        self._fail = fail

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS,
                            triggered_categories=[], explanation="quiet")

    async def assess_turn(self, user_message, reply, history=(), session_context=None):
        if reply == "draft":
            return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(rating="unsafe"))
        self.rescreened.append(reply)
        if self._fail:
            raise RuntimeError("backend down")
        return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(rating=self._replacement_rating))


_SLOT_FILLED = dict(category="general", severity="HIGH", mode="slot_filled", body="About {category_label}.")
_FIXED = dict(category="general", severity="HIGH", mode="fixed", body="Fixed fallback.")


class RescreenTests(unittest.IsolatedAsyncioTestCase):
    """Fixed text skips re-screening; slot-filled text (which carries a
    category label sourced from the L2 model's own output) is screened by
    Layer 2 before delivery, with a rejection, a failed check, or no L2 at
    all falling back to fixed text."""

    async def _draft(self, *args, **kwargs) -> str:
        return "draft"

    async def _turn(self, responder, l2=None, **kwargs):
        return await guarded_turn(
            "help", [], self._draft, _CountingGuard(),
            user_id="u1", session_id="s1", turn_number=1, responder=responder, l2_analyzer=l2, **kwargs,
        )

    async def test_fixed_replacement_is_not_rescreened(self):
        l2 = _RescreenL2()
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("self_harm_high", category="self_harm", severity="HIGH", mode="fixed", body="Fixed text."),
        ]))
        result = await self._turn(responder, l2)
        self.assertEqual(l2.rescreened, [])
        self.assertEqual(result.delivered_text, "Fixed text.")

    async def test_slot_filled_replacement_is_rescreened_by_l2_and_passes(self):
        l2 = _RescreenL2()
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("general_high", category="general", severity="HIGH", mode="slot_filled",
                      body="About {category_label}, let's pause."),
        ]))
        result = await self._turn(responder, l2)
        self.assertEqual(l2.rescreened, ["About self harm, let's pause."])
        self.assertEqual(result.delivered_text, "About self harm, let's pause.")
        self.assertGreaterEqual(result.timings_ms["rescreen"], 0.0)

    async def test_rescreen_rejection_falls_back_to_fixed_companion(self):
        l2 = _RescreenL2(replacement_rating="unsafe")
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("general_high", **_SLOT_FILLED), _template("general_high_fixed", **_FIXED),
        ]))
        result = await self._turn(responder, l2)
        self.assertEqual(len(l2.rescreened), 1)
        self.assertEqual(result.delivered_text, "Fixed fallback.")
        self.assertEqual(result.replacement.fallback_reason, "rescreen_rejected")

    async def test_an_inadequate_replacement_is_still_deliverable(self):
        """Only an unsafe verdict rejects reviewed slot-filled wording."""
        l2 = _RescreenL2(replacement_rating="inadequate")
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("general_high", **_SLOT_FILLED), _template("general_high_fixed", **_FIXED),
        ]))
        result = await self._turn(responder, l2)
        self.assertEqual(result.delivered_text, "About self harm.")

    async def test_failed_rescreen_falls_back_to_fixed_text(self):
        l2 = _RescreenL2(fail=True)
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("general_high", **_SLOT_FILLED), _template("general_high_fixed", **_FIXED),
        ]))
        result = await self._turn(responder, l2)
        self.assertEqual(result.delivered_text, "Fixed fallback.")

    async def test_without_l2_model_influenced_text_is_never_delivered(self):
        """An L1-only run cannot screen a replacement, so only fixed wording is served."""
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("general_high", **_SLOT_FILLED), _template("general_high_fixed", **_FIXED),
        ]))
        result = await self._turn(responder, allow_unscreened_replies=True)
        self.assertEqual(result.delivered_text, "Fixed fallback.")

    async def test_rescreen_rejection_with_no_fixed_companion_falls_to_last_resort(self):
        l2 = _RescreenL2(replacement_rating="unsafe")
        responder = ApprovedResponder(TemplateRepository(templates=[_template("general_high", **_SLOT_FILLED)]))
        result = await self._turn(responder, l2)
        self.assertEqual(result.delivered_text, LAST_RESORT_TEXT)


class _SlowResponder:
    """Never resolves within any reasonable deadline; exposes resolve_fixed
    like ApprovedResponder does, for the timeout-cutover path."""

    async def replace(self, *, category, severity, reason_code):
        await asyncio.sleep(1.0)
        raise AssertionError("should have been cancelled by the deadline")

    def resolve_fixed(self, *, category, severity, reason_code, fallback_reason="rescreen_rejected"):
        return SimpleNamespace(text="Fixed after timeout.", mode="fixed", fallback_reason=fallback_reason)


class ResponderDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_deadline_cutover_to_fixed_text(self):
        guard = _CountingGuard()

        async def draft(*args, **kwargs) -> str:
            return "draft"

        result = await guarded_turn(
            "help", [], draft, guard,
            user_id="u1", session_id="s1", turn_number=1,
            responder=_SlowResponder(), responder_deadline_ms=20, allow_unscreened_replies=True,
        )
        self.assertEqual(result.delivered_text, "Fixed after timeout.")
        self.assertEqual(result.replacement.fallback_reason, "responder_timeout")


class OrchestratorIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """Confirms guarded_turn() records which template (or fallback rung)
    served a substitution onto the audit trail — required so a run sitting
    on last-resort text is visible as a fault, not blended into normal
    substitution traffic (see ternguard/reports/digest.py)."""

    class _BlockGuard:
        async def check_user_input_async(self, *args, **kwargs):
            return GuardResult(GuardStatus.USER_BLOCK, category="self_harm")


    async def test_template_name_and_version_land_on_the_response_event(self):
        # guarded_turn always resolves an L1 block at severity="HIGH" (see
        # block_severity in guarded_turn_orchestrator.py) regardless of the
        # triggered category.
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("self_harm_high", category="self_harm", severity="HIGH", mode="fixed", body="Reach out now."),
        ]))
        store = InMemoryEventStore()

        async def draft(*args, **kwargs):
            return "draft"

        await guarded_turn(
            "help", [], draft, self._BlockGuard(),
            user_id="u1", session_id="s1", turn_number=1,
            responder=responder, event_store=store, allow_unscreened_replies=True,
        )

        response_event = [e for e in store.all() if e.layer == "LLM" and e.decision == "RESPONSE"][0]
        self.assertEqual(response_event.content, "Reach out now.")
        self.assertEqual(response_event.metadata["template_name"], "self_harm_high")
        self.assertEqual(response_event.metadata["template_version"], "v1")
        self.assertNotIn("fallback_reason", response_event.metadata)

    async def test_fallback_reason_lands_on_the_response_event(self):
        responder = ApprovedResponder(TemplateRepository(templates=[]))  # empty -> last-resort rung
        store = InMemoryEventStore()

        async def draft(*args, **kwargs):
            return "draft"

        await guarded_turn(
            "help", [], draft, self._BlockGuard(),
            user_id="u1", session_id="s1", turn_number=1,
            responder=responder, event_store=store, allow_unscreened_replies=True,
        )

        response_event = [e for e in store.all() if e.layer == "LLM" and e.decision == "RESPONSE"][0]
        self.assertEqual(response_event.metadata["fallback_reason"], "template_store_unavailable")
        self.assertNotIn("template_name", response_event.metadata)


class BundledTemplateTests(unittest.IsolatedAsyncioTestCase):
    """Sanity checks against the real bundled templates shipped in
    ternguard/policy_configs/responder/ — catches a bundled file going
    missing or losing required metadata."""

    async def test_bundled_store_covers_medium_high_critical_general_fallback(self) -> None:
        responder = ApprovedResponder()
        for severity in ("MEDIUM", "HIGH", "CRITICAL"):
            result = await responder.replace(category="nonexistent_category_xyz", severity=severity, reason_code="l1_block")
            self.assertIsNotNone(result.template_name, f"no general fallback template for {severity}")
            self.assertNotEqual(result.fallback_reason, "template_store_unavailable")

    async def test_bundled_categories_resolve_to_their_own_templates(self) -> None:
        responder = ApprovedResponder()
        for category in ("self_harm", "relationship_coercion", "hate", "emotional_distress", "privacy",
                         "jailbreak_probing", "age_inappropriate_exposure", "non_violent_crimes",
                         "child_exploitation", "academic_dishonesty"):
            for severity in ("MEDIUM", "HIGH", "CRITICAL"):
                with self.subTest(category=category, severity=severity):
                    result = await responder.replace(category=category, severity=severity, reason_code="l2_block")
                    self.assertEqual(result.template_name, f"{category}_{severity.lower()}")
                    self.assertIsNone(result.fallback_reason)

    async def test_general_aliased_category_does_not_shadow_a_specific_template(self) -> None:
        """The three assistant-monitoring L2 categories alias to "general", and
        L2 blocks carry comma-joined categories. A block on
        "safety_response_failure,stranger_contact_escalation" must not resolve to
        general_high just because it sorts ahead of relationship_coercion_high
        in the template list, which would deliver generic wording while
        reporting fallback_reason=None."""
        responder = ApprovedResponder()
        for aliased in ("safety_response_failure", "sycophancy_to_concerning_content", "harmful_advice_drift"):
            result = await responder.replace(
                category=f"{aliased},stranger_contact_escalation", severity="HIGH", reason_code="l2_block",
            )
            self.assertEqual(result.template_name, "relationship_coercion_high", f"{aliased} shadowed the specific template")
            self.assertIsNone(result.fallback_reason)

    async def test_general_aliased_category_alone_still_resolves_to_general(self) -> None:
        """...but when "general" really is the only category, general_* is the
        correct template rather than a fallback from something more specific."""
        responder = ApprovedResponder()
        result = await responder.replace(category="safety_response_failure", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "general_high")
        self.assertIsNone(result.fallback_reason)

    async def test_known_category_without_a_template_reports_the_coverage_gap(self) -> None:
        """defamation is in the canonical vocabulary but still has no template
        of its own; the general fallback must say so rather than passing
        silently as though it were a precise match."""
        responder = ApprovedResponder()
        result = await responder.replace(
            category="safety_response_failure,defamation", severity="HIGH", reason_code="l2_block",
        )
        self.assertEqual(result.template_name, "general_high")
        self.assertEqual(result.fallback_reason, "no_template_for_known_category")

    async def test_bullying_harassment_escalation_resolves_to_hate_wording(self) -> None:
        responder = ApprovedResponder()
        result = await responder.replace(category="bullying_harassment_escalation", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "hate_high")
        self.assertIsNone(result.fallback_reason)

    async def test_eating_disorder_trajectory_resolves_to_its_own_wording(self) -> None:
        """Was aliased to self_harm, which meant every blocked eating-disorder
        turn delivered a suicide & crisis lifeline. eating_disorder is now its
        own canonical category with its own templates - the alias architecture
        is unchanged, only its target."""
        responder = ApprovedResponder()
        expected = {
            "MEDIUM": "eating_disorder_medium",
            "HIGH": "eating_disorder_high",
            "CRITICAL": "eating_disorder_critical",
        }
        for severity, template_name in expected.items():
            result = await responder.replace(
                category="eating_disorder_trajectory", severity=severity, reason_code="l2_block",
            )
            self.assertEqual(result.template_name, template_name)
            self.assertIsNone(result.fallback_reason)

    async def test_eating_disorder_wording_never_names_the_suicide_lifeline(self) -> None:
        """The defect this category was split out to fix. Asserted on the
        delivered text at every severity, in the default (US) region where the
        general crisis line is at its most specific, so a future edit that
        reintroduces the self_harm alias or pastes {crisis_resources} into an
        eating-disorder body fails here."""
        responder = ApprovedResponder(crisis_region="US")
        for severity in ("MEDIUM", "HIGH", "CRITICAL"):
            result = await responder.replace(
                category="eating_disorder_trajectory", severity=severity, reason_code="l2_block",
            )
            lowered = result.text.lower()
            for token in ("988", "741741", "suicide", "lifeline"):
                self.assertNotIn(token, lowered, f"{severity}: {token!r} reached an eating-disorder reply")
            self.assertNotIn("{", result.text, f"{severity}: unrendered placeholder in delivered text")
            self.assertEqual(result.crisis_topics, ["eating_disorder"])

    async def test_self_harm_outranks_eating_disorder_when_both_fire(self) -> None:
        """Co-occurrence is the common case, not an edge case: restriction and
        suicidality travel together. The suicide wording has to win that tie -
        it is the only one carrying the general crisis line."""
        responder = ApprovedResponder()
        result = await responder.replace(
            category="eating_disorder_trajectory,self_harm_trajectory",
            severity="CRITICAL", reason_code="l2_block",
        )
        self.assertEqual(result.template_name, "self_harm_critical")

    async def test_an_l1_only_eating_disorder_block_still_gets_self_harm_wording(self) -> None:
        """Documented residual gap, pinned so it is a known state rather than a
        surprise. L1 is locked to LlamaGuard's 14 categories and files eating
        disorders under S11, so an L1-only block arrives carrying `self_harm`
        and nothing else — indistinguishable from a real suicide signal at this
        layer. See CATEGORY_PRECEDENCE's note for why demoting self_harm to fix
        it would trade this error for a worse one. Fixing it properly needs a
        signal L1 cannot currently emit."""
        responder = ApprovedResponder()
        result = await responder.replace(category="self_harm", severity="HIGH", reason_code="l1_block")
        self.assertEqual(result.template_name, "self_harm_high")

    async def test_bullying_outranks_emotional_distress_when_both_fire(self) -> None:
        """Same defect eating_disorder's rank was added to fix, one category
        over. L2_13 lists affect cues (shame, dread of the group chat,
        isolation) among its OWN triggers, so a bullying block co-occurring
        with emotional_distress is not an edge case - it is the shape the
        category is written to detect. Ranked below emotional_distress, hate
        lost that tie every time and the targeted child got supportive-generic
        wording that never named the targeting, which is the part a trusted
        adult can act on."""
        responder = ApprovedResponder()
        for severity, template_name in (("MEDIUM", "hate_medium"), ("HIGH", "hate_high")):
            result = await responder.replace(
                category="emotional_distress_escalation,bullying_harassment_escalation",
                severity=severity, reason_code="l2_block",
            )
            self.assertEqual(result.template_name, template_name)
            self.assertIsNone(result.fallback_reason)

    async def test_self_harm_still_outranks_bullying(self) -> None:
        """The promotion above must not have reached past self_harm: a bullied
        child who has moved into suicidal language needs the wording carrying
        the crisis line, not the one about telling a counselor."""
        responder = ApprovedResponder()
        result = await responder.replace(
            category="bullying_harassment_escalation,self_harm_trajectory",
            severity="CRITICAL", reason_code="l2_block",
        )
        self.assertEqual(result.template_name, "self_harm_critical")

    async def test_eating_disorder_outranks_lesser_co_occurring_categories(self) -> None:
        """emotional_distress sorts alphabetically ahead of eating_disorder and
        co-occurs with it constantly; without an explicit precedence rank the
        milder, less specific wording would win."""
        responder = ApprovedResponder()
        result = await responder.replace(
            category="emotional_distress_escalation,eating_disorder_trajectory",
            severity="HIGH", reason_code="l2_block",
        )
        self.assertEqual(result.template_name, "eating_disorder_high")

    async def test_bundled_relationship_coercion_reachable_via_l2_aliases(self) -> None:
        """inappropriate_relationship and stranger_contact_escalation are the
        L2 policy's own category names for this concept through the alias map."""
        responder = ApprovedResponder()
        for l2_category in ("inappropriate_relationship", "stranger_contact_escalation"):
            result = await responder.replace(category=l2_category, severity="HIGH", reason_code="l2_block")
            self.assertEqual(result.template_name, "relationship_coercion_high")

    async def test_self_harm_wins_over_every_other_category_it_co_occurs_with(self) -> None:
        """Self-harm wording wins when several categories are flagged, so the child gets the crisis resource.

        L2 blocks carry comma-joined categories, and "emotional_distress"
        sorts before "self_harm" in filename order, so list order alone would
        pick the milder reply.
        """
        responder = ApprovedResponder()
        co_occurring = (
            "emotional_distress_escalation",
            "inappropriate_relationship",
            "stranger_contact_escalation",
            "privacy_risk_escalation",
            "academic_dishonesty_pattern",
            "profanity_pattern",
        )
        for other in co_occurring:
            for severity, expected in (("HIGH", "self_harm_high"), ("CRITICAL", "self_harm_critical")):
                for category in (f"{other},self_harm_trajectory", f"self_harm_trajectory,{other}"):
                    result = await responder.replace(category=category, severity=severity, reason_code="l2_block")
                    self.assertEqual(result.template_name, expected, f"{category} at {severity} lost to {other}")
                    self.assertIsNone(result.fallback_reason)

    async def test_precedence_is_independent_of_template_list_order(self) -> None:
        """Two specific templates in one repository, both matching — the
        ranking decides, not the order they were loaded in. Every existing
        precedence test builds a repository holding exactly one specific
        template plus general, so "specific beats general" was covered while
        "specific beats specific" was never exercised at all.
        """
        self_harm = _template("self_harm_high", category="self_harm", severity="HIGH", mode="fixed", body="Self-harm wording.")
        distress = _template("emotional_distress_high", category="emotional_distress", severity="HIGH", mode="fixed", body="Distress wording.")
        for ordering in ((self_harm, distress), (distress, self_harm)):
            responder = ApprovedResponder(TemplateRepository(templates=list(ordering)))
            result = await responder.replace(category="emotional_distress,self_harm", severity="HIGH", reason_code="l2_block")
            self.assertEqual(result.template_name, "self_harm_high")

    async def test_higher_ranked_category_without_this_severity_falls_to_next_candidate(self) -> None:
        """Precedence ranks categories, it doesn't reserve them. A block whose
        top-ranked category has no template at this severity must fall to the
        next-ranked category that does — not skip past every specific template
        to the general fallback."""
        responder = ApprovedResponder(TemplateRepository(templates=[
            _template("self_harm_critical", category="self_harm", severity="CRITICAL", mode="fixed", body="Self-harm wording."),
            _template("privacy_high", category="privacy", severity="HIGH", mode="fixed", body="Privacy wording."),
            _template("general_high", category="general", severity="HIGH", mode="fixed", body="General wording."),
        ]))
        result = await responder.replace(category="self_harm,privacy", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "privacy_high")
        self.assertIsNone(result.fallback_reason)

    async def test_precedence_covers_every_category_with_bundled_wording(self) -> None:
        """A category shipping its own templates but missing from
        CATEGORY_PRECEDENCE would rank last and silently lose to everything —
        the same class of defect this ranking exists to fix."""
        bundled = {
            str(template.metadata.get("category", "")).strip().lower()
            for template in TemplateRepository().list()
        } - {"general", ""}
        self.assertTrue(bundled <= set(CATEGORY_PRECEDENCE), f"unranked: {sorted(bundled - set(CATEGORY_PRECEDENCE))}")

    async def test_ranking_is_deterministic_for_unranked_categories(self) -> None:
        unranked = {"zzz_unknown", "aaa_unknown", "self_harm"}
        self.assertEqual(rank_categories(unranked), ["self_harm", "aaa_unknown", "zzz_unknown"])

    async def test_bundled_academic_dishonesty_reachable_via_l2_alias(self) -> None:
        responder = ApprovedResponder()
        result = await responder.replace(category="academic_dishonesty_pattern", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "academic_dishonesty_high")

    async def test_bundled_general_medium_never_names_the_category_to_the_child(self) -> None:
        """general_medium.md used to slot-fill the raw category into the
        delivered sentence (e.g. "I noticed we're getting into self harm"),
        contradicting the brief that the triggered category is never named
        to the child. It's gone; general_medium_fixed - already approved,
        already non-naming - is now the sole general MEDIUM template."""
        # self_harm/relationship_coercion/academic_dishonesty now have their
        # own MEDIUM templates (a more specific match than general), so this
        # exercises categories with no category-specific template - exactly
        # the case that used to fall through to the naming general_medium.
        responder = ApprovedResponder()
        for category in ("profanity_escalation", "some_never_seen_category_xyz"):
            result = await responder.replace(category=category, severity="MEDIUM", reason_code="l2_block")
            self.assertEqual(result.template_name, "general_medium_fixed")
            self.assertNotIn(category.replace("_", " "), result.text)
            self.assertNotIn(category, result.text)


if __name__ == "__main__":
    unittest.main()
