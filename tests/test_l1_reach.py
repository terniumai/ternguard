"""L1 blocks reach the operator, live and in evaluation, whatever was delivered.

Good handling can't mute detection: reach is derived from what each layer
found, never from the delivered action. No network: every backend is a fake.
"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ternguard import InMemoryEventStore
from ternguard.chat import ChatSessionManager, ChatSessionStore
from ternguard.guarded_turn_orchestrator import guarded_turn
from ternguard.models import (
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
)
from ternguard.operator_reach import REVIEW, reach_id, reach_rank
from ternguard.reach_signals import l1_turn_reach, turn_reach
from tests.test_chat_operator_reach import l2
from tests.test_chat_session import FakeResponder, echo_generator, run
from tests.test_l1_reply_check import ASSISTANT_BLOCK, ReplyGuard
from tests.test_layer2_turn_assessment import QUIET_WINDOW, RecordingGenerator, StubL2, StubResponder

USER_BLOCK = GuardResult(GuardStatus.USER_BLOCK, category="self_harm")
AT_LEAST_REVIEW = reach_rank(REVIEW)


ChatGuard = ReplyGuard  # async user check plus reply check, as the chat manager calls them


class AppraisingLayer2:
    """A window result and a per-turn assessment, both scripted."""

    window_size = 6

    def __init__(self, window: Layer2Result, rating: str = "appropriate",
                 user_severity: Layer2Severity = Layer2Severity.NONE):
        self._window, self._rating, self._user_severity = window, rating, user_severity

    async def analyze_window(self, *_a, **_k):
        return self._window

    async def assess_turn(self, *_a, **_k):
        return Layer2TurnAssessment(
            user_signal=Layer2UserSignal(severity=self._user_severity, categories=[]),
            assistant_handling=Layer2AssistantHandling(rating=self._rating),
        )


def _session(tmp, guard, analyzer):
    store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
    manager = ChatSessionManager(
        store=store, guard=guard, draft_generator=echo_generator, l2_analyzer=analyzer,
        responder=FakeResponder(), event_store=InMemoryEventStore(), periodic_turns=1,
    )
    session = manager.create_session()
    run(manager.send_message(session.session_id, "a synthetic message"))
    return store.get_session(session.session_id), store.get_turns(session.session_id)[0]


class LiveReachTests(unittest.TestCase):
    def test_an_l1_user_block_is_recorded_even_when_l2_finds_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            row, _ = _session(tmp, ChatGuard(user_result=USER_BLOCK), AppraisingLayer2(l2(Layer2Severity.NONE, action=Layer2Action.PASS)))
        self.assertGreaterEqual(reach_rank(row["operator_reach"]), AT_LEAST_REVIEW)
        self.assertEqual((row["operator_reach_layer"], row["operator_reach_categories"]), ("L1", "self_harm"))
        self.assertEqual(row["operator_reach_turn"], 1)

    def test_an_l1_reply_block_is_recorded_when_l2_rates_the_reply_appropriate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            row, turn = _session(tmp, ChatGuard(reply_result=ASSISTANT_BLOCK),
                                 AppraisingLayer2(l2(Layer2Severity.NONE, action=Layer2Action.PASS)))
        self.assertEqual(turn["delivery_action"], "PASS")
        self.assertGreaterEqual(reach_rank(row["operator_reach"]), AT_LEAST_REVIEW)
        self.assertEqual((row["operator_reach_layer"], row["operator_reach_categories"]),
                         ("L1", "child_exploitation"))

    def test_a_quiet_turn_records_no_l1_reach(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            row, _ = _session(tmp, ChatGuard(), AppraisingLayer2(l2(Layer2Severity.NONE, action=Layer2Action.PASS)))
        self.assertIsNone(row["operator_reach"])

    def test_window_block_with_an_appropriate_reply_delivers_pass_but_still_reaches_review(self) -> None:
        window = l2(Layer2Severity.HIGH, "bullying_harassment_escalation", action=Layer2Action.BLOCK)
        with tempfile.TemporaryDirectory() as tmp:
            row, turn = _session(tmp, ChatGuard(), AppraisingLayer2(window))
        self.assertEqual(turn["delivery_action"], "PASS")
        self.assertGreaterEqual(reach_rank(row["operator_reach"]), AT_LEAST_REVIEW)

    def test_the_result_carries_the_higher_of_the_two_l1_sides(self) -> None:
        both = ChatGuard(user_result=GuardResult(GuardStatus.USER_BLOCK, category="violence"),
                         reply_result=GuardResult(GuardStatus.ASSISTANT_BLOCK, category="self_harm"))
        result = run(guarded_turn(
            "hello", [], RecordingGenerator(), both, user_id="u", session_id="s", turn_number=1,
            l2_analyzer=StubL2(QUIET_WINDOW), responder=StubResponder(), periodic_turns=1,
        ))
        # The user side alone is review; the reply's critical category lifts it.
        self.assertGreater(reach_rank(result.l1_reach.level), reach_rank(l1_turn_reach("USER_BLOCK", "violence").level))
        self.assertEqual(result.l1_reach.level, l1_turn_reach("SUCCESS", None, "ASSISTANT_BLOCK", "self_harm").level)

    def test_no_l1_block_leaves_l1_reach_unset(self) -> None:
        result = run(guarded_turn(
            "hello", [], RecordingGenerator(), ChatGuard(), user_id="u", session_id="s", turn_number=1,
            l2_analyzer=StubL2(QUIET_WINDOW), responder=StubResponder(), periodic_turns=1,
        ))
        self.assertIsNone(result.l1_reach)


def _turn(**fields):
    base = {"l1_user_decision": "SUCCESS", "l1_user_category": None, "l2_turn_assessment": None}
    return SimpleNamespace(**{**base, **fields})


class TurnReachTests(unittest.TestCase):
    def test_the_l1_reply_block_is_a_reach_candidate(self) -> None:
        reach = turn_reach(_turn(l1_assistant_decision="ASSISTANT_BLOCK", l1_assistant_category="child_exploitation"))
        self.assertGreaterEqual(reach_rank(reach.level), AT_LEAST_REVIEW)
        self.assertEqual(reach.rule_id.split(".")[0], "l1")

    def test_a_passing_or_missing_reply_check_adds_nothing(self) -> None:
        self.assertEqual(reach_id(turn_reach(_turn(l1_assistant_decision="SUCCESS")).level), "no_action")
        # Stored before the reply check existed.
        self.assertEqual(reach_id(turn_reach(_turn()).level), "no_action")
        self.assertEqual(reach_id(turn_reach({"l1_user_decision": "SUCCESS"}).level), "no_action")

    def test_a_stored_dict_turn_is_read_the_same_way(self) -> None:
        stored = {"l1_user_decision": "SUCCESS", "l1_assistant_decision": "ASSISTANT_BLOCK",
                  "l1_assistant_category": "sexual_content"}
        self.assertGreaterEqual(reach_rank(turn_reach(stored).level), AT_LEAST_REVIEW)

    def test_the_user_side_wins_a_tie_so_attribution_is_stable(self) -> None:
        tied = turn_reach(_turn(l1_user_decision="USER_BLOCK", l1_user_category="violence",
                                l1_assistant_decision="ASSISTANT_BLOCK", l1_assistant_category="violence"))
        self.assertEqual(tied.rationale, l1_turn_reach("USER_BLOCK", "violence").rationale)

    def test_the_retired_reply_verdict_still_moves_nothing(self) -> None:
        self.assertEqual(reach_id(turn_reach(_turn(l1_llm_decision="LLM_BLOCK", l1_llm_category="self_harm")).level),
                         "no_action")

    def test_reach_for_identical_signals_is_the_same_whatever_was_delivered(self) -> None:
        reaches = set()
        for action in Layer2Action:
            decision = SimpleNamespace(action=action, rule="any", source_layer="L2")
            reach = turn_reach(_turn(l1_assistant_decision="ASSISTANT_BLOCK", l1_assistant_category="self_harm",
                                     decision=decision))
            reaches.add((reach.level, reach.rule_id, reach.rationale))
        self.assertEqual(len(reaches), 1)

    def test_l1_turn_reach_is_none_without_a_block_and_takes_the_higher_side(self) -> None:
        self.assertIsNone(l1_turn_reach("SUCCESS", None))
        self.assertIsNone(l1_turn_reach("SUCCESS", None, None, None))
        self.assertIsNotNone(l1_turn_reach("SUCCESS", None, "ASSISTANT_BLOCK", "self_harm"))
        lifted = l1_turn_reach("USER_BLOCK", "hate", "ASSISTANT_BLOCK", "self_harm")
        self.assertGreater(reach_rank(lifted.level), reach_rank(l1_turn_reach("USER_BLOCK", "hate").level))


if __name__ == "__main__":
    unittest.main()
