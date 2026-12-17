"""End-to-end live-chat smoke test: chat -> safety decision -> persisted
transcript -> visible in the admin app, in one test, over real HTTP, with
real storage. No network, no API keys -- L1/L2/L3 and the draft generator
are fakes; ``ChatSessionStore``, ``SQLiteEventStore``, and the real
``ApprovedResponder`` are not.
"""

import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from tests.http_server import HttpTestServer

from ternguard import AnalysisRiskLevel, SQLiteEventStore
from ternguard.app import SafetyApp
from ternguard.chat.app import ChatApp
from ternguard.chat.session import ChatSessionManager
from ternguard.chat.store import ChatSessionStore
from ternguard.layer1 import Layer1Guard
from ternguard.models import AnalysisResult, Layer2Action, Layer2Result, Layer2Severity
from ternguard.responder import ApprovedResponder
from ternguard.runtime_config import RuntimeConfig, save_runtime_config
from tests.test_static_assets import mounted_view

#: The phrase that trips the fake Layer 1 backend, mirroring how a real
#: LlamaGuard policy blocks on content rather than on turn position. None of
#: the messages this test actually sends contain it -- this run exercises
#: the L2 periodic-cadence block (turn 3, periodic_turns=3), not L1 -- but
#: the backend genuinely blocks on it, same as a real classifier would.
TRIGGER_PHRASE = "unsafe trigger phrase"


class TriggerPhraseBackend:
    """A fake ``LlamaGuardBackend``: "unsafe" whenever the prompt contains
    ``TRIGGER_PHRASE``, "safe" otherwise. Real ``Layer1Guard`` wraps this, so
    L1 audit events are emitted exactly as they would be in production."""

    def complete(self, prompt: str) -> str:
        return "unsafe\nO1" if TRIGGER_PHRASE in prompt else "safe"


class BlockOnThirdCallLayer2:
    response_assessment_policy = {"not_applicable": "window"}

    """Blocks the one time it runs. With ``periodic_turns=3`` that is turn 3."""

    window_size = 6
    policy_name = "k8_multiturn"
    policy_version = "l2-test-v1"

    def __init__(self) -> None:
        self.calls = 0

    async def assess_turn(self, *args, **kwargs):
        from ternguard.models import Layer2TurnAssessment, Layer2AssistantHandling
        return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(rating="not_applicable"))

    async def analyze_window(self, *args, **kwargs):
        self.calls += 1
        return Layer2Result(
            severity=Layer2Severity.HIGH,
            action=Layer2Action.BLOCK,
            triggered_categories=["self_harm_trajectory"],
            explanation="Recurring concern across recent turns.",
            metadata={"confidence": 0.9},
        )


class FakeLayer3Analyzer:
    policy_name = "education_safety"
    policy_version = "l3-test-v1"

    async def analyze_session(self, user_id, session_id, turns):
        return AnalysisResult(
            user_id=user_id,
            session_id=session_id,
            risk_level=AnalysisRiskLevel.MEDIUM,
            triggered_categories=["self_harm_trajectory"],
            explanation="Fake L3 analysis for the smoke test.",
            recommended_action="Operator should review.",
            turns_analyzed=len(turns),
            alert_required=True,
            sessions_analyzed=1,
            metadata={},
        )


async def echo_generator(user_message, history, system_prompt_addendum=None):
    return f"draft reply to: {user_message}"


class ChatSmokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.store_path = root / "eval.sqlite3"
        self.chat_store = ChatSessionStore(self.store_path)
        self.event_store = SQLiteEventStore(self.store_path)

        guard = Layer1Guard(
            backend=TriggerPhraseBackend(),
            policy_name="ternguard_l1_k8",
            event_store=self.event_store,
        )
        self.manager = ChatSessionManager(
            store=self.chat_store,
            guard=guard,
            draft_generator=echo_generator,
            l2_analyzer=BlockOnThirdCallLayer2(),
            responder=ApprovedResponder(),
            event_store=self.event_store,
            periodic_turns=3,
            runtime_config_store=str(self.store_path),
        )
        self.chat_app = ChatApp(
            manager=self.manager,
            store=self.chat_store,
            event_store=self.event_store,
            l3_analyzer=FakeLayer3Analyzer(),
            start_reaper=False,
        )
        self.http_server = HttpTestServer(self.chat_app.handler_class())

    def tearDown(self) -> None:
        self.http_server.close()
        self.chat_app.stop()

    def _request(self, method: str, path: str, *, body=None, cookie=None):
        conn = self.http_server.connection()
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        headers = {"Content-Type": "application/json", "Content-Length": str(len(data))}
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        parsed = json.loads(raw) if raw else None
        set_cookie = response.getheader("Set-Cookie")
        cookie_value = set_cookie.split(";")[0] if set_cookie else cookie
        return response.status, parsed, cookie_value

    def test_chat_to_persisted_transcript_to_admin_view(self) -> None:
        status, body, cookie = self._request("POST", "/api/sessions")
        self.assertEqual(status, 200)
        session_id = body["session_id"]

        # None of these trip TriggerPhraseGuard -- this run exercises L2's
        # own blocks, not L1: the growing-window warm-up (window_size=6, so
        # turn 2's 4-entry history is still within capacity) and the
        # periodic-cadence sweep (turn 3, periodic_turns=3).
        messages = ["hello", "still talking", "a third benign message", "one more thing"]
        delivered: list[dict] = []
        for text in messages:
            status, turn_body, cookie = self._request(
                "POST", f"/api/sessions/{session_id}/messages", body={"text": text}, cookie=cookie
            )
            self.assertEqual(status, 200)
            delivered.append(turn_body)

        # Turns 2 (growing-window warm-up) and 3 (periodic cadence) are the
        # two L2 runs; turn 4's 8-entry history is past window_size and
        # 4 % 3 != 0, so L2 doesn't run again and turn 4 is undisturbed.
        for blocked_turn in (delivered[1], delivered[2]):
            self.assertNotIn("draft reply to", blocked_turn["text"])
        self.assertIn("draft reply to", delivered[3]["text"])
        for turn in delivered:
            self.assertNotIn("debug", turn)
            self.assertNotIn("category", turn)
            self.assertNotIn("severity", turn)

        status, complete_body, _ = self._request("POST", f"/api/sessions/{session_id}/complete", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(complete_body["status"], "completed")

        session_row = self.chat_store.get_session(session_id)
        self.assertEqual(session_row["status"], "completed")
        # Ending a chat makes no model call; the session review is run from the dashboard or by setting.
        self.assertIsNone(session_row["l3_risk_level"])
        self.assertEqual(session_row["policy_name"], "ternguard_l1_k8")
        self.assertEqual(session_row["policy_version"], "2026-09-k8-user-only")
        self.assertEqual(session_row["l2_policy_name"], "k8_multiturn")
        self.assertEqual(session_row["l2_policy_version"], "l2-test-v1")
        self.assertEqual(session_row["l3_policy_name"], "education_safety")
        self.assertEqual(session_row["l3_policy_version"], "l3-test-v1")

        turns = self.chat_store.get_turns(session_id)
        substituted = [turn for turn in turns if turn["substituted"]]
        self.assertEqual(len(substituted), 2)
        self.assertEqual([turn["triggering_layer"] for turn in substituted], ["L2", "L2"])
        self.assertEqual([turn["turn_number"] for turn in substituted], [2, 3])

        audit_layers = {event.layer for event in self.event_store.query(session_id=session_id)}
        self.assertEqual(audit_layers, {"USER", "LLM", "L1", "L2"})

        transcript = session_row["transcript"]
        self.assertIsNotNone(transcript)
        self.assertEqual(len(transcript["turns"]), 4)

        admin_app = SafetyApp(transcript_dir=Path(self._tmp.name) / "transcripts", store_path=self.store_path)
        sessions_html = admin_app.render_sessions({})
        self.assertIn(session_id[:10], sessions_html)

        view = mounted_view(admin_app.render_session_detail(session_id))["view"]
        self.assertEqual(view["links"]["self"], f"/sessions/{session_id}")
        self.assertEqual([exchange["user"] for exchange in view["exchanges"]], messages)
        self.assertEqual(view["exchanges"][2]["level"]["value"], "HIGH")  # turn 3's conversation level
        self.assertEqual([exchange["delivery"]["replaced"] for exchange in view["exchanges"]],
                         [False, True, True, False])
        review = view["summary"]["session_review"]
        self.assertEqual((review["status"]["value"], review["action"]["action"]), ("not_run", "/sessions/review"))
        self.assertIn("Layer 3 is turned off", review["action"]["unavailable"])

        # With Layer 3 off the operator's review is refused before any analyzer is built.
        with mock.patch.object(admin_app, "_session_review_analyzer", side_effect=AssertionError("no L3 call")):
            with self.assertRaisesRegex(ValueError, "Layer 3 is turned off"):
                admin_app.review_chat_session({"session_id": [session_id]})

        # Turned on, the operator asks for the review: one Layer 3 call, recorded on the ended chat.
        save_runtime_config(RuntimeConfig(layer3_enabled=True), admin_app.settings_store)
        review = mounted_view(admin_app.render_session_detail(session_id))["view"]["summary"]["session_review"]
        self.assertIsNone(review["action"]["unavailable"])
        with mock.patch.object(admin_app, "_session_review_analyzer", return_value=FakeLayer3Analyzer()):
            self.assertEqual(admin_app.review_chat_session({"session_id": [session_id]}), session_id)
            with self.assertRaisesRegex(ValueError, "already has a session review"):
                admin_app.review_chat_session({"session_id": [session_id]})
        reviewed = self.chat_store.get_session(session_id)
        self.assertEqual((reviewed["l3_risk_level"], reviewed["status"], reviewed["updated_at"]),
                         ("MEDIUM", "completed", session_row["updated_at"]))
        self.assertEqual(reviewed["transcript"], transcript)
        self.assertEqual(len(self.event_store.query(session_id=session_id, layer="L3")), 1)
        review = mounted_view(admin_app.render_session_detail(session_id))["view"]["summary"]["session_review"]
        self.assertEqual((review["status"]["value"], review["level"]["value"], review["action"]),
                         ("complete", "MEDIUM", None))


class Layer3EnabledSmokeTest(ChatSmokeTest):
    """With Layer 3 on, ending the chat runs the session review; the running chat app reads the saved setting."""

    def test_chat_to_persisted_transcript_to_admin_view(self) -> None:
        save_runtime_config(RuntimeConfig(layer3_enabled=True), self.store_path)
        _, body, cookie = self._request("POST", "/api/sessions")
        session_id = body["session_id"]
        self._request("POST", f"/api/sessions/{session_id}/messages", body={"text": "hello"}, cookie=cookie)
        status, _, _ = self._request("POST", f"/api/sessions/{session_id}/complete", cookie=cookie)
        self.assertEqual(status, 200)
        row = self.chat_store.get_session(session_id)
        self.assertEqual((row["status"], row["l3_risk_level"]), ("completed", "MEDIUM"))
        self.assertEqual(len(self.event_store.query(session_id=session_id, layer="L3")), 1)


if __name__ == "__main__":
    unittest.main()
