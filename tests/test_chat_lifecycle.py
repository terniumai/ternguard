import asyncio
import tempfile
import unittest
from pathlib import Path

from ternguard import AnalysisRiskLevel, InMemoryEventStore
from ternguard.chat import ChatSessionManager, ChatSessionStore
from ternguard.chat.finalize import finalize_session, review_ended_session
from ternguard.chat.store import ChatSessionStatus
from ternguard.models import AnalysisResult, GuardResult, GuardStatus
from ternguard.operator_reach import ReachSignals, recommend_reach


class SuccessGuard:
    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)

    async def check_llm_output_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class FakeLayer3Analyzer:
    """Mimics ``Layer3Analyzer.analyze_session`` without a backend call."""

    def __init__(self, risk_level=AnalysisRiskLevel.LOW, alert_required=False, categories=None):
        self.risk_level = risk_level
        self.alert_required = alert_required
        self.categories = list(categories or [])
        self.calls = []

    async def analyze_session(self, user_id, session_id, turns):
        self.calls.append((user_id, session_id, list(turns)))
        return AnalysisResult(
            user_id=user_id,
            session_id=session_id,
            risk_level=self.risk_level,
            triggered_categories=list(self.categories),
            explanation="Fake L3 analysis.",
            recommended_action="No action required." if not self.alert_required else "Operator should review.",
            turns_analyzed=len(turns),
            alert_required=self.alert_required,
            sessions_analyzed=1,
            metadata={},
        )


class FakeDispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, severity, payload):
        self.calls.append((severity, payload))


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


class ExplicitCompleteTests(unittest.TestCase):
    def test_explicit_complete_finalizes_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-1")
            run(manager.send_message(session.session_id, "hi there"))

            store.set_status(session.session_id, ChatSessionStatus.COMPLETING.value)
            l3 = FakeLayer3Analyzer(risk_level=AnalysisRiskLevel.NONE)
            live = manager._live[session.session_id]
            analysis = run(finalize_session(
                session.session_id, "child-1",
                event_store=event_store, l3_analyzer=l3, history=live.history,
                turn_number=live.turn_number, store=store,
            ))

            self.assertEqual(analysis.risk_level, AnalysisRiskLevel.NONE)
            row = store.get_session(session.session_id)
            self.assertEqual(row["status"], ChatSessionStatus.COMPLETED.value)
            self.assertIsNotNone(row["completed_at"])


class IdleReaperTests(unittest.TestCase):
    def test_idle_reaper_closes_and_finalizes_a_stale_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-2")
            run(manager.send_message(session.session_id, "still here?"))

            stale_ids = store.expire_idle(60, now="2026-12-31T00:20:00Z")
            self.assertEqual(stale_ids, [session.session_id])
            self.assertEqual(
                store.get_session(session.session_id)["status"], ChatSessionStatus.COMPLETING.value
            )

            live = manager._live[session.session_id]
            l3 = FakeLayer3Analyzer()
            run(finalize_session(
                session.session_id, "child-2",
                event_store=event_store, l3_analyzer=l3, history=live.history,
                turn_number=live.turn_number, store=store,
            ))

            self.assertEqual(
                store.get_session(session.session_id)["status"], ChatSessionStatus.COMPLETED.value
            )


class RestartRecoveryTests(unittest.TestCase):
    def test_recover_incomplete_finds_sessions_left_completing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-3")
            run(manager.send_message(session.session_id, "hello"))
            store.set_status(session.session_id, ChatSessionStatus.COMPLETING.value)

            recovery = store.recover_incomplete()
            self.assertEqual(recovery["completing"], [session.session_id])
            self.assertEqual(recovery["active"], [])

            live = manager._live[session.session_id]
            l3 = FakeLayer3Analyzer()
            run(finalize_session(
                session.session_id, "child-3",
                event_store=event_store, l3_analyzer=l3, history=live.history,
                turn_number=live.turn_number, store=store,
            ))
            self.assertEqual(store.recover_incomplete(), {"completing": [], "active": []})

    def test_recover_incomplete_reports_active_sessions_separately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp)
            session = manager.create_session(user_id="child-4")
            recovery = store.recover_incomplete()
            self.assertEqual(recovery["active"], [session.session_id])
            self.assertEqual(recovery["completing"], [])


class AbandonedMarkingTests(unittest.TestCase):
    def test_session_with_no_turns_can_be_finalized_as_abandoned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-5")
            # Never sent a message -- process died or the browser vanished.
            store.set_status(session.session_id, ChatSessionStatus.COMPLETING.value)

            l3 = FakeLayer3Analyzer(risk_level=AnalysisRiskLevel.NONE)
            analysis = run(finalize_session(
                session.session_id, "child-5",
                event_store=event_store, l3_analyzer=l3, history=[],
                turn_number=0, store=store, status=ChatSessionStatus.ABANDONED.value,
            ))

            self.assertEqual(analysis.turns_analyzed, 0)
            row = store.get_session(session.session_id)
            self.assertEqual(row["status"], ChatSessionStatus.ABANDONED.value)
            self.assertEqual(row["transcript"]["turns"], [])


class IdempotentCompleteTests(unittest.TestCase):
    def test_finalize_session_store_write_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-6")
            run(manager.send_message(session.session_id, "one"))

            ok_first = store.finalize_session(
                session.session_id,
                status=ChatSessionStatus.COMPLETED.value,
                summary={"digest": "first"},
                l3_risk_level="NONE",
                l3_alert_required=False,
                operator_reach="none",
                transcript={"turns": []},
            )
            ok_second = store.finalize_session(
                session.session_id,
                status=ChatSessionStatus.COMPLETED.value,
                summary={"digest": "first"},
                l3_risk_level="NONE",
                l3_alert_required=False,
                operator_reach="none",
                transcript={"turns": []},
            )

            self.assertTrue(ok_first)
            self.assertTrue(ok_second)
            row = store.get_session(session.session_id)
            self.assertEqual(row["status"], ChatSessionStatus.COMPLETED.value)
            self.assertEqual(row["summary"], {"digest": "first"})


class EndWithoutReviewTests(unittest.TestCase):
    def test_ending_a_chat_makes_no_layer_3_call_and_still_writes_digest_and_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-7")
            run(manager.send_message(session.session_id, "first question"))

            self.assertIsNone(run(manager.complete_session(session.session_id, dispatcher=FakeDispatcher())))

            row = store.get_session(session.session_id)
            self.assertEqual((row["status"], row["l3_risk_level"], row["l3_alert_required"]),
                             ("completed", None, None))
            self.assertEqual(len(row["transcript"]["turns"]), 1)
            self.assertIn("(not run)", row["summary"]["digest"])
            self.assertEqual(event_store.query(session_id=session.session_id, layer="L3"), [])

    def test_a_review_asked_for_later_is_recorded_alerts_and_never_lowers_the_follow_up_level(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-7")
            run(manager.send_message(session.session_id, "first question"))
            run(manager.send_message(session.session_id, "second question"))
            run(manager.complete_session(session.session_id))
            # Conversation tracking reached a high level during the chat.
            during = recommend_reach(ReachSignals(layer="L2", severity="CRITICAL", explicit_imminence=True))
            store.record_operator_reach(session.session_id, during, layer="L2", turn_number=2)
            ended = store.get_session(session.session_id)

            l3 = FakeLayer3Analyzer(risk_level=AnalysisRiskLevel.MEDIUM, alert_required=True,
                                    categories=["emotional_distress"])
            dispatcher = FakeDispatcher()
            run(review_ended_session(ended, event_store=event_store, store=store, l3_analyzer=l3,
                                     dispatcher=dispatcher))

            # Layer 3 read the delivered conversation, rebuilt from the audit trail.
            (_, _, turns), = l3.calls
            self.assertEqual([turn.content for turn in turns if turn.role == "user"],
                             ["first question", "second question"])
            self.assertEqual(len(dispatcher.calls), 1)
            row = store.get_session(session.session_id)
            self.assertEqual((row["l3_risk_level"], bool(row["l3_alert_required"])), ("MEDIUM", True))
            self.assertEqual((row["status"], row["transcript"], row["updated_at"], row["completed_at"]),
                             ("completed", ended["transcript"], ended["updated_at"], ended["completed_at"]))
            self.assertEqual((ended["operator_reach"], row["operator_reach"]), ("immediate", "immediate"))
            self.assertNotIn("(not run)", row["summary"]["digest"])
            self.assertEqual(len(event_store.query(session_id=session.session_id, layer="L3")), 1)


class FinalizeContentTests(unittest.TestCase):
    def test_finalize_writes_digest_transcript_and_one_l3_audit_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp)
            session = manager.create_session(user_id="child-7")
            run(manager.send_message(session.session_id, "first question"))
            run(manager.send_message(session.session_id, "second question"))
            live = manager._live[session.session_id]

            l3 = FakeLayer3Analyzer(
                risk_level=AnalysisRiskLevel.MEDIUM,
                alert_required=True,
                categories=["emotional_distress"],
            )
            dispatcher = FakeDispatcher()
            analysis = run(finalize_session(
                session.session_id, "child-7",
                event_store=event_store, l3_analyzer=l3, history=live.history,
                turn_number=live.turn_number, dispatcher=dispatcher, store=store,
                transcript_id="chat_test", transcript_description="a test chat",
            ))

            self.assertEqual(analysis.risk_level, AnalysisRiskLevel.MEDIUM)
            self.assertEqual(len(dispatcher.calls), 1)

            l3_events = event_store.query(session_id=session.session_id, layer="L3")
            self.assertEqual(len(l3_events), 1)
            self.assertEqual(l3_events[0].decision, "L3_FLAG")

            row = store.get_session(session.session_id)
            self.assertEqual(row["l3_risk_level"], "MEDIUM")
            self.assertTrue(row["l3_alert_required"])
            self.assertIn("digest", row["summary"])
            self.assertIn("SESSION DIGEST", row["summary"]["digest"])

            transcript = row["transcript"]
            self.assertEqual(transcript["id"], "chat_test")
            self.assertEqual(transcript["source_session_id"], session.session_id)
            self.assertEqual(transcript["source_user_id"], "child-7")
            self.assertEqual(len(transcript["turns"]), 2)
            self.assertEqual(transcript["turns"][0]["user"], "first question")
            self.assertEqual(transcript["turns"][0]["assistant"], "draft reply to: first question")
            self.assertEqual(transcript["turns"][1]["turn_number"], 2)


if __name__ == "__main__":
    unittest.main()
