"""Integrate: the view model, the connection check against real loopback servers, and the route.

The moderation API runs in process on the scripted fake backends; nothing calls a provider or leaves loopback.
"""

import json
import re
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from ternguard.api.server import ModerationApp
from ternguard.api.service import ModerationService
from ternguard.app import SafetyApp
from ternguard.ui import integrate_page, start_page
from ternguard.ui.page_mount import MOUNT_HEADERS
from tests import operator_view_fixtures as fx
from tests.http_server import HttpTestServer
from tests.http_client import Client
from tests.test_moderation_service import KEY, NOW, FakeL1Backend, FakeL2Backend
from tests.test_static_assets import mounted_view
from tests.test_app_shell import shell_of

API_KEY = "integrate-client-key"
STATES = ("not_reachable", "not_ready", "no_key", "key_rejected", "key_accepted")


def bind_or_skip(case, handler):
    try:
        server = HTTPServer(("127.0.0.1", 0), handler)
    except PermissionError:
        case.skipTest("loopback bind is not allowed here")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    case.addCleanup(server.server_close)
    case.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_port}"


class Stub(BaseHTTPRequestHandler):
    """A stand-in API: answers each path from ``replies`` and records every request."""

    replies: dict = {}
    seen: list = []
    delay = 0.0

    def do_GET(self):
        type(self).seen.append((self.path, dict(self.headers)))
        time.sleep(self.delay)
        status, body, headers = self.replies.get(self.path, (404, {"error": {"code": "not_found"}}, {}))
        data = json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(data)), **headers}.items():
            self.send_header(name, value)
        try:
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:
            # The timeout test deliberately closes before the delayed reply.
            if not self.delay:
                raise

    def log_message(self, *args):
        pass


def stub(case, replies, delay=0.0):
    handler = type("Stub", (Stub,), {"replies": replies, "seen": [], "delay": delay})
    return bind_or_skip(case, handler), handler


def real_api(case):
    """The real moderation app on loopback, with one accepted key."""
    service = ModerationService(state_key=KEY, l1_backend=FakeL1Backend(), l2_backend=FakeL2Backend(), clock=lambda: NOW)
    app = ModerationApp(service, api_keys=[API_KEY])
    case.addCleanup(app.stop)
    handler = app.handler_class()
    handler.log_message = lambda *args, **kwargs: None
    server = HttpTestServer(handler)
    case.addCleanup(server.close)
    if server._socketpair:
        case.skipTest("loopback bind is not allowed here")
    return f"http://127.0.0.1:{server.server.server_port}", service


class GoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with fx.release():
            cls.views = fx.integrate_views()

    def test_every_integrate_view_equals_its_fixture(self):
        self.assertEqual(sorted(self.views), sorted(fx.INTEGRATE_NAMES))
        for name, value in self.views.items():
            with self.subTest(fixture=name):
                self.assertEqual(fx.dump(value), fx.golden_text(name))

    def test_no_key_value_reaches_a_view_or_an_answer(self):
        self.assertNotIn(fx.SYNTHETIC_KEY, json.dumps(self.views))
        self.assertTrue(self.views["integrate_compose"]["connection"]["key"]["configured"])

    def test_each_state_has_its_own_words(self):
        answers = {state: self.views[f"integrate_check_{state}"] for state in STATES}
        self.assertEqual({state: answer["state"] for state, answer in answers.items()}, {s: s for s in STATES})
        self.assertEqual(len({answer["label"] for answer in answers.values()}), len(STATES))
        self.assertEqual(len({answer["detail"] for answer in answers.values()}), len(STATES))
        incomplete = self.views["integrate_check_check_incomplete"]
        self.assertNotIn(incomplete["label"], {answer["label"] for answer in answers.values()})

    def test_the_view_distinguishes_the_local_and_dashboard_addresses(self):
        local, compose = self.views["integrate_local"]["connection"], self.views["integrate_compose"]["connection"]
        self.assertEqual(local["probe_address"], local["local_address"])
        self.assertEqual((compose["probe_address"], compose["local_address"]),
                         (fx.COMPOSE_ENDPOINT, "http://127.0.0.1:8767"))
        self.assertEqual(integrate_page.request_address({"TERNGUARD_API_PORT": "9100"}), "http://127.0.0.1:9100")
        self.assertEqual(integrate_page.request_address({"TERNGUARD_API_PORT": "x"}), "http://127.0.0.1:8767")

    def test_quick_start_commands_and_release_links(self):
        view = self.views["integrate_local"]
        self.assertEqual(view["quick_start"],
                         {"installed": False, "start": "make moderation-api", "verify": "make moderation-check"})
        release = "https://github.com/terniumai/ternguard/blob/v0.0.0/"
        for link in view["links"].values():
            self.assertTrue(link["href"].startswith(release), link)

    def test_an_installed_copy_gets_its_own_commands(self):
        with mock.patch.object(integrate_page.paths, "checkout_root", lambda: None):
            view = integrate_page.integrate_view(endpoint="http://127.0.0.1:9100", environ={})
        self.assertEqual(view["quick_start"], {"installed": True, "start": "ternguard api",
                                               "verify": "curl http://127.0.0.1:9100/v1/health"})

    def test_bundled_policies_cover_the_three_grade_bands(self):
        policies = self.views["integrate_local"]["policies"]
        self.assertEqual(policies["source"], "bundled")
        self.assertEqual([item["id"] for item in policies["items"]], ["grades_3_5", "grades_6_8", "grades_9_12"])

    def test_the_check_reports_the_policy_sets_the_api_reports(self):
        health = fx.health_answer()["policies"]
        for state in ("not_ready", "no_key", "key_rejected", "key_accepted"):
            answer = self.views[f"integrate_check_{state}"]
            self.assertEqual(answer["policies"]["source"], "api")
            reported = {item["id"]: {c["id"]: c["policy"] for c in item["components"]}
                        for item in answer["policies"]["items"]}
            self.assertEqual(reported, health, state)
            self.assertEqual(answer["api_version"], "1")
        self.assertIsNone(self.views["integrate_check_not_reachable"]["policies"])

    def test_no_control_creates_keys_shows_traffic_or_changes_settings(self):
        text = json.dumps(self.views["integrate_local"])
        self.assertNotIn('"form"', text)
        self.assertNotIn('"action"', text)
        self.assertEqual(self.views["integrate_local"]["connection"]["check_href"], "/integrate?check=1")


class ProbeTests(unittest.TestCase):
    """Each state over HTTP, and the probe rules: bound, no proxy, no redirect, key only to scope."""

    def keyed(self):
        return {integrate_page.KEY_SETTING: API_KEY}

    def test_not_reachable_when_nothing_listens(self):
        address, _ = stub(self, {})
        self.doCleanups()  # freed port
        answer = integrate_page.connection_check(address, self.keyed())
        self.assertEqual(answer["state"], "not_reachable")
        self.assertNotIn(API_KEY, json.dumps(answer))

    def test_real_api_without_a_key_with_a_wrong_key_and_with_the_right_key(self):
        address, service = real_api(self)
        cases = (({}, "no_key"), ({integrate_page.KEY_SETTING: "not-listed"}, "key_rejected"),
                 (self.keyed(), "key_accepted"))
        for environ, state in cases:
            with self.subTest(state=state):
                answer = integrate_page.connection_check(address, environ)
                self.assertEqual(answer["state"], state)
                reported = {item["id"]: {c["id"]: c["policy"] for c in item["components"]}
                            for item in answer["policies"]["items"]}
                self.assertEqual(reported, service.health()["policies"])
                self.assertNotIn("not-listed", json.dumps(answer))
                self.assertNotIn(API_KEY, json.dumps(answer))

    def test_not_ready_from_a_stub_that_answers_503(self):
        address, handler = stub(self, {"/v1/health": (503, fx.health_answer("not_ready"), {})})
        self.assertEqual(integrate_page.connection_check(address, self.keyed())["state"], "not_ready")
        self.assertEqual([path for path, _ in handler.seen], ["/v1/health"])  # no scope call when not ready

    def test_key_rejected_from_a_stub_and_the_key_goes_only_to_scope(self):
        address, handler = stub(self, {"/v1/health": (200, fx.health_answer(), {}),
                                       "/v1/scope": (401, {"error": {"code": "unauthorized"}}, {})})
        with mock.patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}):
            answer = integrate_page.connection_check(address, self.keyed())
        self.assertEqual(answer["state"], "key_rejected")
        (health_path, health_headers), (scope_path, scope_headers) = handler.seen
        self.assertEqual((health_path, scope_path), ("/v1/health", "/v1/scope"))
        self.assertNotIn("Authorization", health_headers)
        self.assertEqual(scope_headers["Authorization"], f"Bearer {API_KEY}")

    def test_a_scope_failure_other_than_401_or_403_is_not_a_rejected_key(self):
        for status in (404, 500, 302):
            with self.subTest(status=status):
                address, handler = stub(self, {"/v1/health": (200, fx.health_answer(), {}),
                                               "/v1/scope": (status, {}, {"Location": "http://127.0.0.1:9/x"})})
                self.assertEqual(integrate_page.connection_check(address, self.keyed())["state"], "check_incomplete")
                self.assertEqual(len(handler.seen), 2)

    def test_a_redirect_is_not_followed(self):
        target, target_handler = stub(self, {"/v1/health": (200, fx.health_answer(), {})})
        address, handler = stub(self, {"/v1/health": (302, {}, {"Location": f"{target}/v1/health"})})
        self.assertEqual(integrate_page.connection_check(address, self.keyed())["state"], "not_reachable")
        self.assertEqual((len(handler.seen), target_handler.seen), (1, []))

    def test_something_else_answering_is_not_a_moderation_api(self):
        address, _ = stub(self, {"/v1/health": (200, {"hello": "world"}, {})})
        self.assertEqual(integrate_page.connection_check(address, self.keyed())["state"], "not_reachable")

    def test_the_health_request_is_bounded(self):
        address, _ = stub(self, {"/v1/health": (200, fx.health_answer(), {})}, delay=3)
        started = time.monotonic()
        answer = integrate_page.connection_check(address, self.keyed())
        self.assertEqual(answer["state"], "not_reachable")
        self.assertLess(time.monotonic() - started, 2.5)

    def test_timeouts_are_short(self):
        seen = []

        def health(url, timeout):
            seen.append(("health", timeout))
            return 200, fx.health_answer()

        def transport(method, url, headers, body, timeout):
            seen.append(("scope", timeout))
            return integrate_page.TransportResponse(200, {}, b"{}")

        integrate_page.connection_check("http://api:8767", self.keyed(), health=health, transport=transport)
        self.assertEqual(seen, [("health", 1.0), ("scope", integrate_page.SCOPE_TIMEOUT)])
        self.assertLessEqual(integrate_page.SCOPE_TIMEOUT, 3)


class IntegrateHttpCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.probe, self.probe_handler = stub(self, {"/v1/health": (200, fx.health_answer(), {}),
                                                     "/v1/scope": (200, {"api": "1"}, {})})
        self.other, self.other_handler = stub(self, {"/v1/health": (200, fx.health_answer(), {})})
        env = mock.patch.dict("os.environ", {"TERNGUARD_URL": self.probe,
                                             integrate_page.KEY_SETTING: API_KEY})
        env.start()
        self.addCleanup(env.stop)
        self.app = SafetyApp(transcript_dir=fx.TRANSCRIPTS, store_path=self.root / "eval.sqlite3", config_path=None)
        handler = self.app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        server = HttpTestServer(handler)
        self.addCleanup(server.close)
        self.client = Client(self.app, server)


class IntegrateTests(IntegrateHttpCase):
    def test_a_plain_load_contacts_nothing(self):
        with mock.patch.object(integrate_page, "_health", side_effect=AssertionError("a plain load never probes")), \
                mock.patch.object(integrate_page, "_transport", side_effect=AssertionError("no scope call")):
            html, data = self.client.get("/integrate"), self.client.get("/integrate", json_mode=True)
        self.assertEqual((html.status, data.status), (200, 200))
        self.assertEqual((self.probe_handler.seen, self.other_handler.seen), ([], []))

    def test_html_and_json_carry_the_same_view(self):
        html, data = self.client.get("/integrate"), self.client.get("/integrate", json_mode=True)
        mounted = mounted_view(html.text)
        self.assertEqual(mounted["screen"], "integrate")
        self.assertEqual(mounted["view"], json.loads(data.text))
        for reply in (html, data):
            self.assertEqual({k: reply.headers[k.lower()] for k in MOUNT_HEADERS}, MOUNT_HEADERS)
        self.assertTrue(data.headers["content-type"].startswith("application/json"))
        self.assertNotIn(API_KEY, html.text + data.text)
        self.assertTrue(json.loads(data.text)["connection"]["key"]["configured"])

    def test_the_check_contacts_only_the_configured_endpoint(self):
        reply = self.client.get(f"/integrate?check=1&endpoint={self.other}&url={self.other}")
        self.assertEqual(reply.status, 200)
        self.assertTrue(reply.headers["content-type"].startswith("application/json"))
        self.assertEqual({k: reply.headers[k.lower()] for k in MOUNT_HEADERS}, MOUNT_HEADERS)
        answer = json.loads(reply.text)
        self.assertEqual((answer["state"], answer["address"]), ("key_accepted", self.probe))
        self.assertEqual([path for path, _ in self.probe_handler.seen], ["/v1/health", "/v1/scope"])
        self.assertEqual(self.other_handler.seen, [])
        self.assertNotIn(API_KEY, reply.text)

    def test_the_menu_has_integrate_before_configuration(self):
        page = self.client.get("/integrate").text
        menu = shell_of(page)["menu"]
        expected = ["Get started", "Results", "Live chats", "Integrate", "Configuration"]
        self.assertEqual([item["label"] for item in menu], expected)
        self.assertEqual([item["href"] for item in menu if item["current"]], ["/integrate"])

    def test_get_started_links_integrate(self):
        view = json.loads(self.client.get("/", json_mode=True).text)
        self.assertEqual(view["connect"]["link"]["href"], "/integrate")


class StartLinkTests(unittest.TestCase):
    def test_the_api_reference_moved_from_get_started_to_integrate(self):
        self.assertFalse(hasattr(start_page, "API_GUIDE"))
        self.assertEqual(integrate_page.API_GUIDE, "docs/api-contract.md")


class ComposeTests(unittest.TestCase):
    """The file only; `docker compose config` and the live start run outside the unit suite."""

    def setUp(self):
        self.text = (Path(__file__).resolve().parent.parent / "compose.yaml").read_text(encoding="utf-8")

    def service(self, name):
        return re.search(rf"^  {name}:\n(.*?)(?=^  \w|^\S)", self.text, re.M | re.S).group(1)

    def test_the_api_service_runs_ternguard_api_with_keys_and_a_health_check(self):
        api = self.service("api")
        self.assertIn('command: ["ternguard-api", "--host", "0.0.0.0", "--port", "8767"]', api)
        self.assertIn('"127.0.0.1:8767:8767"', api)
        for name in ("TERNGUARD_STATE_KEY", "TERNGUARD_API_KEYS", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
            self.assertIn(f"{name}: ${{{name}:-}}", api)
        self.assertIn("/v1/health", api)

    def test_the_dashboard_reaches_the_api_by_its_service_address_and_starts_alone(self):
        app = self.service("app")
        self.assertIn(f"TERNGUARD_URL: {fx.COMPOSE_ENDPOINT}", app)
        self.assertIn("TERNGUARD_API_KEY: ${TERNGUARD_API_KEY:-}", app)
        self.assertNotIn("depends_on", self.text)

    def test_both_services_are_published_on_loopback_only(self):
        published = re.findall(r'^\s+- "([^"]*:\d+)"$', self.text, re.M)
        self.assertEqual(published, ["127.0.0.1:8765:8765", "127.0.0.1:8767:8767"])
        # A required (:?) API setting would stop `docker compose up app` when only the dashboard is wanted.
        self.assertIsNone(re.search(r"TERNGUARD_(STATE_KEY|API_KEYS?):\?", self.text))


if __name__ == "__main__":
    unittest.main()
