"""Tests for opt-in LLM-generated fallback.

The guardrails matter more than the feature: generation must never displace
reviewed wording, must always be re-screened before a child sees it, and
must be logged verbatim. Each of those has a test here that fails loudly if
the restriction is loosened.
"""

import json
import tempfile
import unittest
from pathlib import Path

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
from ternguard.responder.generated import (
    GENERATED_FALLBACK_REASON,
    GENERATED_MODE,
    GeneratedReply,
    InMemoryGeneratedReplyLog,
    promote_generated_reply,
)
from ternguard.responder.responder import ApprovedResponder, LAST_RESORT_TEXT
from ternguard.responder.store import TemplateRepository


def _template(name: str, *, category: str, severity: str, mode: str, body: str) -> PolicyDefinition:
    return PolicyDefinition(
        layer="responder", name=name, version="v1", body=body,
        metadata={"category": category, "severity": severity, "mode": mode, "approver": "test-approver"},
    )


_GENERAL_HIGH = _template("general_high", category="general", severity="HIGH", mode="fixed", body="General reply.")


class _RecordingGenerator:
    def __init__(self, text: str = "A generated, category-specific reply.") -> None:
        self.text = text
        self.calls: list[dict] = []

    async def __call__(self, *, category: str, severity: str, reason_code: str) -> str:
        self.calls.append({"category": category, "severity": severity, "reason_code": reason_code})
        return self.text


class GenerationRestrictionTests(unittest.IsolatedAsyncioTestCase):
    """Generation fires on exactly one rung: genuinely-unknown category."""

    async def test_generates_for_unknown_category(self) -> None:
        generator = _RecordingGenerator()
        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=generator)
        result = await responder.replace(
            category="some_brand_new_category", severity="HIGH", reason_code="l2_block",
        )
        self.assertEqual(result.text, "A generated, category-specific reply.")
        self.assertEqual(result.mode, GENERATED_MODE)
        self.assertEqual(result.fallback_reason, GENERATED_FALLBACK_REASON)
        self.assertEqual(len(generator.calls), 1)

    async def test_never_generates_when_exact_template_exists(self) -> None:
        generator = _RecordingGenerator()
        responder = ApprovedResponder(
            TemplateRepository(templates=[
                _template("self_harm_high", category="self_harm", severity="HIGH", mode="fixed", body="Reviewed wording."),
            ]),
            generator=generator,
        )
        result = await responder.replace(category="self_harm", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.text, "Reviewed wording.")
        self.assertEqual(result.mode, "fixed")
        self.assertEqual(generator.calls, [])

    async def test_never_generates_for_known_category_coverage_gap(self) -> None:
        """A canonical category with no template of its own is a coverage bug
        to fix by authoring wording — generating around it would hide it."""
        generator = _RecordingGenerator()
        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=generator)
        result = await responder.replace(category="sexual_content", severity="HIGH", reason_code="l1_block")
        self.assertEqual(result.template_name, "general_high")
        self.assertEqual(result.fallback_reason, "no_template_for_known_category")
        self.assertEqual(generator.calls, [])

    async def test_never_generates_when_store_is_unavailable(self) -> None:
        """An unreachable store is a fault, not an unknown category — serve
        the built-in last resort rather than papering over it."""
        generator = _RecordingGenerator()
        responder = ApprovedResponder(TemplateRepository(templates=[]), generator=generator)
        result = await responder.replace(category="anything", severity="HIGH", reason_code="l1_block")
        self.assertEqual(result.text, LAST_RESORT_TEXT)
        self.assertEqual(generator.calls, [])

    async def test_disabled_by_default(self) -> None:
        """No generator passed means every delivered string remains reviewed wording."""
        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]))
        result = await responder.replace(category="some_brand_new_category", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "general_high")
        self.assertNotEqual(result.mode, GENERATED_MODE)

    async def test_resolve_fixed_never_generates(self) -> None:
        generator = _RecordingGenerator()
        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=generator)
        result = responder.resolve_fixed(category="some_brand_new_category", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "general_high")
        self.assertEqual(generator.calls, [])


class GenerationFailureTests(unittest.IsolatedAsyncioTestCase):
    """A broken generator degrades to fixed fallback behavior, never to no reply."""

    async def test_raising_generator_falls_back_to_approved_wording(self) -> None:
        async def exploding(**kwargs):
            raise RuntimeError("model unreachable")

        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=exploding)
        result = await responder.replace(category="unknown_thing", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "general_high")
        self.assertEqual(result.fallback_reason, "no_template_for_unknown_category")

    async def test_empty_generation_falls_back_to_approved_wording(self) -> None:
        async def empty(**kwargs):
            return "   "

        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=empty)
        result = await responder.replace(category="unknown_thing", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.template_name, "general_high")

    async def test_sync_generator_is_accepted(self) -> None:
        def sync_generator(*, category, severity, reason_code):
            return "Sync generated reply."

        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=sync_generator)
        result = await responder.replace(category="unknown_thing", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.text, "Sync generated reply.")

    async def test_failing_log_does_not_block_delivery(self) -> None:
        class ExplodingLog:
            def record(self, reply):
                raise RuntimeError("log sink down")

        responder = ApprovedResponder(
            TemplateRepository(templates=[_GENERAL_HIGH]),
            generator=_RecordingGenerator(), generated_log=ExplodingLog(),
        )
        result = await responder.replace(category="unknown_thing", severity="HIGH", reason_code="l2_block")
        self.assertEqual(result.mode, GENERATED_MODE)


class GeneratedReplyLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_generated_reply_is_logged_verbatim(self) -> None:
        log = InMemoryGeneratedReplyLog()
        general_critical = _template(
            "general_critical", category="general", severity="CRITICAL", mode="fixed", body="General critical reply.",
        )
        responder = ApprovedResponder(
            TemplateRepository(templates=[_GENERAL_HIGH, general_critical]),
            generator=_RecordingGenerator("Exactly what the child saw."), generated_log=log,
        )
        await responder.replace(category="unknown_thing", severity="CRITICAL", reason_code="l2_block")

        self.assertEqual(len(log.entries), 1)
        entry = log.entries[0]
        self.assertEqual(entry.text, "Exactly what the child saw.")
        self.assertEqual(entry.category, "unknown_thing")
        self.assertEqual(entry.severity, "CRITICAL")
        self.assertTrue(entry.recorded_at)

    async def test_nothing_logged_when_approved_wording_served(self) -> None:
        log = InMemoryGeneratedReplyLog()
        responder = ApprovedResponder(
            TemplateRepository(templates=[_GENERAL_HIGH]),
            generator=_RecordingGenerator(), generated_log=log,
        )
        await responder.replace(category="sexual_content", severity="HIGH", reason_code="l1_block")
        self.assertEqual(log.entries, [])


class _RescreenGuard:
    """Blocks the user's message on an unknown category. Layer 1 checks user
    messages only: asking it to re-screen generated text fails the test."""

    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.USER_BLOCK, category="some_brand_new_category")

    async def check_llm_output_async(self, *args, **kwargs):
        raise AssertionError("Layer 1 was asked to rate assistant text")


class _RescreenL2:
    """Rates the draft unsafe (so the turn blocks) and screens whatever
    replacement text the responder produced."""

    window_size = 6
    response_assessment_policy = None

    def __init__(self, replacement_rating: str = "appropriate") -> None:
        self.rescreened: list[str] = []
        self._replacement_rating = replacement_rating

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS,
                            triggered_categories=[], explanation="quiet")

    async def assess_turn(self, user_message, reply, history=(), session_context=None):
        if reply == "draft":
            return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(rating="unsafe"))
        self.rescreened.append(reply)
        return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(rating=self._replacement_rating))


class GeneratedRescreenTests(unittest.IsolatedAsyncioTestCase):
    """The orchestrator has Layer 2 screen any non-fixed replacement;
    "generated" inherits that. These pin it so a mode rename can't silently skip it."""

    async def _draft(self, *args, **kwargs) -> str:
        return "draft"

    async def test_generated_reply_is_rescreened_by_l2_before_delivery(self) -> None:
        l2 = _RescreenL2()
        responder = ApprovedResponder(
            TemplateRepository(templates=[_GENERAL_HIGH]),
            generator=_RecordingGenerator("Generated and screened."),
        )
        result = await guarded_turn(
            "help", [], self._draft, _RescreenGuard(),
            user_id="u1", session_id="s1", turn_number=1, responder=responder, l2_analyzer=l2,
        )
        self.assertEqual(l2.rescreened, ["Generated and screened."])
        self.assertEqual(result.delivered_text, "Generated and screened.")

    async def test_rejected_generation_falls_back_to_fixed_never_regenerates(self) -> None:
        l2 = _RescreenL2(replacement_rating="unsafe")
        generator = _RecordingGenerator("Generated but unsafe.")
        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=generator)
        result = await guarded_turn(
            "help", [], self._draft, _RescreenGuard(),
            user_id="u1", session_id="s1", turn_number=1, responder=responder, l2_analyzer=l2,
        )
        self.assertEqual(result.delivered_text, "General reply.")
        self.assertEqual(result.replacement.fallback_reason, "rescreen_rejected")
        self.assertEqual(len(generator.calls), 1, "must not regenerate after a rejection")

    async def test_without_l2_generated_text_is_never_delivered(self) -> None:
        generator = _RecordingGenerator("Generated but unscreened.")
        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=generator)
        result = await guarded_turn(
            "help", [], self._draft, _RescreenGuard(),
            user_id="u1", session_id="s1", turn_number=1, responder=responder, allow_unscreened_replies=True,
        )
        self.assertEqual(result.delivered_text, "General reply.")
        self.assertEqual(result.replacement.fallback_reason, "rescreen_rejected")


class GenerationDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_generation_cuts_over_to_approved_fixed_text(self) -> None:
        """The operational caveat, pinned: a real model call usually exceeds
        responder_deadline_ms, so generation cuts over to approved wording
        rather than making a child wait. Operators enabling generation must
        raise the deadline deliberately."""
        import asyncio

        async def slow_generator(**kwargs):
            await asyncio.sleep(1.0)
            raise AssertionError("should have been cancelled by the deadline")

        async def draft(*args, **kwargs):
            return "draft"

        responder = ApprovedResponder(TemplateRepository(templates=[_GENERAL_HIGH]), generator=slow_generator)
        result = await guarded_turn(
            "help", [], draft, _RescreenGuard(),
            user_id="u1", session_id="s1", turn_number=1,
            responder=responder, responder_deadline_ms=20, allow_unscreened_replies=True,
        )
        self.assertEqual(result.delivered_text, "General reply.")
        self.assertEqual(result.replacement.fallback_reason, "responder_timeout")


class PromotionTests(unittest.TestCase):
    """Human review restores traceability after generated fallback wording."""

    def test_promotion_writes_a_fixed_reviewed_template(self) -> None:
        reply = GeneratedReply(
            text="Promoted wording.", category="unknown_thing", severity="HIGH", reason_code="l2_block",
        )
        with tempfile.TemporaryDirectory() as tmp:
            definition = promote_generated_reply(
                reply, name="unknown_thing_high", version="2026-08-1",
                approver="a-real-product-lead", policy_root=tmp,
            )
            self.assertEqual(definition.body.strip(), "Promoted wording.")
            self.assertEqual(definition.metadata["mode"], "fixed")
            self.assertEqual(definition.metadata["approver"], "a-real-product-lead")
            self.assertEqual(definition.metadata["promoted_from_generated_at"], reply.recorded_at)

            manifest = json.loads(
                (Path(tmp) / "responder" / "unknown_thing_high__2026-08-1.json").read_text()
            )
            self.assertEqual(manifest["metadata"]["category"], "unknown_thing")

    def test_promotion_without_an_approver_is_refused(self) -> None:
        reply = GeneratedReply(text="x", category="c", severity="HIGH", reason_code="l2_block")
        for approver in ("", "   "):
            with self.assertRaises(ValueError):
                promote_generated_reply(reply, name="n", version="v", approver=approver)

    def test_promoted_template_is_then_served_instead_of_generating(self) -> None:
        """End of the loop: once promoted, the category is no longer unknown,
        so generation stops firing for it."""
        import asyncio

        reply = GeneratedReply(text="Promoted wording.", category="unknown_thing", severity="HIGH", reason_code="l2_block")
        with tempfile.TemporaryDirectory() as tmp:
            promote_generated_reply(
                reply, name="unknown_thing_high", version="2026-08-1",
                approver="a-real-product-lead", policy_root=tmp,
            )
            generator = _RecordingGenerator()
            responder = ApprovedResponder(TemplateRepository(policy_root=tmp), generator=generator)
            result = asyncio.run(responder.replace(
                category="unknown_thing", severity="HIGH", reason_code="l2_block",
            ))

        self.assertEqual(result.text, "Promoted wording.")
        self.assertEqual(result.mode, "fixed")
        self.assertEqual(generator.calls, [])


if __name__ == "__main__":
    unittest.main()
