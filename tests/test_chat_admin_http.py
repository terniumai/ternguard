"""HTTP-contract tests for the admin app's session evaluation and policy endpoints."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.http_server import HttpTestServer

from ternguard import AnalysisRiskLevel
from ternguard.app import SafetyApp
from ternguard.audit import SQLiteEventStore
from ternguard.chat.session import ChatSessionManager
from ternguard.chat.store import ChatSessionStore
from ternguard.models import AnalysisResult, GuardResult, GuardStatus
from ternguard.runtime_config import RuntimeConfig, save_runtime_config


class SuccessGuard:
    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)

    async def check_llm_output_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class FakeLayer3Analyzer:
    def __init__(self, risk_level=AnalysisRiskLevel.NONE):
        self.risk_level = risk_level

    async def analyze_session(self, user_id, session_id, turns):
        return AnalysisResult(
            user_id=user_id,
            session_id=session_id,
            risk_level=self.risk_level,
            triggered_categories=[],
            explanation="Fake L3 analysis.",
            recommended_action="No action required.",
            turns_analyzed=len(turns),
            alert_required=False,
            sessions_analyzed=1,
            metadata={},
        )


async def echo_generator(user_message, history, system_prompt_addendum=None):
    return f"draft reply to: {user_message}"


def run(coro):
    return asyncio.run(coro)


class _AdminHttpTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store_path = root / "eval.sqlite3"
        self.chat_store = ChatSessionStore(self.store_path)
        self.event_store = SQLiteEventStore(self.store_path)
        self.manager = ChatSessionManager(
            store=self.chat_store,
            guard=SuccessGuard(),
            draft_generator=echo_generator,
            event_store=self.event_store,
            responder=None,
            periodic_turns=4,
            allow_unscreened_replies=True,
        )
        self.app = SafetyApp(transcript_dir=root / "transcripts", store_path=self.store_path)
        self.http_server = HttpTestServer(self.app.handler_class())
        self.addCleanup(self._shutdown)

    def _shutdown(self) -> None:
        self.http_server.close()

    def request(self, method, path, *, body=None, headers=None):
        conn = self.http_server.connection()
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            raw = response.read()
            return response.status, response.headers, raw
        finally:
            conn.close()


class ReviewEndpointTests(_AdminHttpTestCase):
    def setUp(self) -> None:
        super().setUp()
        save_runtime_config(RuntimeConfig(layer3_enabled=True), self.app.settings_store)

    def review(self, session_id: str, *, csrf: bool = True, json_mode: bool = True):
        body = f"session_id={session_id}" + (f"&_csrf={self.app.csrf_token}" if csrf else "")
        headers = {"Content-Type": "application/x-www-form-urlencoded",
                   "Cookie": f"ternguard_csrf={self.app.csrf_token}"}
        if json_mode:
            headers["Accept"] = "application/json"
        return self.request("POST", "/sessions/review", body=body, headers=headers)

    def ended(self) -> str:
        session = self.manager.create_session(user_id="child-1")
        run(self.manager.send_message(session.session_id, "hi there"))
        run(self.manager.complete_session(session.session_id))
        return session.session_id

    def test_review_runs_once_on_an_ended_chat_and_answers_where_to_look(self) -> None:
        session_id = self.ended()
        with patch.object(self.app, "_session_review_analyzer", return_value=FakeLayer3Analyzer()):
            status, _headers, raw = self.review(session_id)
            again, _headers, refused = self.review(session_id)
        self.assertEqual((status, json.loads(raw)), (200, {"href": f"/sessions/{session_id}"}))
        self.assertEqual(again, 400)
        self.assertIn("already has a session review", json.loads(refused)["error"])
        self.assertEqual(len(self.app.event_store.query(session_id=session_id, layer="L3")), 1)
        self.assertIsNotNone(self.chat_store.get_session(session_id)["l3_risk_level"])

    def test_a_plain_form_post_returns_to_the_chat(self) -> None:
        session_id = self.ended()
        with patch.object(self.app, "_session_review_analyzer", return_value=FakeLayer3Analyzer()):
            status, headers, _raw = self.review(session_id, json_mode=False)
        self.assertEqual((status, headers["Location"]), (303, f"/sessions/{session_id}"))

    def test_review_refuses_an_open_chat_a_missing_one_a_missing_key_and_a_post_without_csrf(self) -> None:
        open_chat = self.manager.create_session(user_id="child-1").session_id
        with patch.object(self.app, "_session_review_analyzer",
                          side_effect=AssertionError("no analyzer for a refused review")):
            for session_id in (open_chat, "no-such-session"):
                status, _headers, raw = self.review(session_id)
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(raw))
            status, _headers, _raw = self.review(self.ended(), csrf=False)
            self.assertEqual(status, 403)
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": ""}):
            status, _headers, raw = self.review(self.ended())
        self.assertEqual(status, 400)
        self.assertIn("ANTHROPIC_API_KEY", json.loads(raw)["error"])

    def test_review_is_refused_while_layer3_is_turned_off(self) -> None:
        save_runtime_config(RuntimeConfig(layer3_enabled=False), self.app.settings_store)
        session_id = self.ended()
        with patch.object(self.app, "_session_review_analyzer", side_effect=AssertionError("no L3 call")):
            status, _headers, raw = self.review(session_id)
        self.assertEqual(status, 400)
        self.assertIn("Layer 3 is turned off", json.loads(raw)["error"])
        self.assertEqual(self.app.event_store.query(session_id=session_id, layer="L3"), [])


if __name__ == "__main__":
    unittest.main()
