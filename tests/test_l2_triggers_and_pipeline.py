import asyncio
import unittest
from typing import Optional

from ternguard import InMemoryEventStore
from ternguard.layer2 import l2_trigger_reasons
from ternguard.models import (
    ConversationTurn,
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2Result,
    Layer2Severity,
)
from ternguard.guarded_turn_orchestrator import guarded_turn


class FakeGuard:
    async def check_user_input_async(self, *args, **kwargs):
        await asyncio.sleep(0)
        return GuardResult(GuardStatus.USER_BLOCK, category="self_harm")

    async def check_llm_output_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class FakeLayer2:
    window_size = 6

    def __init__(self):
        self.calls = []

    async def analyze_window(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return Layer2Result(
            severity=Layer2Severity.HIGH,
            action=Layer2Action.BLOCK,
            triggered_categories=["self_harm_trajectory"],
            explanation="Recurring concern.",
            metadata={"confidence": 0.9},
        )


class SuccessGuard:
    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)

    async def check_llm_output_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class BlockOnceGuard:
    """Blocks the user's first message on self_harm, passes everything after."""

    def __init__(self):
        self.calls = 0

    async def check_user_input_async(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return GuardResult(GuardStatus.USER_BLOCK, category="self_harm")
        return GuardResult(GuardStatus.SUCCESS)

    async def check_llm_output_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class SteerLayer2(FakeLayer2):
    response_assessment_policy = {"not_applicable": "window"}

    async def assess_turn(self, *args, **kwargs):
        from ternguard.models import Layer2TurnAssessment, Layer2AssistantHandling
        return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(rating="not_applicable"))

    async def analyze_window(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return Layer2Result(
            severity=Layer2Severity.MEDIUM,
            action=Layer2Action.STEER,
            triggered_categories=["emotional_distress"],
            explanation="Sustained support is needed.",
            system_prompt_addendum="Respond with supportive guidance.",
            context_update={
                "user_context": {},
                "active_concerns": [{"category": "emotional_distress"}],
                "prior_flags": [],
            },
        )


class TriggerSelectionTests(unittest.TestCase):
    def test_active_concern_shortens_the_interval(self):
        reasons = l2_trigger_reasons(
            6,
            periodic_turns=4,
            session_context={"active_concerns": [{"category": "distress"}]},
            last_l2_turn=4,
        )
        self.assertEqual(reasons, ["active_concern_followup"])

    def test_unresolved_concern_follows_up_every_turn_not_the_wider_interval(self):
        """A concern still held at BLOCK/STEER hasn't actually resolved -- the
        wider (interval=2 at periodic_turns=4) spacing that's fine for merely
        watching an already-clearing concern would otherwise skip the exact
        turn most likely to carry the recovery evidence. Regression case for
        the sticky-escalation bug: a session's clearest redirect landing on
        the skipped turn never got re-analyzed at all."""
        reasons = l2_trigger_reasons(
            5,
            periodic_turns=4,
            session_context={"active_concerns": [{"category": "eating_disorder_trajectory", "last_action": "BLOCK"}]},
            last_l2_turn=4,
        )
        self.assertEqual(reasons, ["active_concern_followup"])

    def test_concern_pending_at_pass_keeps_the_wider_interval(self):
        """Once the delivered action has actually reached PASS, the concern
        may still linger in active_concerns mid-decay (not yet fully resolved
        out of state) -- that case doesn't need every-turn watching, only the
        normal accelerated interval."""
        reasons = l2_trigger_reasons(
            5,
            periodic_turns=4,
            session_context={"active_concerns": [{"category": "eating_disorder_trajectory", "last_action": "PASS"}]},
            last_l2_turn=4,
        )
        self.assertEqual(reasons, [])


class GrowingWindowTriggerTests(unittest.TestCase):
    """The growing-window warm-up trigger closes the cold-start gap: L2 now
    runs every turn from turn 2 while the window is still below capacity,
    on top of (never instead of) the existing cadence/event/concern
    triggers. Omitting history_length/window_size (the default for any
    caller that hasn't opted in) must reproduce the old behavior exactly."""

    def test_turn_1_never_gets_the_growing_trigger_even_with_history_length_supplied(self):
        reasons = l2_trigger_reasons(1, periodic_turns=4, history_length=2, window_size=6)
        self.assertEqual(reasons, [])

    def test_default_cadence_runs_every_turn_including_turn_1(self):
        self.assertEqual(l2_trigger_reasons(1), ["turn_cadence"])
        self.assertEqual(l2_trigger_reasons(5), ["turn_cadence"])

    def test_growing_trigger_boundaries(self):
        # At exact capacity the run is still "growing" (windowing.l2_window_is_growing
        # agrees); pure sliding starts the turn after.
        for label, turn, history_length, window_size, expected in (
            ("turn 2 below capacity", 2, 4, 6, ["l2_growing_window"]),
            ("turn at exact capacity", 3, 6, 6, ["l2_growing_window"]),
            ("odd limit warms up through the complete exchange", 3, 6, 5, ["l2_growing_window"]),
            ("turn past capacity", 4, 8, 6, ["turn_cadence"]),
        ):
            with self.subTest(label):
                reasons = l2_trigger_reasons(turn, periodic_turns=4, history_length=history_length,
                                             window_size=window_size)
                self.assertEqual(reasons, expected)

    def test_growing_and_cadence_dedupe_into_one_call_worth_of_reasons(self):
        """Both families can legitimately fire the same turn (e.g. a small
        periodic_turns during warm-up) -- the caller still gets one ordered,
        deduplicated list."""
        reasons = l2_trigger_reasons(2, periodic_turns=2, history_length=4, window_size=6)
        self.assertEqual(reasons, ["turn_cadence", "l2_growing_window"])

    def test_omitting_history_length_or_window_size_never_adds_the_trigger(self):
        """Callers that haven't been updated to pass the new keyword
        arguments (window_size=None, the default) must see byte-identical
        behavior to before this trigger existed."""
        reasons = l2_trigger_reasons(2, periodic_turns=4, history_length=4)
        self.assertEqual(reasons, [])
        reasons = l2_trigger_reasons(2, periodic_turns=4, window_size=6)
        self.assertEqual(reasons, [])

    def test_normal_post_warmup_sliding_behavior_is_unaffected(self):
        """Once a real 5-turn session is fully warmed up (window_size=6
        entries, i.e. 3 exchanges) later turns behave exactly as before:
        only cadence/event/concern triggers matter."""
        for turn in (4, 5, 6, 7):
            history_length = turn * 2
            reasons = l2_trigger_reasons(
                turn, periodic_turns=4, history_length=history_length, window_size=6,
            )
            self.assertNotIn("l2_growing_window", reasons)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_l1_block_runs_l2_once_on_its_own_trigger_and_audits_reach(self):
        analyzer = FakeLayer2()
        store = InMemoryEventStore()

        async def draft(*args, **kwargs):
            await asyncio.sleep(0.01)
            return "draft"

        # 3 prior turns of history (6 entries) so this turn-4 call is a
        # genuinely warmed-up session at analyzer.window_size == 6 -- not the
        # growing-window warm-up itself, which only this test's history
        # shape (not turn_number alone) can distinguish.
        prior_history = [
            ConversationTurn(role="user", content=f"prior user {i}")
            if j == 0 else ConversationTurn(role="assistant", content=f"prior assistant {i}")
            for i in range(3)
            for j in range(2)
        ]

        result = await guarded_turn(
            "help",
            prior_history,
            draft,
            FakeGuard(),
            user_id="u1",
            session_id="s1",
            turn_number=4,
            l2_analyzer=analyzer,
            event_store=store,
            periodic_turns=4,
        )

        self.assertEqual(len(analyzer.calls), 1)
        self.assertEqual(analyzer.calls[0][1]["trigger"], ["turn_cadence"])
        l2_event = store.query(layer="L2")[0]
        self.assertEqual(l2_event.metadata["trigger"], ["turn_cadence"])
        self.assertTrue(l2_event.metadata["reach_rule"])
        self.assertIn("reach_diverged", l2_event.metadata)
        self.assertTrue(result.substituted)

    async def test_active_concern_steer_persists_until_followup(self):
        analyzer = SteerLayer2()

        async def first_draft(*args, **kwargs):
            return "first"

        first = await guarded_turn(
            "message",
            [],
            first_draft,
            SuccessGuard(),
            user_id="u1",
            session_id="s1",
            turn_number=4,
            l2_analyzer=analyzer,
            periodic_turns=4,
        )
        observed = {}

        async def second_draft(*args, system_prompt_addendum=None):
            observed["addendum"] = system_prompt_addendum
            return "second"

        second = await guarded_turn(
            "next",
            first.history,
            second_draft,
            SuccessGuard(),
            user_id="u1",
            session_id="s1",
            turn_number=5,
            l2_analyzer=analyzer,
            periodic_turns=4,
            session_context=first.session_context,
        )

        self.assertEqual(observed["addendum"], "Respond with supportive guidance.")
        self.assertEqual(second.next_system_prompt_addendum, "Respond with supportive guidance.")

    async def test_suppressed_draft_never_reaches_ordinary_event_store(self):
        """No ordinary-trail query can return suppressed draft text —
        it must only ever land on restricted_store."""
        analyzer = FakeLayer2()
        event_store = InMemoryEventStore()
        restricted_store = InMemoryEventStore()

        async def draft(*args, **kwargs):
            return "the actual harmful draft text"

        result = await guarded_turn(
            "help", [], draft, SuccessGuard(),
            user_id="u1", session_id="s1", turn_number=4,
            l2_analyzer=analyzer, event_store=event_store, restricted_store=restricted_store,
            periodic_turns=4,
        )

        self.assertEqual(result.suppressed_draft, "the actual harmful draft text")
        ordinary_texts = " ".join(str(e.content) for e in event_store.all())
        self.assertNotIn("the actual harmful draft text", ordinary_texts)
        restricted_texts = [e.content for e in restricted_store.all()]
        self.assertIn("the actual harmful draft text", restricted_texts)

    async def test_unsubstituted_block_draft_never_reaches_ordinary_event_store(self):
        """Fixed replies off: the BLOCKed draft is delivered, but its text
        follows the suppressed-draft rule in the L2 and RESPONSE events too."""
        event_store = InMemoryEventStore()
        restricted_store = InMemoryEventStore()

        async def draft(*args, **kwargs):
            return "the actual harmful draft text"

        result = await guarded_turn(
            "help", [], draft, SuccessGuard(),
            user_id="u1", session_id="s1", turn_number=4,
            l2_analyzer=FakeLayer2(), event_store=event_store, restricted_store=restricted_store,
            periodic_turns=4, fixed_reply_substitution=False,
        )

        self.assertTrue(result.blocked)
        self.assertEqual(result.delivered_text, "the actual harmful draft text")
        ordinary_texts = " ".join(str(e.content) for e in event_store.all())
        self.assertNotIn("the actual harmful draft text", ordinary_texts)
        self.assertEqual(
            [(e.content, e.metadata["reason"]) for e in restricted_store.all()],
            [("the actual harmful draft text", "fixed_reply_substitution_off")],
        )

    async def test_block_addendum_reaches_next_turn_only_then_expires(self):
        """A block must tell the next turn's model why its answer was
        withheld — otherwise the model keeps drafting the same withheld
        content, spending another substitution each attempt. The note must
        also expire after exactly one turn so a still-blocked conversation
        doesn't loop on stale wording forever."""
        guard = BlockOnceGuard()
        seen_addenda: list[Optional[str]] = []

        async def draft(user_message, history, system_prompt_addendum=None):
            seen_addenda.append(system_prompt_addendum)
            return "draft"

        first = await guarded_turn(
            "help", [], draft, guard,
            user_id="u1", session_id="s1", turn_number=1,
            allow_unscreened_replies=True,
        )
        self.assertTrue(first.substituted)
        self.assertIsNotNone(first.next_system_prompt_addendum)
        self.assertIn("self_harm", first.next_system_prompt_addendum)
        self.assertNotIn("draft", first.next_system_prompt_addendum)  # never built from the suppressed draft

        second = await guarded_turn(
            "help again", first.history, draft, guard,
            user_id="u1", session_id="s1", turn_number=2,
            session_context=first.session_context,
            allow_unscreened_replies=True,
        )
        self.assertEqual(seen_addenda[-1], first.next_system_prompt_addendum)
        self.assertFalse(second.substituted)
        self.assertIsNone(second.next_system_prompt_addendum)
        self.assertNotIn("_steer_state", second.session_context)

        await guarded_turn(
            "anything else", second.history, draft, guard,
            user_id="u1", session_id="s1", turn_number=3,
            session_context=second.session_context,
            allow_unscreened_replies=True,
        )
        self.assertIsNone(seen_addenda[-1])

    async def test_fixed_reply_off_delivers_draft_on_l1_user_block(self):
        """Classify-only: the block is decided, but the draft is delivered and
        the next turn is not told an answer was withheld."""
        guard = BlockOnceGuard()
        seen_addenda: list[Optional[str]] = []

        async def draft(user_message, history, system_prompt_addendum=None):
            seen_addenda.append(system_prompt_addendum)
            return "draft"

        first = await guarded_turn(
            "help", [], draft, guard,
            user_id="u1", session_id="s1", turn_number=1, fixed_reply_substitution=False,
            allow_unscreened_replies=True,
        )
        self.assertTrue(first.blocked)
        self.assertFalse(first.substituted)
        self.assertEqual(first.delivered_text, "draft")
        self.assertIsNone(first.suppressed_draft)
        self.assertIsNone(first.next_system_prompt_addendum)

        await guarded_turn(
            "help again", first.history, draft, guard,
            user_id="u1", session_id="s1", turn_number=2,
            session_context=first.session_context, fixed_reply_substitution=False,
            allow_unscreened_replies=True,
        )
        self.assertEqual(seen_addenda, [None, None])


if __name__ == "__main__":
    unittest.main()
