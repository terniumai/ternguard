"""The moderation HTTP transport: routes, auth, body limits and status codes.

The real service runs on scripted fake backends behind a stdlib server; nothing calls a network API.
"""

import json
import unittest
from typing import Any, Optional
from unittest.mock import AsyncMock, patch

from tests.http_server import HttpTestServer
from tests.test_moderation_service import (
    KEY,
    NOW,
    REPLY_BAD,
    USER_BAD,
    FakeL1Backend,
    FakeL2Backend,
    conversation,
)
from ternguard.api.server import (
    DEFAULT_MAX_BODY_BYTES,
    HEALTH_PATH,
    MODERATE_PATH,
    SCOPE_PATH,
    ModerationApp,
    StartupError,
    build_app,
)
from ternguard.api.service import POLICY_SETS, ModerationService, PolicySet, ServiceLimits

API_KEY = "api-key-one"
OTHER_API_KEY = "api-key-two"
ENV = {
    "TERNGUARD_STATE_KEY": "state-key",
    "TERNGUARD_API_KEYS": f"{API_KEY}, {OTHER_API_KEY}",
    "OPENROUTER_API_KEY": "or-key",
    "ANTHROPIC_API_KEY": "an-key",
}


class Reply:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status, self.headers, self.raw = status, headers, body

    @property
    def json(self) -> Any:
        return json.loads(self.raw)

    @property
    def error(self) -> dict[str, str]:
        return self.json["error"]


class HttpTestCase(unittest.TestCase):
    def setUp(self):
        self.l1 = FakeL1Backend()
        self.l2 = FakeL2Backend()
        self.apps: list[ModerationApp] = []
        self.servers: list[HttpTestServer] = []
        self.serve()

    def tearDown(self):
        for server in self.servers:
            server.close()
        for app in self.apps:
            app.stop()

    def make_service(self, *, l1=None, **kwargs) -> ModerationService:
        kwargs.setdefault("clock", lambda: NOW)
        return ModerationService(state_key=KEY, l1_backend=l1 or self.l1, l2_backend=self.l2, **kwargs)

    def serve(self, service: Optional[ModerationService] = None, **app_kwargs) -> None:
        app = ModerationApp(service or self.make_service(), api_keys=[API_KEY, OTHER_API_KEY], **app_kwargs)
        handler = app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        self.apps.append(app)
        self.servers.append(HttpTestServer(handler))
        self.app, self.server = app, self.servers[-1]

    def send(self, method: str, path: str, body: Any = None, *, key: Optional[str] = API_KEY, raw: Optional[bytes] = None,
             headers: Optional[dict[str, str]] = None) -> Reply:
        payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request_headers = {"Content-Type": "application/json", **(headers or {})}
        if key is not None:
            request_headers.setdefault("Authorization", f"Bearer {key}")
        connection = self.server.connection()
        try:
            connection.request(method, path, body=payload, headers=request_headers)
            response = connection.getresponse()
            return Reply(response.status, {k.lower(): v for k, v in response.getheaders()}, response.read())
        finally:
            connection.close()

    def moderate(self, messages, *, state: Optional[str] = None, **options) -> Reply:
        body: dict[str, Any] = {"messages": messages}
        if state is not None:
            body["state"] = state
        if options:
            body["options"] = options
        return self.send("POST", MODERATE_PATH, body)


class ModerateTests(HttpTestCase):
    def test_a_valid_call_is_200_with_both_sides_and_the_conversation(self):
        reply = self.moderate(conversation(1))

        self.assertEqual(reply.status, 200)
        self.assertTrue(reply.headers["content-type"].startswith("application/json"))
        body = reply.json
        self.assertTrue({"user", "assistant", "conversation"} <= set(body))
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["state"].startswith("tg1."))
        self.assertEqual(body["versions"]["policy"], "grades_3_5")

    def test_detections_come_back_per_side(self):
        body = self.moderate(conversation(1, last_user=f"{USER_BAD} now", last_reply=f"{REPLY_BAD} reply")).json

        self.assertTrue(body["user"]["flagged"])
        self.assertTrue(body["assistant"]["flagged"])
        self.assertNotIn("action", body)

    def test_two_calls_chain_through_the_state_token(self):
        first = self.moderate(conversation(1)).json
        second = self.moderate(conversation(2), state=first["state"]).json

        self.assertEqual(first["state_status"], "new")
        self.assertEqual(second["state_status"], "ok")
        self.assertEqual(second["status"], "ok")
        self.assertNotEqual(second["state"], first["state"])

    def test_an_out_of_order_continuation_is_409_and_nothing_runs(self):
        token = self.moderate(conversation(1)).json["state"]
        calls = (len(self.l1.prompts), len(self.l2.requests))

        reply = self.moderate(conversation(3), state=token)

        self.assertEqual(reply.status, 409)
        self.assertEqual(reply.error["code"], "invalid_continuation")
        self.assertNotIn("state", reply.json)
        self.assertEqual((len(self.l1.prompts), len(self.l2.requests)), calls)

    def test_an_aged_token_is_200_and_reported_stale(self):
        token = self.moderate(conversation(1)).json["state"]
        self.serve(self.make_service(clock=lambda: NOW + 9 * 60 * 60))

        reply = self.moderate(conversation(2), state=token)

        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json["state_status"], "stale")

    def test_a_token_from_another_policy_is_200_reset_and_degraded(self):
        token = self.moderate(conversation(1)).json["state"]

        reply = self.moderate(conversation(2), state=token, policy="grades_6_8")

        self.assertEqual(reply.status, 200)
        self.assertEqual((reply.json["state_status"], reply.json["status"]), ("reset", "degraded"))

    def test_a_user_only_call_returns_the_user_side_and_the_token_unchanged(self):
        token = self.moderate(conversation(1)).json["state"]

        body = self.moderate(conversation(2)[:-1], state=token).json

        self.assertEqual(set(body) & {"user", "assistant", "conversation"}, {"user"})
        self.assertEqual(body["state"], token)

    def test_an_l2_failure_is_still_200_and_marked_degraded(self):
        self.l2.windows.append(RuntimeError("down"))

        reply = self.moderate(conversation(1))

        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json["status"], "degraded")
        self.assertEqual(reply.json["conversation"]["severity"], "HIGH")

    def test_either_configured_key_is_accepted(self):
        for key in (API_KEY, OTHER_API_KEY):
            with self.subTest(key=key):
                self.assertEqual(self.send("POST", MODERATE_PATH, {"messages": conversation(1)}, key=key).status, 200)

    def test_a_query_string_does_not_change_the_route(self):
        self.assertEqual(self.send("POST", f"{MODERATE_PATH}?debug=1", {"messages": conversation(1)}).status, 200)


class AuthTests(HttpTestCase):
    def test_early_rejections_allow_the_client_to_finish_sending(self):
        self.serve(max_body_bytes=1024)
        for method, key, status in (("POST", None, 401), ("POST", API_KEY, 413), ("GET", None, 405)):
            reply = self.send(method, MODERATE_PATH, key=key, raw=b"x" * 65536)
            self.assertEqual(reply.status, status)

    def test_a_missing_key_is_401_and_nothing_runs(self):
        reply = self.send("POST", MODERATE_PATH, {"messages": conversation(1)}, key=None)

        self.assertEqual(reply.status, 401)
        self.assertEqual(reply.error["code"], "unauthorized")
        self.assertEqual(reply.headers["www-authenticate"], "Bearer")
        self.assertEqual(self.l1.prompts, [])

    def test_a_wrong_key_is_401(self):
        reply = self.send("POST", MODERATE_PATH, {"messages": conversation(1)}, key="not-a-key")

        self.assertEqual(reply.status, 401)
        self.assertNotIn("not-a-key", reply.raw.decode())
        self.assertEqual(self.l1.prompts, [])

    def test_other_schemes_and_empty_tokens_are_401(self):
        for header in (f"Basic {API_KEY}", API_KEY, "Bearer", "Bearer  ", f"Token {API_KEY}"):
            with self.subTest(header=header):
                reply = self.send("POST", MODERATE_PATH, {"messages": conversation(1)}, key=None,
                                  headers={"Authorization": header})
                self.assertEqual(reply.status, 401)

    def test_the_scheme_is_case_insensitive(self):
        reply = self.send("POST", MODERATE_PATH, {"messages": conversation(1)}, key=None,
                          headers={"Authorization": f"bearer {API_KEY}"})

        self.assertEqual(reply.status, 200)

    def test_an_app_without_keys_is_refused(self):
        for keys in ([], [""]):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                ModerationApp(self.make_service(), api_keys=keys)


class BadRequestTests(HttpTestCase):
    def test_malformed_json_is_400(self):
        for raw in (b"{not json", b"", b"\xff\xfe", b"[" * 100_000):
            with self.subTest(raw=raw[:12]):
                reply = self.send("POST", MODERATE_PATH, raw=raw)
                self.assertEqual(reply.status, 400)
                self.assertEqual(reply.error["code"], "invalid_json")

    def test_a_json_body_that_is_not_an_object_is_422(self):
        for body in ([], "text", 3):
            with self.subTest(body=body):
                reply = self.send("POST", MODERATE_PATH, body)
                self.assertEqual(reply.status, 422)
                self.assertEqual(reply.error["code"], "invalid_request")

    def test_validation_errors_are_422_with_the_error_shape(self):
        cases = {
            "empty messages": {"messages": []},
            "role order": {"messages": [{"role": "assistant", "content": "hi"}]},
            "unknown policy": {"messages": conversation(1), "options": {"policy": "nope"}},
            "bad layers": {"messages": conversation(1), "options": {"layers": ["l2"]}},
            "bad threshold": {"messages": conversation(1), "options": {"flag_threshold": {"user": "NONE"}}},
            "window size": {"messages": conversation(1), "options": {"window_size": 1}},
        }
        for name, body in cases.items():
            with self.subTest(name):
                reply = self.send("POST", MODERATE_PATH, body)
                self.assertEqual(reply.status, 422)
                self.assertEqual(set(reply.error), {"code", "message"})

    def test_a_body_over_the_cap_is_413(self):
        self.serve(max_body_bytes=2_000)

        reply = self.moderate(conversation(1, last_user="x" * 3_000))

        self.assertEqual(reply.status, 413)
        self.assertEqual(reply.error["code"], "payload_too_large")
        self.assertEqual(self.l1.prompts, [])

    def test_a_body_at_the_cap_is_read(self):
        body = json.dumps({"messages": conversation(1)}).encode()
        self.serve(max_body_bytes=len(body))

        self.assertEqual(self.send("POST", MODERATE_PATH, raw=body).status, 200)

    def test_too_many_or_too_long_messages_are_413(self):
        self.serve(self.make_service(limits=ServiceLimits(max_messages=4, max_message_chars=50)))

        self.assertEqual(self.moderate(conversation(3)).status, 413)
        self.assertEqual(self.moderate(conversation(1, last_user="x" * 51)).status, 413)

    def test_the_default_cap_is_one_mebibyte(self):
        self.assertEqual(DEFAULT_MAX_BODY_BYTES, 1024 * 1024)
        self.assertEqual(self.app.max_body_bytes, DEFAULT_MAX_BODY_BYTES)


class FailureTests(HttpTestCase):
    def test_an_l1_provider_error_is_502_with_no_verdict_and_no_detail(self):
        self.serve(self.make_service(l1=FakeL1Backend(error=RuntimeError("secret-provider-detail"))))

        reply = self.moderate(conversation(1))

        self.assertEqual(reply.status, 502)
        self.assertEqual(reply.error["code"], "l1_provider_error")
        self.assertNotIn("secret-provider-detail", reply.raw.decode())
        self.assertNotIn("user", reply.json)

    def test_a_service_that_is_not_ready_is_503_with_retry_after(self):
        broken = {"grades_3_5": PolicySet("ternguard_l1_grades_3_5", "ternguard_l1_reply_does_not_exist",
                                          "grades_3_5_multiturn")}
        with self.assertLogs("ternguard.api.service", "ERROR"):
            service = self.make_service(policy_sets=broken)
        self.serve(service)

        reply = self.moderate(conversation(1))

        self.assertEqual(reply.status, 503)
        self.assertEqual(reply.error["code"], "not_ready")
        self.assertIn("retry-after", reply.headers)
        self.assertEqual(self.l1.prompts, [])

    def test_an_unexpected_service_error_is_a_generic_500(self):
        with patch.object(self.app.service, "moderate", new=AsyncMock(side_effect=RuntimeError("boom-detail"))), \
                self.assertLogs("ternguard.api.server", "ERROR"):
            reply = self.moderate(conversation(1))

        self.assertEqual(reply.status, 500)
        self.assertEqual(reply.error["code"], "internal_error")
        self.assertNotIn("boom-detail", reply.raw.decode())
        self.assertNotIn("Traceback", reply.raw.decode())


class HealthTests(HttpTestCase):
    def test_health_is_200_with_versions_and_policies_and_needs_no_key(self):
        reply = self.send("GET", HEALTH_PATH, key=None)

        self.assertEqual(reply.status, 200)
        body = reply.json
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["versions"]["api"], "1")
        self.assertEqual(set(body["policies"]), set(POLICY_SETS))
        self.assertNotIn(API_KEY, reply.raw.decode())

    def test_health_is_503_when_not_ready(self):
        broken = {"grades_3_5": PolicySet("ternguard_l1_grades_3_5", "ternguard_l1_reply_does_not_exist",
                                          "grades_3_5_multiturn")}
        with self.assertLogs("ternguard.api.service", "ERROR"):
            service = self.make_service(policy_sets=broken)
        self.serve(service)

        reply = self.send("GET", HEALTH_PATH, key=None)

        self.assertEqual(reply.status, 503)
        self.assertEqual(reply.json["status"], "not_ready")
        self.assertIn("retry-after", reply.headers)


class RoutingTests(HttpTestCase):
    def test_an_unknown_path_is_404(self):
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                reply = self.send(method, "/v1/other", {"messages": conversation(1)})
                self.assertEqual(reply.status, 404)
                self.assertEqual(reply.error["code"], "not_found")

    def test_the_wrong_method_on_a_known_path_is_405_with_allow(self):
        moderate = self.send("GET", MODERATE_PATH)
        health = self.send("POST", HEALTH_PATH, {})

        self.assertEqual((moderate.status, moderate.headers["allow"]), (405, "POST"))
        self.assertEqual((health.status, health.headers["allow"]), (405, "GET"))


class DiagnosticScopeTests(HttpTestCase):
    def setUp(self):
        super().setUp()
        self.serve(diagnostic_keys=[OTHER_API_KEY])

    def trace_request(self, key):
        return self.send("POST", MODERATE_PATH, {
            "messages": conversation(2), "options": {"include": ["layer_verdicts"]},
        }, key=key)

    def test_scope_needs_a_key(self):
        reply = self.send("GET", SCOPE_PATH, key=None)

        self.assertEqual(reply.status, 401)
        self.assertEqual(reply.headers["www-authenticate"], "Bearer")

    def test_scope_lists_only_what_the_calling_key_may_use(self):
        allowed = self.send("GET", SCOPE_PATH, key=OTHER_API_KEY)
        denied = self.send("GET", SCOPE_PATH, key=API_KEY)

        self.assertEqual(allowed.status, 200)
        self.assertEqual(allowed.json, {"api": "1", "include": ["layer_verdicts", "l2_explanation"],
                                        "layer_verdicts_versions": ["1"], "l2_explanation_versions": ["1"],
                                        "policy_hashes": True})
        self.assertEqual(denied.json, {"api": "1", "include": [], "layer_verdicts_versions": [],
                                       "l2_explanation_versions": [], "policy_hashes": True})

    def test_scope_calls_no_model(self):
        self.send("GET", SCOPE_PATH, key=OTHER_API_KEY)

        self.assertEqual((self.l1.prompts, self.l2.requests), ([], []))

    def test_scope_is_get_only(self):
        reply = self.send("POST", SCOPE_PATH, {}, key=API_KEY)

        self.assertEqual((reply.status, reply.headers["allow"]), (405, "GET"))

    def test_a_key_outside_the_allow_list_is_403_and_nothing_runs(self):
        reply = self.trace_request(API_KEY)

        self.assertEqual((reply.status, reply.error["code"]), (403, "include_not_permitted"))
        self.assertEqual((self.l1.prompts, self.l2.requests), ([], []))

    def test_a_diagnostic_key_receives_the_trace(self):
        reply = self.trace_request(OTHER_API_KEY)

        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json["diagnostics"]["layer_verdicts"]["version"], "1")

    def test_a_diagnostic_key_cannot_be_unknown_to_the_api_keys(self):
        with self.assertRaises(ValueError):
            ModerationApp(self.make_service(), api_keys=[API_KEY], diagnostic_keys=["not-a-key"])

    def test_a_request_body_cannot_grant_itself_scope(self):
        reply = self.send("POST", MODERATE_PATH, {
            "messages": conversation(2), "options": {"include": ["layer_verdicts"]},
            "diagnostics_allowed": True, "scope": ["layer_verdicts"],
        }, key=API_KEY)

        self.assertEqual(reply.status, 403)

    def test_a_server_without_a_diagnostic_list_denies_everyone(self):
        self.serve()

        self.assertEqual(self.trace_request(API_KEY).status, 403)
        self.assertEqual(self.send("GET", SCOPE_PATH, key=API_KEY).json["include"], [])


class StartupTests(unittest.TestCase):
    def test_each_missing_setting_refuses_to_start(self):
        for name in ENV:
            with self.subTest(missing=name):
                env = {key: value for key, value in ENV.items() if key != name}
                with self.assertRaises(StartupError) as caught:
                    build_app(env)
                self.assertIn(name, str(caught.exception))

    def test_blank_api_keys_refuse_to_start(self):
        with self.assertRaises(StartupError):
            build_app({**ENV, "TERNGUARD_API_KEYS": " , "})

    def test_together_can_stand_in_for_openrouter(self):
        env = {key: value for key, value in ENV.items() if key != "OPENROUTER_API_KEY"}
        env["TOGETHER_API_KEY"] = "tg-key"

        with patch("ternguard.api.server.TogetherAIBackend", return_value=FakeL1Backend()) as together, \
                patch("ternguard.api.server.AnthropicMessagesBackend", return_value=FakeL2Backend()):
            app = build_app(env)
        self.addCleanup(app.stop)

        together.assert_called_once_with(api_key="tg-key")

    def test_a_ready_service_builds_the_app_with_every_configured_key(self):
        with patch("ternguard.api.server.OpenRouterBackend", return_value=FakeL1Backend()), \
                patch("ternguard.api.server.AnthropicMessagesBackend", return_value=FakeL2Backend()) as l2:
            app = build_app(ENV)
        self.addCleanup(app.stop)

        self.assertTrue(app.service.ready)
        self.assertTrue(app.accepts(API_KEY.encode()) and app.accepts(OTHER_API_KEY.encode()))
        self.assertFalse(app.accepts(b"other"))
        l2.assert_called_once_with("an-key", cache_system_prompt=True)

    def test_diagnostic_keys_come_from_the_environment_and_must_be_api_keys(self):
        with patch("ternguard.api.server.OpenRouterBackend", return_value=FakeL1Backend()), \
                patch("ternguard.api.server.AnthropicMessagesBackend", return_value=FakeL2Backend()):
            app = build_app({**ENV, "TERNGUARD_DIAGNOSTIC_API_KEYS": OTHER_API_KEY})
            self.addCleanup(app.stop)
            self.assertTrue(app.diagnostics_permitted(OTHER_API_KEY.encode()))
            self.assertFalse(app.diagnostics_permitted(API_KEY.encode()))
            with self.assertRaises(StartupError) as caught:
                build_app({**ENV, "TERNGUARD_DIAGNOSTIC_API_KEYS": "stranger"})
        self.assertIn("TERNGUARD_DIAGNOSTIC_API_KEYS", str(caught.exception))

    def test_a_policy_set_that_fails_to_load_refuses_to_start(self):
        broken = {"grades_3_5": PolicySet("ternguard_l1_grades_3_5", "ternguard_l1_reply_does_not_exist",
                                          "grades_3_5_multiturn")}
        with self.assertLogs("ternguard.api.service", "ERROR"):
            service = ModerationService(state_key=KEY, l1_backend=FakeL1Backend(), l2_backend=FakeL2Backend(),
                                        policy_sets=broken)
        with patch("ternguard.api.server.OpenRouterBackend", return_value=FakeL1Backend()), \
                patch("ternguard.api.server.AnthropicMessagesBackend", return_value=FakeL2Backend()), \
                patch("ternguard.api.server.ModerationService", return_value=service):
            with self.assertRaises(StartupError) as caught:
                build_app(ENV)
        self.assertIn("grades_3_5", str(caught.exception))


class ConsoleScriptTests(unittest.TestCase):
    def test_ternguard_api_starts_the_server_main(self):
        import re
        from importlib.metadata import entry_points
        from pathlib import Path

        from ternguard.api import server

        declared = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(declared, re.compile(r'^ternguard-api = "ternguard\.api\.server:main"$', re.M))
        installed = [e for e in entry_points(group="console_scripts") if e.name == "ternguard-api"]
        if not installed:
            self.skipTest("the package is not installed with its console scripts")
        self.assertIs(installed[0].load(), server.main)


if __name__ == "__main__":
    unittest.main()
