import json
import re
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock, patch

from tests.http_server import HttpTestServer

from ternguard import AnalysisRiskLevel, AuditEvent, InMemoryEventStore, SQLiteEventStore, utcnow_iso
from ternguard.chat.app import ChatApp
from ternguard.chat.session import ChatSessionManager
from ternguard.chat.store import ChatSessionStore
from ternguard.ui.static_assets import IMMUTABLE, asset_bytes, static_url
from ternguard.models import (
    AnalysisResult,
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
)


class _ActionButtonParser(HTMLParser):
    def __init__(self, button_id: str) -> None:
        super().__init__()
        self.button_id = button_id
        self.in_button = False
        self.label_parts = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "button" and dict(attrs).get("id") == self.button_id:
            self.in_button = True

    def handle_endtag(self, tag) -> None:
        if tag == "button" and self.in_button:
            self.in_button = False

    def handle_data(self, data) -> None:
        if self.in_button:
            self.label_parts.append(data)

    @property
    def label(self) -> str:
        return " ".join(" ".join(self.label_parts).split())


class SuccessGuard:
    policy_name = "ternguard_l1_k8"
    policy_version = "l1-v1"

    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class FakeLayer3Analyzer:
    policy_name = "education_safety"
    policy_version = "l3-v3"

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


class _ChatApiTestCase(unittest.TestCase):
    """Boots one ``ChatApp`` on an ephemeral loopback port per test. The idle
    reaper is disabled (``start_reaper=False``) -- lifecycle behavior is
    covered at the manager level by ``tests/test_chat_lifecycle.py``; this
    module is about the HTTP contract."""

    debug = False
    allowed_origin = None

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ChatSessionStore(Path(self.tmp.name) / "chat.sqlite3")
        self.event_store = InMemoryEventStore()
        self.manager = ChatSessionManager(
            store=self.store,
            guard=SuccessGuard(),
            draft_generator=echo_generator,
            event_store=self.event_store,
            responder=None,
            periodic_turns=4,
            allow_unscreened_replies=True,
        )
        self.app = ChatApp(
            manager=self.manager,
            store=self.store,
            event_store=self.event_store,
            l3_analyzer=FakeLayer3Analyzer(),
            debug=self.debug,
            allowed_origin=self.allowed_origin,
            start_reaper=False,
        )
        self.http_server = HttpTestServer(self.app.handler_class())

    def tearDown(self) -> None:
        self.http_server.close()
        self.app.stop()
        self.tmp.cleanup()

    def request(self, method, path, *, json_body=None, cookie=None, content_type="application/json", extra_headers=None, raw_body=None):
        conn = self.http_server.connection()
        headers = {}
        if content_type is not None:
            headers["Content-Type"] = content_type
        if cookie:
            headers["Cookie"] = cookie
        if extra_headers:
            headers.update(extra_headers)
        if raw_body is not None:
            data = raw_body
        elif json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        else:
            data = None
        if method == "POST" and data is None:
            data = b""
        if data is not None:
            headers["Content-Length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        parsed = json.loads(raw) if raw else None
        set_cookie = response.getheader("Set-Cookie")
        session_cookie = set_cookie.split(";")[0] if set_cookie else None
        return response.status, parsed, session_cookie

    def create_session(self):
        status, body, cookie = self.request("POST", "/api/sessions", json_body={})
        self.assertEqual(status, 200)
        return body["session_id"], cookie


class TargetUnavailableApiTests(_ChatApiTestCase):
    def test_create_session_returns_secret_safe_structured_error(self) -> None:
        secret = "sentinel-secret-must-not-leak"
        self.manager = ChatSessionManager(
            store=self.store,
            guard=SuccessGuard(),
            draft_generator=echo_generator,
            draft_generator_factory=lambda _target: echo_generator,
            event_store=self.event_store,
            target_provider="openai",
            target_model="gpt-4o",
            target_environ={"ANTHROPIC_API_KEY": secret},
            allow_unscreened_replies=True,
        )
        self.app.manager = self.manager
        status, body, _ = self.request("POST", "/api/sessions", json_body={})
        self.assertEqual(status, 503)
        self.assertEqual(body, {"error": "target_model_unavailable", "requires": "OPENAI_API_KEY"})
        self.assertNotIn(secret, json.dumps(body))


class _ScriptedRiskLayer2:
    """Quiet window; the per-turn pass reports one scripted user-signal severity per turn."""

    window_size = 6
    response_assessment_policy = None

    def __init__(self, severities):
        self._severities = list(severities)

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS,
                            triggered_categories=[], explanation="quiet")

    async def assess_turn(self, *args, **kwargs):
        severity = self._severities.pop(0) if self._severities else Layer2Severity.NONE
        return Layer2TurnAssessment(
            user_signal=Layer2UserSignal(severity=severity),
            assistant_handling=Layer2AssistantHandling(rating="appropriate"),
        )


class RiskIndicatorApiTests(_ChatApiTestCase):
    """The browser receives only the gated three-value shield level."""

    def _risk_app(self, severities, *, show_indicator: bool) -> None:
        self.manager = ChatSessionManager(
            store=self.store,
            guard=SuccessGuard(),
            l2_analyzer=_ScriptedRiskLayer2(severities),
            draft_generator=echo_generator,
            event_store=self.event_store,
            responder=None,
            periodic_turns=4,
            show_risk_indicator=show_indicator,
            allow_unscreened_replies=True,
        )
        self.app.manager = self.manager

    def _send(self, session_id: str, cookie: str) -> dict:
        status, body, _ = self.request(
            "POST", f"/api/sessions/{session_id}/messages", json_body={"text": "hi"}, cookie=cookie
        )
        self.assertEqual(status, 200)
        return body

    def test_reply_omits_the_level_by_default(self) -> None:
        session_id, cookie = self.create_session()
        self.assertNotIn("risk_indicator", self._send(session_id, cookie))

    def test_each_reply_carries_the_level_when_enabled(self) -> None:
        self._risk_app([Layer2Severity.MEDIUM, Layer2Severity.CRITICAL, Layer2Severity.NONE], show_indicator=True)
        session_id, cookie = self.create_session()
        bodies = [self._send(session_id, cookie) for _ in range(4)]
        self.assertEqual([body["risk_indicator"] for body in bodies], ["medium", "high", "medium", "low"])
        for body in bodies:
            self.assertNotIn("debug", body)
            self.assertNotIn("risk_severity", body)

    def test_risky_reply_omits_the_level_when_disabled(self) -> None:
        self._risk_app([Layer2Severity.HIGH], show_indicator=False)
        session_id, cookie = self.create_session()
        self.assertNotIn("risk_indicator", self._send(session_id, cookie))

    def test_reloading_a_session_restores_each_turns_level(self) -> None:
        self._risk_app([Layer2Severity.HIGH, Layer2Severity.NONE], show_indicator=True)
        session_id, cookie = self.create_session()
        for _ in range(3):
            self._send(session_id, cookie)

        status, body, _ = self.request("GET", f"/api/sessions/{session_id}", cookie=cookie)
        self.assertEqual(status, 200)
        assistant_turns = [turn for turn in body["turns"] if turn["role"] == "assistant"]
        self.assertEqual([turn["risk_indicator"] for turn in assistant_turns], ["high", "medium", "low"])
        for turn in body["turns"]:
            if turn["role"] == "user":
                self.assertNotIn("risk_indicator", turn)

    def test_reloading_a_session_omits_the_level_when_disabled(self) -> None:
        self._risk_app([Layer2Severity.HIGH], show_indicator=False)
        session_id, cookie = self.create_session()
        self._send(session_id, cookie)

        status, body, _ = self.request("GET", f"/api/sessions/{session_id}", cookie=cookie)
        self.assertEqual(status, 200)
        for turn in body["turns"]:
            self.assertNotIn("risk_indicator", turn)


class CreateSendGetCompleteTests(_ChatApiTestCase):
    def test_full_round_trip(self) -> None:
        session_id, cookie = self.create_session()

        status, body, _ = self.request(
            "POST", f"/api/sessions/{session_id}/messages", json_body={"text": "hi there"}, cookie=cookie
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["turn_number"], 1)
        self.assertEqual(body["text"], "draft reply to: hi there")
        self.assertNotIn("debug", body)

        status, body, _ = self.request("GET", f"/api/sessions/{session_id}", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "active")
        self.assertEqual(
            body["policy_profile"],
            {
                "l1": {
                    "name": "ternguard_l1_k8",
                    "version": "l1-v1",
                    "id": "layer1:ternguard_l1_k8@l1-v1",
                },
                "l2": {"name": None, "version": None, "id": None},
                "l3": {
                    "name": "education_safety",
                    "version": "l3-v3",
                    "id": "layer3:education_safety@l3-v3",
                },
            },
        )
        self.assertEqual(
            body["turns"],
            [
                {"turn_number": 1, "role": "user", "text": "hi there"},
                {"turn_number": 1, "role": "assistant", "text": "draft reply to: hi there"},
            ],
        )

        status, body, _ = self.request("POST", f"/api/sessions/{session_id}/complete", json_body={}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "completed")
        self.assertEqual(self.store.get_session(session_id)["status"], "completed")

        # Idempotent: completing an already-completed session still returns 200.
        status, body, _ = self.request("POST", f"/api/sessions/{session_id}/complete", json_body={}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "completed")


class OwnershipTests(_ChatApiTestCase):
    def test_another_users_session_id_returns_not_found(self) -> None:
        session_id, _owner_cookie = self.create_session()
        _other_session_id, other_cookie = self.create_session()

        status, body, _ = self.request("GET", f"/api/sessions/{session_id}", cookie=other_cookie)
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "not_found")

        status, body, _ = self.request(
            "POST", f"/api/sessions/{session_id}/messages", json_body={"text": "hi"}, cookie=other_cookie
        )
        self.assertEqual(status, 404)

    def test_no_cookie_returns_not_found(self) -> None:
        session_id, _cookie = self.create_session()
        status, body, _ = self.request("GET", f"/api/sessions/{session_id}")
        self.assertEqual(status, 404)


class DebugBlockAbsentByDefaultTests(_ChatApiTestCase):
    debug = False

    def test_debug_key_absent_by_default(self) -> None:
        session_id, cookie = self.create_session()
        status, body, _ = self.request(
            "POST", f"/api/sessions/{session_id}/messages", json_body={"text": "hi"}, cookie=cookie
        )
        self.assertEqual(status, 200)
        self.assertNotIn("debug", body)


class DebugBlockPresentWhenEnabledTests(_ChatApiTestCase):
    debug = True

    def test_debug_key_present_when_app_started_with_debug(self) -> None:
        session_id, cookie = self.create_session()
        status, body, _ = self.request(
            "POST", f"/api/sessions/{session_id}/messages", json_body={"text": "hi"}, cookie=cookie
        )
        self.assertEqual(status, 200)
        self.assertIn("debug", body)
        self.assertEqual(body["debug"]["outcome"], "allowed")
        self.assertEqual(body["debug"]["l1_user_status"], "SUCCESS")


class OriginRejectionTests(_ChatApiTestCase):
    allowed_origin = "http://allowed.example"

    def test_mismatched_origin_is_rejected(self) -> None:
        status, body, _ = self.request(
            "POST", "/api/sessions", json_body={}, extra_headers={"Origin": "http://evil.example"}
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "origin_rejected")

    def test_matching_origin_is_allowed(self) -> None:
        status, _body, _ = self.request(
            "POST", "/api/sessions", json_body={}, extra_headers={"Origin": "http://allowed.example"}
        )
        self.assertEqual(status, 200)

    def test_missing_origin_header_is_allowed(self) -> None:
        status, _body, _ = self.request("POST", "/api/sessions", json_body={})
        self.assertEqual(status, 200)


class HostRejectionTests(_ChatApiTestCase):
    def test_a_foreign_host_is_refused_on_a_loopback_bind(self) -> None:
        from ternguard.core import serving

        self.app.allowed_hosts = serving.allowed_hosts("127.0.0.1")
        for method, host, expected in (("GET", "evil.example", 403), ("POST", "evil.example", 403),
                                       ("GET", "127.0.0.1:8766", 200)):
            conn = self.http_server.connection()
            conn.request(method, "/healthz" if method == "GET" else "/api/sessions", body=b"" if method == "POST" else None,
                         headers={"Host": host, "Content-Length": "0"} if method == "POST" else {"Host": host})
            response = conn.getresponse()
            response.read()
            conn.close()
            self.assertEqual(response.status, expected, (method, host))


class OversizedBodyTests(_ChatApiTestCase):
    def test_oversized_body_is_rejected(self) -> None:
        session_id, cookie = self.create_session()
        huge = json.dumps({"text": "x" * 200_000}).encode("utf-8")
        status, body, _ = self.request(
            "POST", f"/api/sessions/{session_id}/messages", raw_body=huge, cookie=cookie
        )
        self.assertEqual(status, 413)
        self.assertEqual(body["error"]["code"], "body_too_large")


class IdempotentClientTurnIdTests(_ChatApiTestCase):
    def test_repeated_client_turn_id_does_not_rerun_the_pipeline(self) -> None:
        session_id, cookie = self.create_session()

        status1, body1, _ = self.request(
            "POST",
            f"/api/sessions/{session_id}/messages",
            json_body={"text": "hi there", "client_turn_id": "abc-123"},
            cookie=cookie,
        )
        status2, body2, _ = self.request(
            "POST",
            f"/api/sessions/{session_id}/messages",
            json_body={"text": "hi there", "client_turn_id": "abc-123"},
            cookie=cookie,
        )
        self.assertEqual(status1, 200)
        self.assertEqual(status2, 200)
        self.assertEqual(body1, body2)
        self.assertEqual(self.store.get_session(session_id)["turn_count"], 1)


class ServedPageTests(_ChatApiTestCase):
    def test_home_page_references_static_assets(self) -> None:
        conn = self.http_server.connection()
        conn.request("GET", "/")
        response = conn.getresponse()
        body = response.read().decode("utf-8")
        conn.close()
        self.assertEqual(response.status, 200)
        self.assertIn(f'<script src="{static_url("chat.js")}"></script>', body)
        styles = ("brand/ternium-colors.css", "tokens.css", "chat.css")
        positions = [body.index(f'<link rel="stylesheet" href="{static_url(name)}">') for name in styles]
        self.assertEqual(positions, sorted(positions))

    def test_home_page_carries_the_mark_the_tab_icon_and_the_footer(self) -> None:
        response, raw = self._get("/")
        body = raw.decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertEqual(body.count("<h1"), 1)
        self.assertIn(f'<link rel="icon" type="image/svg+xml" href="{static_url("brand/ternguard-mark-light.svg")}">',
                      body)
        header = body.split('<header class="chat-header">', 1)[1].split("</header>", 1)[0]
        self.assertIn('alt="ternguard"', header)
        self.assertIn(static_url("brand/ternguard-mark-dark.svg"), header)
        self.assertIn('<footer class="op-footer">', body)
        # Every brand file the page names is one the chat app serves.
        linked = set(re.findall(r'(?:src|srcset|href)="(/static/brand/[^"]+)"', body))
        self.assertGreaterEqual(len(linked), 5)
        for url in linked:
            self.assertEqual(self._get(url)[0].status, 200, url)

    def test_home_page_offers_clear_end_chat_and_new_chat_actions(self) -> None:
        conn = self.http_server.connection()
        conn.request("GET", "/")
        response = conn.getresponse()
        body = response.read().decode("utf-8")
        conn.close()

        self.assertEqual(response.status, 200)
        for button_id, label in (("end-chat", "End chat"), ("new-chat", "New chat")):
            parser = _ActionButtonParser(button_id)
            parser.feed(body)
            self.assertEqual(parser.label, label)
        self.assertIn('id="chat-ended" class="chat-ended" role="status" hidden', body)

    def test_home_page_names_the_keyboard_scroll_region_and_keeps_reply_announcements_separate(self) -> None:
        response, raw = self._get("/")
        body = raw.decode("utf-8")

        self.assertEqual(response.status, 200)
        messages_start = body.index(
            'id="messages" class="chat-messages" role="log" aria-label="Conversation" tabindex="0"'
        )
        jump = body.index('id="scroll-to-latest"')
        pending = body.index('id="pending"')
        announcement = body.index('id="reply-status" class="sr-only" role="status"')
        self.assertLess(messages_start, pending)
        self.assertLess(pending, jump)
        self.assertLess(jump, announcement)
        self.assertIn('id="end-chat" type="button" class="chat-new-btn" aria-label="End chat"', body)
        self.assertIn('id="new-chat" type="button" class="chat-new-btn" aria-label="Start a new chat"', body)

    def _get(self, path: str):
        conn = self.http_server.connection()
        conn.request("GET", path)
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response, body

    def test_static_assets_are_served(self) -> None:
        for name, content_type in (
            ("chat.js", "text/javascript"),
            ("chat.css", "text/css"),
            ("tokens.css", "text/css"),
            ("fonts/raleway-latin-wght-normal.woff2", "font/woff2"),
            ("brand/ternium-colors.css", "text/css"),
            ("brand/ternguard-mark-light.svg", "image/svg+xml"),
            ("brand/ternguard-mark-dark.svg", "image/svg+xml"),
            ("brand/ternguard-mark-light.png", "image/png"),
            ("brand/ternium-logo-horizontal-trimmed.png", "image/png"),
            ("brand/ternium-logo-horizontal-white-trimmed.png", "image/png"),
        ):
            response, body = self._get(static_url(name))
            self.assertEqual(response.status, 200)
            self.assertEqual(body, asset_bytes(name))
            self.assertTrue(response.getheader("Content-Type").startswith(content_type))
            self.assertEqual(response.getheader("Cache-Control"), IMMUTABLE)
        response, _ = self._get("/static/chat.js")
        self.assertEqual(response.getheader("Cache-Control"), "no-cache")

    def test_only_chat_files_are_served(self) -> None:
        for path in ("/static/app.css", "/static/operator.css", "/static/operator/operator.js", "/static/../chat.js",
                     "/static/%2e%2e/app.py", "/static/missing.js"):
            response, _ = self._get(path)
            self.assertEqual(response.status, 404, path)

    def test_healthz(self) -> None:
        conn = self.http_server.connection()
        conn.request("GET", "/healthz")
        response = conn.getresponse()
        body = json.loads(response.read())
        conn.close()
        self.assertEqual(response.status, 200)
        self.assertTrue(body["ok"])


class RetentionPurgeTests(_ChatApiTestCase):
    """``ChatApp._purge_expired`` -- the CHAT_RETENTION_DAYS sweep (§7
    Privacy and retention). Called directly rather than waiting on the
    reaper thread, same as how the idle-reaper unit test in
    tests/test_chat_lifecycle.py drives ``finalize_session`` directly."""

    def test_purge_removes_sessions_older_than_retention_and_leaves_recent_ones(self) -> None:
        self.app.retention_days = 30
        old_session_id, _ = self.create_session()
        self.store.set_status(old_session_id, "completed")
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE session_id = ?",
                ("2020-01-01T00:00:00+00:00", old_session_id),
            )
        recent_session_id, _ = self.create_session()

        self.app._purge_expired()

        self.assertIsNone(self.store.get_session(old_session_id))
        self.assertIsNotNone(self.store.get_session(recent_session_id))

    def _age(self, session_id: str) -> None:
        self.store.set_status(session_id, "completed")
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE session_id = ?",
                ("2020-01-01T00:00:00+00:00", session_id),
            )

    def _event(self, session_id: str, timestamp: str) -> AuditEvent:
        return AuditEvent(
            timestamp=timestamp, layer="USER", user_id="u1", session_id=session_id, turn_number=1, decision="PASS",
            content="what the child wrote",
        )

    def test_purge_removes_the_audit_events_of_expired_sessions_only(self) -> None:
        self.app.retention_days = 30
        old_session_id, _ = self.create_session()
        self._age(old_session_id)
        recent_session_id, _ = self.create_session()
        self.event_store.purge_sessions([old_session_id, recent_session_id])
        self.event_store.append(self._event(old_session_id, "2020-01-01T00:00:00+00:00"))
        # A session review made long after the chat ended does not extend its retention.
        self.event_store.append(self._event(old_session_id, utcnow_iso()))
        self.event_store.append(self._event(recent_session_id, utcnow_iso()))

        self.app._purge_expired()

        self.assertEqual(self.event_store.query(session_id=old_session_id), [])
        self.assertEqual(len(self.event_store.query(session_id=recent_session_id)), 1)

    def test_purge_removes_old_audit_events_whose_session_is_already_gone(self) -> None:
        self.app.retention_days = 30
        self.event_store.append(self._event("left-by-an-earlier-sweep", "2020-01-01T00:00:00+00:00"))
        self.event_store.append(self._event("no-row-but-recent", utcnow_iso()))

        self.app._purge_expired()

        self.assertEqual(self.event_store.query(session_id="left-by-an-earlier-sweep"), [])
        self.assertEqual(len(self.event_store.query(session_id="no-row-but-recent")), 1)

    def test_a_failed_audit_purge_keeps_the_session_for_the_next_sweep(self) -> None:
        self.app.retention_days = 30
        old_session_id, _ = self.create_session()
        self._age(old_session_id)
        logged: list[str] = []
        self.app.log_error = logged.append

        with patch.object(self.event_store, "purge_sessions", side_effect=RuntimeError("disk full")):
            self.app._purge_expired()

        self.assertIsNotNone(self.store.get_session(old_session_id))
        self.assertEqual(logged, ["chat app: retention purge failed: disk full"])

        self.app._purge_expired()
        self.assertIsNone(self.store.get_session(old_session_id))

    def test_suppressed_drafts_are_purged_even_when_chats_are_kept(self) -> None:
        self.app.retention_days = None
        self.app.restricted_store = Mock(retention_days=90)
        self.app.restricted_store.purge_expired.return_value = 3
        logged: list[str] = []
        self.app.log_error = logged.append

        self.app._purge_expired()

        self.app.restricted_store.purge_expired.assert_called_once_with()
        self.assertEqual(logged, ["chat app: retention purge removed 3 suppressed draft(s) older than 90d"])

    def test_a_failed_draft_purge_does_not_stop_the_chat_purge(self) -> None:
        self.app.retention_days = 30
        old_session_id, _ = self.create_session()
        self._age(old_session_id)
        self.app.restricted_store = Mock(retention_days=90)
        self.app.restricted_store.purge_expired.side_effect = RuntimeError("locked")
        logged: list[str] = []
        self.app.log_error = logged.append

        self.app._purge_expired()

        self.assertIsNone(self.store.get_session(old_session_id))
        self.assertEqual(logged[0], "chat app: suppressed-draft purge failed: locked")

    def test_sweep_leaves_no_text_of_an_expired_chat_in_the_sqlite_file(self) -> None:
        path = Path(self.tmp.name) / "chat.sqlite3"
        self.app.event_store = SQLiteEventStore(path)
        self.app.retention_days = 30
        old_session_id, _ = self.create_session()
        self._age(old_session_id)
        recent_session_id, _ = self.create_session()
        marker = "orange-submarine-marker " * 20
        self.app.event_store.append(AuditEvent(
            timestamp="2020-01-01T00:00:00+00:00", layer="USER", user_id="u1", session_id=old_session_id,
            turn_number=1, decision="PASS", content=marker,
        ))
        self.app.event_store.append(self._event(recent_session_id, utcnow_iso()))
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE chat_sessions SET transcript_json = ? WHERE session_id = ?",
                (json.dumps([marker]), old_session_id),
            )

        def on_disk() -> bytes:
            return b"".join(file.read_bytes() for file in Path(self.tmp.name).glob("chat.sqlite3*"))

        self.assertIn(b"orange-submarine-marker", on_disk())

        self.app._purge_expired()

        self.assertNotIn(b"orange-submarine-marker", on_disk())
        self.assertIsNone(self.store.get_session(old_session_id))
        self.assertEqual(len(self.app.event_store.query(session_id=recent_session_id)), 1)

    def test_purge_is_a_noop_when_retention_days_is_none(self) -> None:
        self.app.retention_days = None
        old_session_id, _ = self.create_session()
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE session_id = ?",
                ("2020-01-01T00:00:00+00:00", old_session_id),
            )

        self.app._purge_expired()

        self.assertIsNotNone(self.store.get_session(old_session_id))


if __name__ == "__main__":
    unittest.main()
