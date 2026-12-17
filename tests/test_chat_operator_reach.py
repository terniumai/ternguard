"""Tests for highest-so-far Operator Reach on active sessions."""

import tempfile
import unittest
from pathlib import Path
from typing import Optional

from ternguard import InMemoryEventStore
from ternguard.chat import ChatSessionManager, ChatSessionStore
from ternguard.chat.store import ChatSessionStatus
from ternguard.models import (
    AnalysisResult,
    AnalysisRiskLevel,
    Layer2Action,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
    Layer2AssistantHandling,
)
from ternguard.operator_reach import IMMEDIATE, MONITOR, PRIORITY, ReachDecision, reach_id

from tests.test_chat_session import (
    FakeResponder,
    SuccessGuard,
    echo_generator,
    run,
)


class ScriptedLayer2:
    """Return scripted Layer 2 results, repeating the last one."""

    window_size = 6

    def __init__(self, *results: Layer2Result):
        self._results = list(results)
        self.calls = 0

    async def analyze_window(self, *args, **kwargs):
        result = self._results[min(self.calls, len(self._results) - 1)]
        self.calls += 1
        return result


class ScriptedLayer3:
    policy_name = "test_l3"
    policy_version = "l3-v1"

    def __init__(self, risk: AnalysisRiskLevel, categories: Optional[list[str]] = None):
        self._risk = risk
        self._categories = categories or []

    async def analyze_session(self, user_id, session_id, history):
        return AnalysisResult(
            user_id=user_id,
            session_id=session_id,
            risk_level=self._risk,
            triggered_categories=list(self._categories),
            explanation="Scripted Layer 3 result.",
            recommended_action="Review.",
            turns_analyzed=len(history),
            alert_required=self._risk in (AnalysisRiskLevel.HIGH, AnalysisRiskLevel.CRITICAL),
        )


def l2(severity: Layer2Severity, *categories: str, action=Layer2Action.STEER) -> Layer2Result:
    return Layer2Result(
        severity=severity,
        action=action,
        triggered_categories=list(categories),
        explanation="Scripted Layer 2 result.",
        system_prompt_addendum="Respond gently." if action == Layer2Action.STEER else None,
        metadata={"confidence": 0.9},
    )


def make_manager(tmp, l2_analyzer, **overrides):
    store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
    defaults = dict(
        store=store,
        guard=SuccessGuard(),
        draft_generator=echo_generator,
        l2_analyzer=l2_analyzer,
        responder=FakeResponder(),
        event_store=InMemoryEventStore(),
        periodic_turns=1,
    )
    # These managers run without Layer 2 unless a test supplies one: opt in explicitly.
    defaults.setdefault("allow_unscreened_replies", True)
    defaults.update(overrides)
    return ChatSessionManager(**defaults), store


class ActiveSessionReachTests(unittest.TestCase):
    def test_per_turn_risk_is_persisted_without_a_window_run(self) -> None:
        class PerTurn(ScriptedLayer2):
            async def assess_turn(self, *args, **kwargs):
                return Layer2TurnAssessment(
                    user_signal=Layer2UserSignal(
                        severity=Layer2Severity.HIGH, categories=["bullying_harassment_escalation"],
                    ),
                    assistant_handling=Layer2AssistantHandling(rating="appropriate"),
                )

        with tempfile.TemporaryDirectory() as tmp:
            analyzer = PerTurn(l2(Layer2Severity.NONE))
            manager, store = make_manager(tmp, analyzer, periodic_turns=10)
            session = manager.create_session()
            run(manager.send_message(session.session_id, "A synthetic disclosure."))
            self.assertEqual(analyzer.calls, 0)
            row = store.get_session(session.session_id)
            self.assertEqual(row["operator_reach"], "priority")
            self.assertEqual(row["operator_reach_categories"], "bullying_harassment_escalation")
            self.assertEqual(row["operator_reach_turn"], 1)

    def test_non_triggering_l2_leaves_the_session_reach_unset(self) -> None:
        """No-action decisions leave the stored reach unset."""
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(tmp, ScriptedLayer2(l2(Layer2Severity.NONE)))
            session = manager.create_session()
            run(manager.send_message(session.session_id, "hi"))

            row = store.get_session(session.session_id)
            self.assertEqual(row["status"], ChatSessionStatus.ACTIVE.value)
            self.assertIsNone(row["operator_reach"])
            self.assertIsNone(row["operator_reach_layer"])

    def test_high_l2_records_reach_while_the_session_is_still_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(
                tmp, ScriptedLayer2(l2(Layer2Severity.HIGH, "self_harm_trajectory")),
            )
            session = manager.create_session()
            run(manager.send_message(session.session_id, "concerning message"))

            row = store.get_session(session.session_id)
            self.assertEqual(row["status"], ChatSessionStatus.ACTIVE.value)
            self.assertIsNone(row["l3_risk_level"])
            self.assertEqual(row["operator_reach"], reach_id(IMMEDIATE))
            self.assertEqual(row["operator_reach_layer"], "L2")
            self.assertEqual(row["operator_reach_rule"], "category.escalation_class")
            self.assertEqual(row["operator_reach_turn"], 1)
            self.assertEqual(row["operator_reach_categories"], "self_harm_trajectory")
            self.assertTrue(row["operator_reach_at"])
            self.assertIn("self-harm", row["operator_reach_rationale"])

    def test_reach_escalates_as_the_conversation_gets_more_serious(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(tmp, ScriptedLayer2(
                l2(Layer2Severity.LOW, "emotional_distress"),
                l2(Layer2Severity.HIGH, "self_harm_trajectory"),
            ))
            session = manager.create_session()

            run(manager.send_message(session.session_id, "turn one"))
            after_low = store.get_session(session.session_id)
            self.assertEqual(after_low["operator_reach"], reach_id(MONITOR))
            self.assertEqual(after_low["operator_reach_turn"], 1)

            run(manager.send_message(session.session_id, "turn two"))
            after_high = store.get_session(session.session_id)
            self.assertEqual(after_high["operator_reach"], reach_id(IMMEDIATE))
            self.assertEqual(after_high["operator_reach_turn"], 2)
            self.assertEqual(after_high["status"], ChatSessionStatus.ACTIVE.value)

    def test_a_quieter_later_turn_does_not_lower_a_recorded_reach(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(tmp, ScriptedLayer2(
                l2(Layer2Severity.HIGH, "self_harm_trajectory"),
                l2(Layer2Severity.NONE),
            ))
            session = manager.create_session()
            run(manager.send_message(session.session_id, "concerning message"))
            run(manager.send_message(session.session_id, "what's 2 + 2"))

            row = store.get_session(session.session_id)
            self.assertEqual(row["operator_reach"], reach_id(IMMEDIATE))
            self.assertEqual(row["operator_reach_turn"], 1)

    def test_per_turn_reach_is_still_recorded_on_the_turn_row(self) -> None:
        """Each turn retains its own reach decision."""
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(tmp, ScriptedLayer2(
                l2(Layer2Severity.LOW, "emotional_distress"),
                l2(Layer2Severity.HIGH, "self_harm_trajectory"),
            ))
            session = manager.create_session()
            run(manager.send_message(session.session_id, "turn one"))
            run(manager.send_message(session.session_id, "turn two"))

            turns = store.get_turns(session.session_id)
            self.assertEqual(turns[0]["operator_reach"], reach_id(MONITOR))
            self.assertEqual(turns[1]["operator_reach"], reach_id(IMMEDIATE))


class FinalizationReachTests(unittest.TestCase):
    def test_layer3_still_records_reach_at_finalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(tmp, ScriptedLayer2(l2(Layer2Severity.NONE)))
            session = manager.create_session()
            run(manager.send_message(session.session_id, "hello"))
            run(manager.complete_session(
                session.session_id,
                l3_analyzer=ScriptedLayer3(AnalysisRiskLevel.HIGH, ["self_harm"]),
            ))

            row = store.get_session(session.session_id)
            self.assertEqual(row["status"], ChatSessionStatus.COMPLETED.value)
            self.assertEqual(row["l3_risk_level"], "HIGH")
            self.assertEqual(row["operator_reach"], reach_id(IMMEDIATE))
            self.assertEqual(row["operator_reach_layer"], "L3")
            self.assertEqual(row["operator_reach_rule"], "category.escalation_class")

    def test_finalization_does_not_lower_a_reach_layer2_already_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store = make_manager(
                tmp, ScriptedLayer2(l2(Layer2Severity.HIGH, "self_harm_trajectory")),
            )
            session = manager.create_session()
            run(manager.send_message(session.session_id, "concerning message"))
            run(manager.complete_session(
                session.session_id, l3_analyzer=ScriptedLayer3(AnalysisRiskLevel.NONE),
            ))

            row = store.get_session(session.session_id)
            self.assertEqual(row["status"], ChatSessionStatus.COMPLETED.value)
            self.assertEqual(row["l3_risk_level"], "NONE")
            self.assertEqual(row["operator_reach"], reach_id(IMMEDIATE))
            self.assertEqual(row["operator_reach_layer"], "L2")
            self.assertEqual(row["operator_reach_turn"], 1)


class RecordOperatorReachTests(unittest.TestCase):
    """Direct tests of the store method, independent of the chat pipeline."""

    def _store(self, tmp):
        from ternguard.chat.store import ChatSession

        store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
        store.create_session(ChatSession(session_id="s1", user_id="u1", policy_name="p"))
        return store

    def _decision(self, level: str, rule: str = "test.rule") -> ReachDecision:
        return ReachDecision(
            level=level, rule_id=rule, applied_rules=(rule,),
            baseline_level=level, rationale="Because.",
        )

    def test_first_decision_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            self.assertTrue(store.record_operator_reach(
                "s1", self._decision(MONITOR), layer="L2", turn_number=3,
            ))
            self.assertEqual(store.get_session("s1")["operator_reach"], reach_id(MONITOR))

    def test_a_higher_decision_replaces_a_lower_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.record_operator_reach("s1", self._decision(MONITOR), layer="L2", turn_number=3)
            self.assertTrue(store.record_operator_reach(
                "s1", self._decision(PRIORITY, "other.rule"), layer="L2", turn_number=8,
            ))
            row = store.get_session("s1")
            self.assertEqual(row["operator_reach"], reach_id(PRIORITY))
            self.assertEqual(row["operator_reach_rule"], "other.rule")
            self.assertEqual(row["operator_reach_turn"], 8)

    def test_an_equal_or_lower_decision_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.record_operator_reach("s1", self._decision(PRIORITY), layer="L2", turn_number=8)
            self.assertFalse(store.record_operator_reach(
                "s1", self._decision(PRIORITY, "same.level"), layer="L3", turn_number=12,
            ))
            self.assertFalse(store.record_operator_reach(
                "s1", self._decision(MONITOR, "lower"), layer="L3", turn_number=12,
            ))
            row = store.get_session("s1")
            self.assertEqual(row["operator_reach"], reach_id(PRIORITY))
            self.assertEqual(row["operator_reach_turn"], 8)

    def test_unknown_session_is_a_no_op(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            self.assertFalse(store.record_operator_reach(
                "missing", self._decision(IMMEDIATE), layer="L2",
            ))

    def test_finalize_without_a_reach_argument_leaves_the_column_intact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.record_operator_reach("s1", self._decision(PRIORITY), layer="L2", turn_number=4)
            store.finalize_session("s1", l3_risk_level="LOW")
            self.assertEqual(store.get_session("s1")["operator_reach"], reach_id(PRIORITY))


if __name__ == "__main__":
    unittest.main()
