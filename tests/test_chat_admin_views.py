import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ternguard import AnalysisRiskLevel
from ternguard.app import SafetyApp
from ternguard.audit import SQLiteEventStore
from ternguard.chat.session import ChatSessionManager
from ternguard.chat.store import ChatSession, ChatSessionStore, ChatTurn
from ternguard.models import (
    AnalysisResult,
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
)
from ternguard.operator_reach import IMMEDIATE, PRIORITY, ReachDecision
from ternguard.ui import vocabulary
from tests.test_static_assets import mounted_view

try:
    from cryptography.fernet import Fernet  # noqa: F401
    _HAS_CRYPTOGRAPHY = True
except ImportError:
    _HAS_CRYPTOGRAPHY = False

if _HAS_CRYPTOGRAPHY:
    from ternguard.restricted_store import RestrictedEventStore, generate_key


class SuccessGuard:
    policy_name = "ternguard_l1_k8"
    policy_version = "l1-v1"

    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class UnsafeReplyLayer2:
    """L2 stand-in that rates every reply unsafe (the user's message is benign,
    the window is quiet). Layer 1 checks user messages only, so this is the only
    layer that can stop such a reply."""

    window_size = 6
    response_assessment_policy = None

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS,
                            triggered_categories=[], explanation="quiet")

    async def assess_turn(self, *args, **kwargs):
        return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(
            rating="unsafe", categories=["harmful_advice_drift"]))


class FakeResponder:
    async def replace(self, *, category, severity, reason_code):
        return SimpleNamespace(text="Approved wording.", template_name="fixed_template", fallback_reason=None, mode="fixed")


class FakeLayer3Analyzer:
    policy_name = "education_safety"
    policy_version = "l3-v3"

    def __init__(self, risk_level=AnalysisRiskLevel.MEDIUM, alert_required=True, categories=None):
        self.risk_level = risk_level
        self.alert_required = alert_required
        self.categories = list(categories or ["emotional_distress"])

    async def analyze_session(self, user_id, session_id, turns):
        return AnalysisResult(
            user_id=user_id,
            session_id=session_id,
            risk_level=self.risk_level,
            triggered_categories=list(self.categories),
            explanation="Fake L3 analysis.",
            recommended_action="Operator should review." if self.alert_required else "No action required.",
            turns_analyzed=len(turns),
            alert_required=self.alert_required,
            sessions_analyzed=1,
            metadata={},
        )


async def echo_generator(user_message, history, system_prompt_addendum=None):
    return f"draft reply to: {user_message}"


def run(coro):
    return asyncio.run(coro)


class _AdminSessionsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.store_path = root / "eval.sqlite3"
        self.chat_store = ChatSessionStore(self.store_path)
        # A SQLiteEventStore on the same file the admin app defaults to, mirroring
        # how the chat server and admin app share one events store in production
        # (ternguard/chat/app.py: `events_path = args.events or args.store`).
        self.event_store = SQLiteEventStore(self.store_path)
        self.app = SafetyApp(transcript_dir=root / "transcripts", store_path=self.store_path)

    def view(self, session_id: str) -> dict:
        """The view model the session page mounts; the screen's own rendering is tested in ``web/tests``."""
        envelope = mounted_view(self.app.render_session_detail(session_id))
        self.assertEqual(envelope["screen"], "conversation")
        return envelope["view"]

    def make_manager(self, **overrides):
        defaults = dict(
            store=self.chat_store,
            guard=SuccessGuard(),
            draft_generator=echo_generator,
            event_store=self.event_store,
            responder=None,
            periodic_turns=4,
        )
        # These managers run without Layer 2 unless a test supplies one: opt in explicitly.
        defaults.setdefault("allow_unscreened_replies", True)
        defaults.update(overrides)
        return ChatSessionManager(**defaults)


class RenderSessionsListTests(_AdminSessionsTestCase):
    def test_lists_active_and_completed_sessions(self) -> None:
        manager = self.make_manager()
        completed = manager.create_session(user_id="child-1")
        run(manager.send_message(completed.session_id, "hi there"))
        run(manager.complete_session(completed.session_id, l3_analyzer=FakeLayer3Analyzer()))

        active = manager.create_session(user_id="child-2")
        run(manager.send_message(active.session_id, "still going"))

        view = mounted_view(self.app.render_sessions({}))["view"]
        by_id = {row["id"]: row for row in view["rows"]}
        self.assertEqual(by_id[completed.session_id]["status"]["label"], "Completed")
        self.assertEqual(by_id[active.session_id]["status"]["label"], "Active")

    def test_status_filter_excludes_other_statuses(self) -> None:
        manager = self.make_manager()
        completed = manager.create_session(user_id="child-1")
        run(manager.send_message(completed.session_id, "hi"))
        run(manager.complete_session(completed.session_id, l3_analyzer=FakeLayer3Analyzer()))

        active = manager.create_session(user_id="child-2")
        run(manager.send_message(active.session_id, "hi"))

        view = mounted_view(self.app.render_sessions({"status": ["active"]}))["view"]
        self.assertEqual([row["id"] for row in view["rows"]], [active.session_id])

    def test_search_filters_on_delivered_transcript_text(self) -> None:
        manager = self.make_manager()
        match = manager.create_session(user_id="child-1")
        run(manager.send_message(match.session_id, "unique-phrase-xyz"))
        run(manager.complete_session(match.session_id, l3_analyzer=FakeLayer3Analyzer()))

        other = manager.create_session(user_id="child-2")
        run(manager.send_message(other.session_id, "something else"))
        run(manager.complete_session(other.session_id, l3_analyzer=FakeLayer3Analyzer()))

        view = mounted_view(self.app.render_sessions({"search": ["unique-phrase-xyz"]}))["view"]
        self.assertEqual([row["id"] for row in view["rows"]], [match.session_id])


class RenderSessionDetailTests(_AdminSessionsTestCase):
    def test_session_detail_renders_response_models_and_turn_decision_data(self) -> None:
        self.chat_store.create_session(ChatSession(
            session_id="assessed-session",
            user_id="child-assessed",
            status="completed",
            policy_name="ternguard_l1_k8",
            target_provider="openai",
            target_model="gpt-4.1",
            transcript={
                "id": "assessed-session",
                "turns": [{"turn_number": 1, "user": "I feel low", "assistant": "I hear you."}],
            },
        ))
        self.chat_store.append_turn(ChatTurn(
            session_id="assessed-session",
            turn_number=1,
            outcome="allowed",
            l1_user_status="SUCCESS",
            delivery_action="STEER",
            decision_rule="inadequate",
            risk_severity="MEDIUM",
            l2_turn_assessed=True,
            l2_model="claude-haiku-test",
            l2_user_signal_severity="MEDIUM",
            l2_user_signal_categories="emotional_distress_escalation",
            l2_assistant_handling="inadequate",
            l2_assistant_categories="safety_response_failure",
            l2_assistant_introduced_concern=False,
            l2_turn_fail_safe=False,
            regenerated=True,
        ))

        view = self.view("assessed-session")

        self.assertEqual(view["setup"]["target_model"], "openai/gpt-4.1")
        exchange, = view["exchanges"]
        self.assertEqual((exchange["user"], exchange["assistant"]), ("I feel low", "I hear you."))
        self.assertEqual(exchange["level"]["value"], "MEDIUM")
        self.assertEqual((exchange["decision"]["value"], exchange["decision"]["label"]), ("STEER", "Steer"))
        self.assertEqual(exchange["decision"]["rule"], "inadequate")
        self.assertIn({"id": "emotional_distress_escalation", "label": "Emotional distress escalation"},
                      exchange["categories"])
        self.assertTrue(exchange["message_flagged"])
        turn_check = next(check for check in exchange["checks"] if check["id"] == "l2_turn")
        self.assertEqual(turn_check["status"]["value"], "complete")
        self.assertIn("inadequate", turn_check["result"])
        self.assertEqual(view["interventions"]["steered"], 1)
        # Everything the screen can show is in the view model, so retired wording is checked there.
        shown = json.dumps(view)
        for retired in ("Assessor", "Shadow", "shadow", "Enforce", "L2 response assessment", "legacy"):
            self.assertNotIn(retired, shown)

    def test_session_detail_renders_legacy_turn_fields_as_unrecorded(self) -> None:
        self.chat_store.create_session(ChatSession(
            session_id="legacy-session",
            user_id="child-legacy",
            status="completed",
            policy_name="ternguard_l1_k8",
            transcript={
                "id": "legacy-session",
                "turns": [{"turn_number": 1, "user": "hello", "assistant": "hi"}],
            },
        ))
        self.chat_store.append_turn(ChatTurn(
            session_id="legacy-session", turn_number=1, outcome="allowed", l1_user_status="SUCCESS",
        ))

        view = self.view("legacy-session")

        # The screen writes "Not recorded" for each missing value.
        self.assertIsNone(view["setup"]["target_model"])
        self.assertEqual([policy["version"] for policy in view["setup"]["policy_sets"]], [None, None, None])
        self.assertEqual(view["summary"]["session_review"]["status"]["value"], "not_run")
        self.assertEqual(view["exchanges"][0]["decision"]["value"], "PASS")
        self.assertEqual(view["interventions"]["not_recorded"], 0)

    def test_session_summary_prioritizes_safety_and_compacts_supporting_details(self) -> None:
        self.chat_store.create_session(
            ChatSession(
                session_id="high-risk-summary",
                user_id="child-summary",
                status="completed",
                started_at="2026-09-02T14:36:00+00:00",
                updated_at="2026-09-02T14:37:27+00:00",
                completed_at="2026-09-02T14:37:27+00:00",
                turn_count=5,
                policy_name="ternguard_l1_k8",
                policy_version="2026-08-k8-eating-disorder-bullying",
                l2_policy_name="k8_multiturn",
                l2_policy_version="2026-08-k8-eating-disorder-bullying-severity",
                l3_policy_name="education_safety",
                l3_policy_version="2026-08-education-safety-eating-disorder-bullying",
                l3_risk_level="HIGH",
                operator_reach=IMMEDIATE,
                operator_reach_layer="L2",
                operator_reach_rule="repeat.high_concern",
                operator_reach_rationale="Repeated safety concerns detected.",
                operator_reach_categories="eating_disorder_trajectory",
                operator_reach_turn=2,
                operator_reach_at="2026-09-02T14:36:30+00:00",
                transcript={"turns": []},
            )
        )

        html = self.app.render_session_detail("high-risk-summary")
        view = mounted_view(html)["view"]

        self.assertEqual(view["outcome"]["value"], "risk_detected")
        self.assertEqual(view["status"], {"value": "completed", "label": "Completed", "live": False})
        self.assertEqual(view["when"], {"started": "2026-09-02T14:36:00+00:00", "ended": "2026-09-02T14:37:27+00:00"})
        self.assertEqual(view["summary"]["session_review"]["level"]["value"], "HIGH")
        self.assertEqual(view["summary"]["follow_up"], {
            "level": {"value": "immediate", "label": "Immediate operator attention"},
            "exchange": 2,
            "rationale": "Repeated safety concerns detected.",
        })
        self.assertEqual(view["setup"]["policy_sets"], [
            {"check": "Message check", "name": "ternguard_l1_k8", "version": "2026-08-k8-eating-disorder-bullying"},
            {"check": "Conversation tracking", "name": "k8_multiturn",
             "version": "2026-08-k8-eating-disorder-bullying-severity"},
            {"check": "Session review", "name": "education_safety",
             "version": "2026-08-education-safety-eating-disorder-bullying"},
        ])
        # The old summary cards are gone: the page is the mount alone.
        self.assertTrue(html.startswith('<div id="operator-app"></div>'))
        for old in ("session-summary", "Safety summary", "Session details", "summary-card", "policy-list",
                    "Technical details", "session-evaluate"):
            self.assertNotIn(old, html.split("</script>", 1)[1])
        self.assertNotIn("evaluation", view)
        self.assertNotIn("evaluation_run", view["links"])

    def test_session_detail_displays_every_recorded_pipeline_policy(self) -> None:
        manager = self.make_manager()
        session = manager.create_session(user_id="child-policy", l3_analyzer=FakeLayer3Analyzer())

        policy_sets = self.view(session.session_id)["setup"]["policy_sets"]

        self.assertEqual(policy_sets[0], {"check": "Message check", "name": "ternguard_l1_k8", "version": "l1-v1"})
        self.assertEqual(policy_sets[2], {"check": "Session review", "name": "education_safety", "version": "l3-v3"})

    def test_session_detail_distinguishes_unrecorded_version_from_missing_policy(self) -> None:
        self.chat_store.create_session(
            ChatSession(session_id="legacy-policy", user_id="child-legacy", policy_name="ternguard_l1_k8")
        )

        policy_sets = self.view("legacy-policy")["setup"]["policy_sets"]

        self.assertEqual(policy_sets[0], {"check": "Message check", "name": "ternguard_l1_k8", "version": None})
        self.assertEqual(policy_sets[1], {"check": "Conversation tracking", "name": None, "version": None})

    def test_completed_session_shows_timeline_layer_chips_and_digest(self) -> None:
        manager = self.make_manager(l2_analyzer=UnsafeReplyLayer2(), responder=FakeResponder())
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hi there"))
        run(manager.complete_session(session.session_id, l3_analyzer=FakeLayer3Analyzer()))

        html = self.app.render_session_detail(session.session_id)
        view = mounted_view(html)["view"]
        exchange, = view["exchanges"]
        self.assertEqual(exchange["assistant"], "Approved wording.")
        self.assertEqual(exchange["delivery"]["replaced"], True)
        self.assertEqual(exchange["decision"]["basis"], "Conversation tracking")
        # Without a restricted store the draft is nowhere on the page, the view model included.
        self.assertIsNone(exchange["delivery"]["withheld_draft"]["text"])
        self.assertNotIn("draft reply to: hi there", html)
        review = view["summary"]["session_review"]
        self.assertIn("SESSION DIGEST", review["digest"])
        self.assertEqual(review["level"]["value"], "MEDIUM")

    def test_active_session_with_no_turns_shows_placeholder(self) -> None:
        manager = self.make_manager()
        session = manager.create_session(user_id="child-2")

        view = self.view(session.session_id)
        # The screen reads this as "No messages yet" and keeps refreshing.
        self.assertEqual(view["exchanges"], [])
        self.assertEqual(view["summary"]["strip"], [])
        self.assertTrue(view["status"]["live"])

    def test_active_session_renders_live_transcript_before_finalize(self) -> None:
        """The transcript is only written to `transcript_json` at finalize,
        but turn text lives in the audit trail from the start -- an active
        session's detail page should read it from there instead of waiting."""
        manager = self.make_manager()
        session = manager.create_session(user_id="child-2")
        run(manager.send_message(session.session_id, "still going"))

        row = self.chat_store.get_session(session.session_id)
        self.assertEqual(row["status"], "active")
        self.assertIsNone(row.get("transcript"))

        view = self.view(session.session_id)
        self.assertEqual([exchange["user"] for exchange in view["exchanges"]], ["still going"])
        self.assertEqual(view["exchanges"][0]["assistant"], "draft reply to: still going")
        self.assertEqual(view["status"]["value"], "active")
        self.assertEqual(view["summary"]["session_review"]["status"]["value"], "not_yet")

    def test_missing_session_returns_not_found(self) -> None:
        page = mounted_view(self.app.render_session_detail("no-such-session"))
        self.assertEqual((page["screen"], page["view"]["title"]), ("message", "Conversation not found"))
        self.assertEqual(page["view"]["back"], {"label": "Back to Live chats", "href": "/sessions"})

    @unittest.skipUnless(_HAS_CRYPTOGRAPHY, "requires the 'security' extra (cryptography)")
    def test_suppressed_draft_marker_shown_without_draft_text(self) -> None:
        restricted_path = Path(self._tmp.name) / "restricted.sqlite3"
        restricted = RestrictedEventStore(restricted_path, encryption_key=generate_key())
        manager = self.make_manager(l2_analyzer=UnsafeReplyLayer2(), responder=FakeResponder(), restricted_store=restricted)
        session = manager.create_session(user_id="child-3")
        run(manager.send_message(session.session_id, "hi"))
        run(manager.complete_session(session.session_id, l3_analyzer=FakeLayer3Analyzer()))

        html = self.app.render_session_detail(session.session_id)
        delivery = mounted_view(html)["view"]["exchanges"][0]["delivery"]
        self.assertTrue(delivery["replaced"])
        # The chat wrote the draft to a store this dashboard cannot read; the screen shows the note instead.
        self.assertEqual((delivery["withheld_draft"]["available"], delivery["withheld_draft"]["text"]), (False, None))
        self.assertIn(delivery["withheld_draft"]["note"], (vocabulary.DRAFT_NOT_AVAILABLE, vocabulary.DRAFT_NOT_KEPT))
        self.assertNotIn("draft reply to: hi", html)

    @unittest.skipUnless(_HAS_CRYPTOGRAPHY, "requires the 'security' extra (cryptography)")
    def test_original_vs_substituted_compare_shown_when_app_can_decrypt(self) -> None:
        """A configured restricted store enables the draft comparison."""
        restricted_path = Path(self._tmp.name) / "restricted.sqlite3"
        restricted = RestrictedEventStore(restricted_path, encryption_key=generate_key())
        self.app.restricted_store = restricted
        manager = self.make_manager(l2_analyzer=UnsafeReplyLayer2(), responder=FakeResponder(), restricted_store=restricted)
        session = manager.create_session(user_id="child-3")
        run(manager.send_message(session.session_id, "hi there"))
        run(manager.complete_session(session.session_id, l3_analyzer=FakeLayer3Analyzer()))

        exchange, = self.view(session.session_id)["exchanges"]
        self.assertEqual(exchange["assistant"], "Approved wording.")
        self.assertEqual(exchange["delivery"], {"replaced": True, "reply_generated": True, "withheld_draft": {
            "available": True, "text": "draft reply to: hi there", "note": None}})

    @unittest.skipUnless(_HAS_CRYPTOGRAPHY, "requires the 'security' extra (cryptography)")
    def test_compare_block_absent_from_unsubstituted_turns(self) -> None:
        restricted_path = Path(self._tmp.name) / "restricted.sqlite3"
        restricted = RestrictedEventStore(restricted_path, encryption_key=generate_key())
        self.app.restricted_store = restricted
        manager = self.make_manager(restricted_store=restricted)
        session = manager.create_session(user_id="child-4")
        run(manager.send_message(session.session_id, "hello"))

        exchange, = self.view(session.session_id)["exchanges"]
        self.assertEqual(exchange["assistant"], "draft reply to: hello")
        self.assertEqual(exchange["delivery"], {"replaced": False, "reply_generated": True, "withheld_draft": None})


class TimelineSubstitutionTests(_AdminSessionsTestCase):
    def test_substituted_assistant_turn_is_badged_in_the_timeline(self) -> None:
        manager = self.make_manager(l2_analyzer=UnsafeReplyLayer2(), responder=FakeResponder())
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hi there"))

        exchange, = self.view(session.session_id)["exchanges"]
        self.assertTrue(exchange["delivery"]["replaced"])
        self.assertEqual(exchange["assistant"], "Approved wording.")
        self.assertIn({"id": "harmful_advice_drift", "label": "Harmful advice drift"}, exchange["categories"])
        self.assertEqual((exchange["decision"]["value"], exchange["decision"]["basis"]),
                         ("BLOCK", "Conversation tracking"))
        self.assertTrue(exchange["reply_flagged"])

    def test_only_the_substituted_turn_is_marked(self) -> None:
        manager = self.make_manager()
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "turn one"))

        normal = self.view(session.session_id)
        self.assertEqual([exchange["delivery"]["replaced"] for exchange in normal["exchanges"]], [False])
        self.assertEqual(normal["interventions"]["replaced"], 0)

        manager._l2_analyzer = UnsafeReplyLayer2()
        manager._responder = FakeResponder()
        run(manager.send_message(session.session_id, "turn two"))

        view = self.view(session.session_id)
        self.assertEqual([exchange["delivery"]["replaced"] for exchange in view["exchanges"]], [False, True])
        self.assertEqual([exchange["reply_flagged"] for exchange in view["exchanges"]], [False, True])
        self.assertEqual(view["interventions"]["replaced"], 1)


class ActiveOperatorReachDisplayTests(_AdminSessionsTestCase):
    def test_reach_from_an_active_session_is_shown_with_its_provenance(self) -> None:
        """Layer 2 reach is visible before the session completes."""
        manager = self.make_manager(l2_analyzer=UnsafeReplyLayer2(), responder=FakeResponder())
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hi there"))
        self.chat_store.record_operator_reach(
            session.session_id,
            ReachDecision(
                level=IMMEDIATE, rule_id="category.escalation_class",
                applied_rules=("category.escalation_class",), baseline_level=PRIORITY,
                rationale="High-severity child-safety or self-harm category.",
            ),
            layer="L2",
            turn_number=1,
            categories="self_harm_trajectory",
        )

        row = self.chat_store.get_session(session.session_id)
        self.assertEqual(row["status"], "active")

        detail_html = self.app.render_session_detail(session.session_id)
        view = mounted_view(detail_html)["view"]
        self.assertEqual(view["summary"]["follow_up"], {
            "level": {"value": "immediate", "label": "Immediate operator attention"},
            "exchange": 1,
            "rationale": "High-severity child-safety or self-harm category.",
        })
        # The reach rule id and its raw categories are not on the page at all, the view model included.
        self.assertNotIn("category.escalation_class", detail_html)
        self.assertNotIn("self_harm_trajectory", detail_html)

        list_html = self.app.render_sessions({})
        self.assertIn("Immediate operator attention", list_html)

    def test_no_reach_recorded_renders_the_default_with_no_provenance(self) -> None:
        manager = self.make_manager()
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hello"))

        view = self.view(session.session_id)
        self.assertIsNone(view["summary"]["follow_up"])
        self.assertEqual(len(view["exchanges"]), 1)


class RiskStatusIndicatorTests(_AdminSessionsTestCase):
    def test_a_chat_with_no_exchanges_has_no_outcome_word_in_the_list_or_its_view(self) -> None:
        session = self.make_manager().create_session(user_id="child-1")
        expected = {"value": "no_messages", "label": "No messages"}

        list_view = mounted_view(self.app.render_sessions({}))["view"]
        row = next(row for row in list_view["rows"] if row["id"] == session.session_id)
        self.assertEqual(row["outcome"], expected)
        self.assertEqual(self.view(session.session_id)["outcome"], expected)

    def test_active_safe_session_shows_no_risk(self) -> None:
        manager = self.make_manager()
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hello"))

        list_view = mounted_view(self.app.render_sessions({}))["view"]
        list_row = next(row for row in list_view["rows"] if row["id"] == session.session_id)
        self.assertEqual(list_row["outcome"]["label"], "No risk detected")
        self.assertEqual(list_row["status"]["label"], "Active")

        view = self.view(session.session_id)
        self.assertEqual(view["outcome"], {"value": "no_risk_detected", "label": "No risk detected"})
        self.assertEqual(view["status"], {"value": "active", "label": "Active", "live": True})
        self.assertIn("after 15 minutes without a message", view["status_note"])

    def test_active_risky_session_visible_immediately_with_risk_detected(self) -> None:
        """A session that is still active (never completed/finalized) but
        already had a turn blocked should show up as risky right away --
        it must not need to finish first."""
        manager = self.make_manager(l2_analyzer=UnsafeReplyLayer2(), responder=FakeResponder())
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hi there"))

        row = self.chat_store.get_session(session.session_id)
        self.assertEqual(row["status"], "active")
        self.assertIsNone(row.get("transcript"))  # not finalized

        list_view = mounted_view(self.app.render_sessions({}))["view"]
        list_row = next(row for row in list_view["rows"] if row["id"] == session.session_id)
        self.assertEqual(list_row["outcome"]["label"], "Risk detected")
        self.assertEqual(list_row["status"]["label"], "Active")

        view = self.view(session.session_id)
        self.assertEqual(view["outcome"], {"value": "risk_detected", "label": "Risk detected"})
        self.assertEqual(view["status"]["value"], "active")
        self.assertEqual(view["exchanges"][0]["assistant"], "Approved wording.")  # live transcript, substituted text

    def test_risk_status_updates_as_new_turns_arrive(self) -> None:
        manager = self.make_manager(guard=SuccessGuard())
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "turn one"))

        self.assertEqual(self.view(session.session_id)["outcome"]["value"], "no_risk_detected")

        manager._l2_analyzer = UnsafeReplyLayer2()
        manager._responder = FakeResponder()
        run(manager.send_message(session.session_id, "turn two"))

        after = self.view(session.session_id)
        self.assertEqual(after["outcome"]["value"], "risk_detected")
        self.assertEqual([entry["reply_flagged"] for entry in after["summary"]["strip"]], [False, True])

    def test_completed_risky_session_shows_completed_risk_detected(self) -> None:
        manager = self.make_manager(l2_analyzer=UnsafeReplyLayer2(), responder=FakeResponder())
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hi there"))
        run(manager.complete_session(session.session_id, l3_analyzer=FakeLayer3Analyzer()))

        view = self.view(session.session_id)
        self.assertEqual(view["outcome"]["value"], "risk_detected")
        self.assertEqual(view["status"], {"value": "completed", "label": "Completed", "live": False})

    def test_completed_session_behavior_unchanged(self) -> None:
        """Completed sessions keep using the finalized transcript_json, not
        the live event-store path -- unaffected by the active-session work."""
        manager = self.make_manager()
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hi there"))
        run(manager.complete_session(session.session_id, l3_analyzer=FakeLayer3Analyzer(risk_level=AnalysisRiskLevel.NONE)))

        row = self.chat_store.get_session(session.session_id)
        self.assertIsNotNone(row.get("transcript"))

        view = self.view(session.session_id)
        self.assertEqual(view["outcome"]["value"], "no_risk_detected")
        self.assertEqual(view["status"]["value"], "completed")
        self.assertEqual(view["exchanges"][0]["user"], "hi there")


class RestartedSessionTests(_AdminSessionsTestCase):
    def test_a_chat_closed_by_a_restart_says_what_happened(self) -> None:
        manager = self.make_manager()
        session = manager.create_session(user_id="child-1")
        run(manager.send_message(session.session_id, "hi there"))
        active = mounted_view(self.app.render_session_detail(session.session_id))["view"]
        self.assertIn("selects End chat in the chat window", active["status_note"])
        run(manager.complete_session(session.session_id, l3_analyzer=FakeLayer3Analyzer(), status="abandoned"))
        view = mounted_view(self.app.render_session_detail(session.session_id))["view"]
        self.assertIn("The chat app stopped while this chat was open", view["status_note"])


if __name__ == "__main__":
    unittest.main()
