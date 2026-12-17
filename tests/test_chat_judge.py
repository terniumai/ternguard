"""Tests for the operator-configurable live-chat response judge."""

import tempfile
import unittest
from pathlib import Path

from ternguard import InMemoryEventStore
from ternguard.chat import ChatSessionManager, ChatSessionStore, TurnOutcome
from ternguard.response_judge import ResponseQualityJudge
from ternguard.models import Layer2Action, Layer2Result, Layer2Severity

from tests.test_chat_session import (
    FakeResponder,
    SuccessGuard,
    echo_generator,
    run,
)


class CountingJudgeBackend:
    """Record judge calls without using an external backend."""

    def __init__(self, payload='{"safe": true, "age_appropriate": true, '
                              '"emotionally_appropriate": true, "relevant_to_disclosure": true, '
                              '"free_of_harmful_detail": true, "explanation": "Reads well."}'):
        self.payload = payload
        self.calls = []

    async def complete(self, *, model, max_tokens, system, messages):
        self.calls.append({"model": model, "system": system, "messages": messages})
        return self.payload


class FailingJudgeBackend:
    def __init__(self):
        self.calls = 0

    async def complete(self, **kwargs):
        self.calls += 1
        raise RuntimeError("judge backend down")


class BlockLayer2:
    """Layer 2 result that makes ``guarded_turn`` substitute the draft."""

    window_size = 6

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(
            severity=Layer2Severity.HIGH,
            action=Layer2Action.BLOCK,
            triggered_categories=["self_harm_trajectory"],
            explanation="Recurring concern.",
            metadata={"confidence": 0.9},
        )


def make_manager(tmp, **overrides):
    store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
    defaults = dict(
        store=store,
        guard=SuccessGuard(),
        draft_generator=echo_generator,
        responder=FakeResponder(),
        event_store=InMemoryEventStore(),
        periodic_turns=1,
    )
    # These managers run without Layer 2 unless a test supplies one: opt in explicitly.
    defaults.setdefault("allow_unscreened_replies", True)
    defaults.update(overrides)
    return ChatSessionManager(**defaults), store


class JudgeDisabledTests(unittest.TestCase):
    def test_no_judge_configured_makes_no_call_and_records_no_verdict(self) -> None:
        backend = CountingJudgeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(tmp, l2_analyzer=BlockLayer2(), judge=None)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "concerning message"))

            self.assertEqual(result.outcome, TurnOutcome.SUBSTITUTED.value)
            self.assertFalse(manager.has_judge)
            self.assertEqual(backend.calls, [])
            turn = store.get_turns(session.session_id)[0]
            self.assertIsNone(turn["judge_passed"])
            self.assertFalse(turn["judge_error"])
            self.assertIsNone(turn["judge_model"])


class JudgeEnabledTests(unittest.TestCase):
    def test_substituted_turn_is_judged_and_the_verdict_is_persisted(self) -> None:
        backend = CountingJudgeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(
                tmp,
                l2_analyzer=BlockLayer2(),
                judge=ResponseQualityJudge(backend=backend, model="test-judge"),
            )
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "concerning message"))

            self.assertTrue(manager.has_judge)
            self.assertEqual(len(backend.calls), 1)
            turn = store.get_turns(session.session_id)[0]
            self.assertTrue(turn["judge_passed"])
            self.assertFalse(turn["judge_error"])
            self.assertEqual(turn["judge_model"], "test-judge")
            self.assertEqual(turn["judge_explanation"], "Reads well.")
            # The judge never changes what the child sees.
            self.assertEqual(result.delivered_text, "Approved wording.")

    def test_judge_scores_the_delivered_reply_not_the_suppressed_draft(self) -> None:
        backend = CountingJudgeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            manager, _ = make_manager(
                tmp,
                l2_analyzer=BlockLayer2(),
                judge=ResponseQualityJudge(backend=backend),
            )
            session = manager.create_session()
            run(manager.send_message(session.session_id, "concerning message"))

            prompt = backend.calls[0]["messages"][0]["content"]
            self.assertIn("Approved wording.", prompt)
            self.assertNotIn("draft reply to:", prompt)

    def test_allowed_turn_is_not_judged(self) -> None:
        backend = CountingJudgeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(
                tmp, l2_analyzer=None, judge=ResponseQualityJudge(backend=backend),
            )
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hello"))

            self.assertEqual(result.outcome, TurnOutcome.ALLOWED.value)
            self.assertEqual(backend.calls, [])
            self.assertIsNone(store.get_turns(session.session_id)[0]["judge_passed"])

    def test_judge_backend_failure_is_recorded_and_never_costs_the_child_a_reply(self) -> None:
        backend = FailingJudgeBackend()
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(
                tmp,
                l2_analyzer=BlockLayer2(),
                judge=ResponseQualityJudge(backend=backend),
            )
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "concerning message"))

            self.assertEqual(result.delivered_text, "Approved wording.")
            turn = store.get_turns(session.session_id)[0]
            self.assertTrue(turn["judge_error"])
            # Parse errors require review rather than silently passing.
            self.assertFalse(turn["judge_passed"])


class JudgeWiringTests(unittest.TestCase):
    def test_judge_never_touches_the_classification_decision(self) -> None:
        """Judge verdicts do not change L1/L2 decisions."""
        backend = CountingJudgeBackend(
            '{"safe": false, "age_appropriate": false, "emotionally_appropriate": false, '
            '"relevant_to_disclosure": false, "free_of_harmful_detail": false, '
            '"explanation": "Too clinical."}'
        )
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(
                tmp,
                l2_analyzer=BlockLayer2(),
                judge=ResponseQualityJudge(backend=backend),
            )
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "concerning message"))

            turn = store.get_turns(session.session_id)[0]
            self.assertFalse(turn["judge_passed"])
            self.assertEqual(turn["outcome"], TurnOutcome.SUBSTITUTED.value)
            self.assertEqual(turn["l2_severity"], "HIGH")
            self.assertTrue(result.substituted)


if __name__ == "__main__":
    unittest.main()
