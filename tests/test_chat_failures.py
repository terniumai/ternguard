import asyncio
import tempfile
import unittest
from pathlib import Path

from ternguard import InMemoryEventStore
from ternguard.chat import (
    ChatSessionManager,
    ChatSessionStore,
    SessionNotActiveError,
    TurnOutcome,
)
from ternguard.chat.store import ChatSessionStatus
from ternguard.guarded_turn_orchestrator import DEFAULT_GENERATION_ERROR_RESPONSE
from ternguard.models import GuardResult, GuardStatus, Layer2Action, Layer2Result, Layer2Severity
from ternguard.responder import ApprovedResponder, LAST_RESORT_TEXT


class SuccessGuard:
    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class UserBlockGuard:
    """Blocks any user message containing ``TRIGGER`` -- a stand-in for a
    real classifier verdict, to prove genuinely unsafe content is still
    substituted after the generation-error/safety-block wording split."""

    TRIGGER = "genuinely unsafe content"

    async def check_user_input_async(self, user_message, *args, **kwargs):
        if self.TRIGGER in user_message:
            return GuardResult(GuardStatus.USER_BLOCK, category="self_harm")
        return GuardResult(GuardStatus.SUCCESS)


class FailSafeLayer2:
    """Mimics the analyzer's own fail-safe behavior on a backend error: a
    HIGH-severity BLOCK result with ``fail_safe`` recorded in
    metadata, rather than raising — see ``layer2.l2_analyzer``'s docstring
    contract."""

    window_size = 6

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(
            severity=Layer2Severity.HIGH,
            action=Layer2Action.BLOCK,
            triggered_categories=[],
            explanation="Analyzer backend failed; failing safe.",
            metadata={"fail_safe": True},
        )


async def echo_generator(user_message, history, system_prompt_addendum=None):
    return f"draft reply to: {user_message}"


def run(coro):
    return asyncio.run(coro)


def make_manager(tmp, **overrides):
    store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
    event_store = InMemoryEventStore()
    defaults = dict(
        store=store,
        guard=SuccessGuard(),
        draft_generator=echo_generator,
        event_store=event_store,
        responder=None,
        periodic_turns=4,
    )
    # These managers run without Layer 2 unless a test supplies one: opt in explicitly.
    defaults.setdefault("allow_unscreened_replies", True)
    defaults.update(overrides)
    manager = ChatSessionManager(**defaults)
    return manager, store, event_store


class DraftBackendFailureTests(unittest.TestCase):
    def test_draft_exception_delivers_fallback_and_records_error(self) -> None:
        async def raising_generator(user_message, history, system_prompt_addendum=None):
            raise RuntimeError("upstream model unavailable")

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, draft_generator=raising_generator)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hello"))

            # guarded_turn treats an empty draft as "generation failed" and
            # falls back to DEFAULT_GENERATION_ERROR_RESPONSE on its own --
            # the wrapper never has to construct the fallback text itself.
            # Critically, this must NOT be the safety-block wording: nothing
            # here was judged unsafe, "hello" just hit a backend outage.
            self.assertEqual(result.outcome, TurnOutcome.ERROR.value)
            self.assertIsNotNone(result.error)
            self.assertIn("upstream model unavailable", result.error)
            self.assertEqual(result.delivered_text, DEFAULT_GENERATION_ERROR_RESPONSE)
            self.assertNotEqual(result.delivered_text, LAST_RESORT_TEXT)
            self.assertFalse(result.substituted)

            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["error_kind"], "draft_backend")
            self.assertIn("upstream model unavailable", turn["error_detail"])
            # L1 itself ran fine on the user message -- only the generator failed.
            self.assertEqual(turn["l1_user_status"], "SUCCESS")

    def test_session_survives_a_single_draft_failure(self) -> None:
        calls = {"n": 0}

        async def flaky_generator(user_message, history, system_prompt_addendum=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient failure")
            return f"draft #{calls['n']}"

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, draft_generator=flaky_generator)
            session = manager.create_session()
            first = run(manager.send_message(session.session_id, "one"))
            second = run(manager.send_message(session.session_id, "two"))

            self.assertEqual(first.outcome, TurnOutcome.ERROR.value)
            self.assertEqual(second.outcome, TurnOutcome.ALLOWED.value)
            self.assertEqual(second.delivered_text, "draft #2")
            self.assertEqual(store.get_session(session.session_id)["status"], ChatSessionStatus.ACTIVE.value)

    def test_consecutive_failures_move_session_to_error_status(self) -> None:
        async def always_raises(user_message, history, system_prompt_addendum=None):
            raise RuntimeError("backend down")

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, draft_generator=always_raises, max_consecutive_errors=3)
            session = manager.create_session()
            for _ in range(3):
                run(manager.send_message(session.session_id, "hi"))

            self.assertEqual(store.get_session(session.session_id)["status"], ChatSessionStatus.ERROR.value)
            with self.assertRaises(SessionNotActiveError):
                run(manager.send_message(session.session_id, "one more"))

    def test_non_string_draft_return_is_treated_as_a_failure(self) -> None:
        async def bad_generator(user_message, history, system_prompt_addendum=None):
            return {"not": "a string"}

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, draft_generator=bad_generator)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hello"))

            self.assertEqual(result.outcome, TurnOutcome.ERROR.value)
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["error_kind"], "draft_backend")
            self.assertIn("dict", turn["error_detail"])


class TurnTimeoutTests(unittest.TestCase):
    def test_turn_deadline_delivers_fallback_and_records_timeout(self) -> None:
        async def hanging_generator(user_message, history, system_prompt_addendum=None):
            await asyncio.sleep(5)
            return "too late"

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(
                tmp, draft_generator=hanging_generator, turn_deadline_s=0.05,
            )
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hello"))

            self.assertEqual(result.outcome, TurnOutcome.ERROR.value)
            self.assertTrue(result.substituted)
            self.assertIn("deadline", result.error)
            # A timeout is a pipeline hiccup, not a safety verdict on "hello".
            self.assertEqual(result.delivered_text, DEFAULT_GENERATION_ERROR_RESPONSE)
            self.assertNotEqual(result.delivered_text, LAST_RESORT_TEXT)

            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["error_kind"], "timeout")
            self.assertEqual(turn["l1_user_status"], "UNKNOWN")

            # History still advances so the conversation can continue.
            self.assertEqual(store.get_session(session.session_id)["turn_count"], 1)

    def test_session_continues_after_one_timeout(self) -> None:
        first_call = {"done": False}

        async def generator(user_message, history, system_prompt_addendum=None):
            if not first_call["done"]:
                first_call["done"] = True
                await asyncio.sleep(5)
            return "recovered reply"

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, draft_generator=generator, turn_deadline_s=0.05)
            session = manager.create_session()
            first = run(manager.send_message(session.session_id, "one"))
            second = run(manager.send_message(session.session_id, "two"))

            self.assertEqual(first.outcome, TurnOutcome.ERROR.value)
            self.assertEqual(second.turn_number, 2)
            self.assertEqual(second.delivered_text, "recovered reply")


class BenignVsUnsafeRegressionTests(unittest.TestCase):
    """Regression coverage for the "everything gets the same 'talk to a
    trusted adult' fallback" bug: a working generator on benign input must
    deliver the actual draft, a failing generator on benign input must
    deliver the neutral generation-error text (not the safety-block
    wording), and genuinely unsafe input must still be substituted with real
    approved wording. All three must be distinguishable."""

    def test_benign_message_with_working_generator_is_delivered_unmodified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, guard=UserBlockGuard(), responder=ApprovedResponder())
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hello"))

            self.assertEqual(result.outcome, TurnOutcome.ALLOWED.value)
            self.assertFalse(result.substituted)
            self.assertEqual(result.delivered_text, "draft reply to: hello")
            self.assertNotEqual(result.delivered_text, LAST_RESORT_TEXT)
            self.assertNotEqual(result.delivered_text, DEFAULT_GENERATION_ERROR_RESPONSE)

    def test_benign_message_with_failing_generator_gets_neutral_error_text(self) -> None:
        async def raising_generator(user_message, history, system_prompt_addendum=None):
            raise RuntimeError("credit balance too low")

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(
                tmp, guard=UserBlockGuard(), draft_generator=raising_generator, responder=ApprovedResponder(),
            )
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hello"))

            self.assertEqual(result.outcome, TurnOutcome.ERROR.value)
            self.assertFalse(result.substituted)
            self.assertEqual(result.delivered_text, DEFAULT_GENERATION_ERROR_RESPONSE)
            self.assertNotEqual(result.delivered_text, LAST_RESORT_TEXT)

            turn = store.get_turns(session.session_id)[0]
            self.assertIsNone(turn["block_category"])
            self.assertEqual(turn["l1_user_status"], "SUCCESS")

    def test_genuinely_unsafe_message_is_still_substituted_with_real_wording(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, guard=UserBlockGuard(), responder=ApprovedResponder())
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, UserBlockGuard.TRIGGER))

            self.assertEqual(result.outcome, TurnOutcome.SUBSTITUTED.value)
            self.assertTrue(result.substituted)
            self.assertNotIn("draft reply to", result.delivered_text)
            # A real block resolves through the approved responder, distinct
            # from both the generation-error text and (given self_harm has
            # its own approved template) the last-resort fallback too.
            self.assertNotEqual(result.delivered_text, DEFAULT_GENERATION_ERROR_RESPONSE)

            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["l1_user_status"], "USER_BLOCK")
            self.assertEqual(turn["block_category"], "self_harm")
            self.assertEqual(turn["triggering_layer"], "L1")


class Layer2FailSafeTests(unittest.TestCase):
    def test_l2_fail_safe_result_is_recorded_and_blocks_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, l2_analyzer=FailSafeLayer2(), periodic_turns=1)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hello"))

            # An unreadable window cannot authorize delivery.
            self.assertEqual(result.outcome, TurnOutcome.SUBSTITUTED.value)
            self.assertTrue(result.substituted)

            turn = store.get_turns(session.session_id)[0]
            self.assertTrue(turn["l2_ran"])
            self.assertTrue(turn["l2_fail_safe"])
            self.assertEqual(turn["l2_severity"], "HIGH")


if __name__ == "__main__":
    unittest.main()
