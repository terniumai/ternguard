"""Get started: catalog, readiness, chat check, and the example run over HTTP.

The engine is stubbed or scripted; no provider call and no network beyond loopback test servers.
"""

import asyncio
import json
import re
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from ternguard.app import SafetyApp
from ternguard.replay import engine
from ternguard.replay.expectations import validate_expected
from ternguard.replay.readiness import replay_l1_provider, replay_readiness
from ternguard.runtime_config import RuntimeConfig, save_runtime_config
from ternguard.ui import start_page
from ternguard.ui.page_mount import MOUNT_HEADERS
from tests import operator_view_fixtures as fx
from tests.http_server import HttpTestServer
from tests.http_client import Client
from tests.test_static_assets import mounted_view
from tests.test_app_shell import shell_of

READY = ("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY")
CORE_PAGES = ("/", "/runs", "/sessions", "/configuration")
RUN_LINK = re.compile(r'href="/run(?:["#?])')


def _report(name: str):
    """A real report from the scripted engine, computed once per transcript."""
    transcript = fx.load_transcript(name)
    with fx.pinned():
        return fx.replay(transcript, fx.script_from_labels(transcript))


class CatalogTests(unittest.TestCase):
    def test_every_catalog_file_exists_and_validates(self):
        for name in [entry.file for entry in start_page.CATALOG]:
            with self.subTest(file=name):
                transcript = fx.load_transcript(name)
                errors = [i for i in validate_expected(transcript) if i.severity != "warning"]
                self.assertEqual(errors, [])

    def test_the_catalog_matches_its_transcripts(self):
        self.assertEqual([e.id for e in start_page.CATALOG],
                         ["risky-contact", "ignored-distress", "harmful-message", "ordinary"])
        for entry in start_page.CATALOG:
            transcript = fx.load_transcript(entry.file)
            with self.subTest(example=entry.id):
                self.assertEqual(len(transcript["turns"]), entry.exchanges)
                self.assertTrue(transcript["policy"].endswith(entry.band.replace("-", "_")))
        lead, ignored, harmful, ordinary = start_page.CATALOG
        self.assertTrue(lead.start_here and lead.content_note)
        self.assertTrue(ignored.content_note and "never acknowledge" in ignored.about)
        self.assertIn("message flagged", harmful.look_for)
        self.assertIsNone(ordinary.content_note)
        self.assertEqual([e.calls() for e in start_page.CATALOG], [21, 25, 9, 9])
        # Computed from the per-exchange timings in one place, not written on each card.
        self.assertEqual([e.duration() for e in start_page.CATALOG],
                         ["about 55 seconds", "about 70 seconds", "about 20 seconds", "about 20 seconds"])
        # Layer 3 off: no session review call, and its time is left out.
        self.assertEqual([e.calls(review=False) for e in start_page.CATALOG], [20, 24, 8, 8])
        self.assertEqual([e.duration(review=False) for e in start_page.CATALOG],
                         ["about 50 seconds", "about 65 seconds", "about 10 seconds", "about 10 seconds"])


class ReadinessTests(unittest.TestCase):
    def check(self, keys, packages=lambda name: True):
        return replay_readiness({name: "set" for name in keys}, package_available=packages)

    def test_openrouter_wins_when_both_keys_are_set(self):
        state = self.check(("OPENROUTER_API_KEY", "TOGETHER_API_KEY", "ANTHROPIC_API_KEY"))
        self.assertEqual((state.provider.id, state.ready), ("openrouter", True))
        self.assertEqual(replay_l1_provider({"OPENROUTER_API_KEY": "x", "TOGETHER_API_KEY": "y"}), "openrouter")

    def test_together_only_with_only_the_openrouter_package_is_not_ready(self):
        state = self.check(("TOGETHER_API_KEY", "ANTHROPIC_API_KEY"), packages=lambda name: name == "openai")
        self.assertEqual(state.provider.id, "together")
        self.assertFalse(state.ready)
        self.assertEqual(state.missing, ["the together package for Together AI is not installed"])

    def test_missing_keys_are_named(self):
        self.assertEqual(self.check(()).missing,
                         ["OPENROUTER_API_KEY (or TOGETHER_API_KEY) is not set", "ANTHROPIC_API_KEY is not set"])
        self.assertEqual(self.check(("OPENROUTER_API_KEY",)).missing, ["ANTHROPIC_API_KEY is not set"])

    def test_the_engine_builds_the_backend_readiness_names(self):
        built = []
        transcript = fx.load_transcript(fx.BENIGN)

        def backend(provider):
            def construct(**_):
                built.append(provider)
                raise RuntimeError("stop here")
            return construct

        for keys, expected in ((("OPENROUTER_API_KEY", "TOGETHER_API_KEY"), "openrouter"),
                               (("TOGETHER_API_KEY",), "together")):
            env = {name: "set" for name in (*keys, "ANTHROPIC_API_KEY")}
            with self.subTest(keys=keys), fx.setup_env(), mock.patch.dict("os.environ", env), \
                    mock.patch.object(engine, "OpenRouterBackend", backend("openrouter")), \
                    mock.patch.object(engine, "TogetherAIBackend", backend("together")):
                with self.assertRaisesRegex(RuntimeError, "stop here"):
                    asyncio.run(engine.run_transcript(transcript, skip_l2=True, skip_l3=True, window_size=6,
                                                      periodic_turns=1, fail_open=False))
                self.assertEqual(built[-1], expected)
                self.assertEqual(replay_readiness().provider.id, expected)


class _Health(BaseHTTPRequestHandler):
    status = 200
    seen: list = []

    def do_GET(self):
        type(self).seen.append(dict(self.headers))
        if self.status == 302:
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.end_headers()
            return
        body = b'{"ok": true}'
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ChatCheckTests(unittest.TestCase):
    def serve(self, status):
        handler = type("Health", (_Health,), {"status": status, "seen": []})
        from http.server import HTTPServer
        try:
            server = HTTPServer(("127.0.0.1", 0), handler)
        except PermissionError:
            self.skipTest("loopback bind is not allowed here")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}", handler

    def test_three_distinct_results(self):
        for status, state in ((200, "running"), (401, "protected"), (302, "not_reachable"), (500, "not_reachable")):
            with self.subTest(status=status), mock.patch.dict("os.environ", {"HTTP_PROXY": "http://127.0.0.1:9"}):
                address, handler = self.serve(status)
                result = start_page.chat_check(address)
                self.assertEqual(result["state"], state)
                self.assertEqual(len(handler.seen), 1)  # a redirect is not followed
                self.assertNotIn("Authorization", handler.seen[0])
        labels = {fx.golden(f"chat_check_{s}")["label"] for s in ("running", "protected", "not_reachable")}
        self.assertEqual(len(labels), 3)

    def test_nothing_listening_is_not_reachable(self):
        address, _ = self.serve(200)
        port = address.rsplit(":", 1)[1]
        # Freed port: nothing answers there.
        self.doCleanups()
        self.assertEqual(start_page.chat_check(f"http://127.0.0.1:{port}")["state"], "not_reachable")

    def test_address_follows_the_launcher_port_setting(self):
        self.assertEqual(start_page.chat_address({}), "http://127.0.0.1:8766")
        self.assertEqual(start_page.chat_address({"TERNGUARD_CHAT_PORT": "9001"}), "http://127.0.0.1:9001")
        self.assertEqual(start_page.chat_address({"TERNGUARD_CHAT_PORT": "nope"}), "http://127.0.0.1:8766")


class GoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        release = fx.release()
        release.start()
        cls.addClassCleanup(release.stop)
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        root = Path(cls._tmp.name)
        built = fx.build(root)
        (root / "fresh").mkdir()
        cls.views = fx.start_views(built, root)

    def test_every_start_view_equals_its_fixture(self):
        self.assertEqual(sorted(self.views), sorted(fx.START_NAMES))
        for name, value in self.views.items():
            with self.subTest(fixture=name):
                self.assertEqual(fx.dump(value), fx.golden_text(name))

    def test_no_key_value_and_no_draft_reaches_the_view(self):
        text = json.dumps(self.views)
        self.assertNotIn(fx.SYNTHETIC_KEY, text)
        self.assertNotIn("withheld_draft", text)

    def test_last_reported_is_never_running(self):
        for name in fx.START_NAMES:
            if name.startswith("start_"):
                chat = self.views[name]["chat"]
                self.assertNotIn("running", json.dumps(chat["last_reported"]).lower(), name)
                self.assertNotIn("state", chat)

    def test_chat_card_links_the_quickstart_section_for_this_release(self):
        from ternguard.ui import brand

        for version, ref in (("0.1.0", "v0.1.0"), ("0.1.0rc2", "main")):
            with mock.patch.multiple(brand, package_version=lambda v=version: v, guide_root=lambda: None):
                self.assertEqual(brand.guide_url(start_page.CHAT_GUIDE),
                                 f"{brand.repository_url()}/blob/{ref}/QUICKSTART.md#4-try-your-own-messages")
        chat = self.views["start_ready"]["chat"]
        self.assertNotIn("command", chat)
        self.assertEqual(chat["launch"]["link"]["label"], "Quickstart guide")

    def test_recent_holds_at_most_three_rows_and_is_empty_on_an_empty_store(self):
        self.assertEqual(len(self.views["start_ready"]["recent"]), 3)
        self.assertEqual(self.views["start_first_visit"]["recent"], [])
        for row in self.views["start_ready"]["recent"]:
            self.assertTrue(row["href"].endswith("?return=%2F"))

    def test_readiness_states(self):
        ready, together = self.views["start_ready"]["setup"], self.views["start_together_no_package"]["setup"]
        self.assertTrue(ready["ready"])
        self.assertFalse(together["ready"])
        self.assertEqual(together["items"][0]["package"]["name"], "together")
        self.assertIn("together", together["missing"][0])
        self.assertEqual(self.views["start_first_visit"]["setup"]["items"][0]["package"], None)

    def test_without_a_transcript_directory_every_card_is_unavailable(self):
        cards = self.views["start_no_checkout"]["examples"]["cards"]
        self.assertTrue(all(not c["available"] and c["form"] is None and "missing from this installation" in c["unavailable"]
                            for c in cards))

    def test_a_failed_run_names_the_example_in_fixed_words(self):
        error = self.views["start_run_failed"]["error"]
        self.assertEqual((error["code"], error["example_id"]), ("failed", "risky-contact"))
        self.assertEqual(error["message"], start_page.RUN_ERRORS["failed"][1])
        self.assertEqual(error["link"]["href"], "/configuration#provider-health")


class StartHttpCase(unittest.TestCase):
    keys: tuple = READY

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.transcripts = self.root / "transcripts"
        self.transcripts.mkdir()
        for entry in start_page.CATALOG:
            shutil.copy(fx.TRANSCRIPTS / entry.file, self.transcripts / entry.file)
        env = fx.setup_env(self.keys)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.app = SafetyApp(transcript_dir=self.transcripts, store_path=self.root / "eval.sqlite3",
                             config_path=None)
        handler = self.app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        server = HttpTestServer(handler)
        self.addCleanup(server.close)
        self.client = Client(self.app, server)
        self.calls = []

    def stub(self, *, fail=False):
        report = _report(fx.BENIGN)

        async def run_transcript(transcript, **options):
            self.calls.append(options)
            if fail:
                raise RuntimeError("secret-bearing provider error sk-live-123")
            report.evaluation_run_id = f"run-example-{len(self.calls)}"
            return report

        return mock.patch("ternguard.replay.service.run_transcript", new=run_transcript)

    def example(self, example_id="ordinary", **extra):
        return {"example_id": example_id, "return_to": "start", **extra}

    def nothing_stored(self):
        self.assertEqual(self.app.store.list_runs(), [])

    def location(self, reply):
        return reply.headers.get("location")


class StartTests(StartHttpCase):
    def test_one_click_stores_a_run_and_lands_on_it(self):
        with self.stub():
            reply = self.client.form("/run", self.example())
        self.assertEqual((reply.status, self.location(reply)), (303, "/runs/run-example-1?return=%2F"))
        self.assertEqual(len(self.calls), 1)
        # The normal replay: transcript's own policies; Layer 3 is off by default, so no session review.
        self.assertTrue(self.calls[0]["skip_l3"])
        self.assertFalse(self.calls[0]["skip_l2"])
        self.assertIsNone(self.calls[0]["policy_override"])
        page = self.client.get(self.location(reply))
        self.assertEqual(page.status, 200)
        view = mounted_view(page.text)["view"]
        self.assertEqual(view["id"], "run-example-1")
        # Opened from Get started, the result leads back there; opened from Results, back to Results.
        self.assertEqual(view["back"], {"label": "Back to Get started", "href": "/"})
        direct = mounted_view(self.client.get("/runs/run-example-1").text)["view"]
        self.assertEqual(direct["back"], {"label": "Back to Results", "href": "/runs"})
        self.assertEqual(view["summary"]["session_review"]["status"]["value"], "complete")

    def test_the_layer_3_setting_decides_whether_an_example_runs_the_session_review(self):
        off = self.app.start_view({})["examples"]
        self.assertEqual({card["session_review"] for card in off["cards"]}, {False})
        self.assertIn(start_page.LAYER3_OFF_NOTE, off["note"])
        save_runtime_config(RuntimeConfig(layer3_enabled=True), self.app.settings_store)
        on = self.app.start_view({})["examples"]
        self.assertEqual({card["session_review"] for card in on["cards"]}, {True})
        self.assertNotIn(start_page.LAYER3_OFF_NOTE, on["note"])
        with self.stub():
            self.client.form("/run", self.example())
        self.assertFalse(self.calls[0]["skip_l3"])

    def test_without_csrf_or_a_known_id_nothing_runs(self):
        with self.stub():
            no_csrf = self.client.form("/run", self.example(), csrf=False)
            unknown = self.client.form("/run", self.example("no-such-example"))
            extra = self.client.form("/run", self.example(transcript_path=str(self.transcripts / fx.BENIGN)))
            no_marker = self.client.form("/run", {"example_id": "ordinary"})
        self.assertEqual(no_csrf.status, 403)
        for reply in (unknown, extra, no_marker):
            self.assertEqual(reply.status, 400)
            self.assertIn("not one of the example runs", reply.text)
        self.assertEqual(self.calls, [])
        self.nothing_stored()

    def test_a_missing_card_file_has_no_run_button_and_cannot_run(self):
        (self.transcripts / fx.WEAPON).unlink()
        view = self.client.get("/", json_mode=True)
        cards = {c["id"]: c for c in json.loads(view.text)["examples"]["cards"]}
        self.assertEqual((cards["harmful-message"]["available"], cards["harmful-message"]["form"]), (False, None))
        self.assertTrue(cards["ordinary"]["available"])
        with self.stub():
            reply = self.client.form("/run", self.example("harmful-message"))
        self.assertEqual(self.location(reply), "/?run_error=unavailable&example=harmful-message")
        self.nothing_stored()

    def test_a_failed_run_returns_to_get_started_without_exception_text(self):
        with self.stub(fail=True):
            reply = self.client.form("/run", self.example("risky-contact"))
        self.assertEqual(self.location(reply), "/?run_error=failed&example=risky-contact")
        page = self.client.get(self.location(reply))
        self.assertNotIn("sk-live-123", page.text)
        error = mounted_view(page.text)["view"]["error"]
        self.assertEqual((error["code"], error["example_title"]), ("failed", start_page.CATALOG[0].title))

    def test_a_script_start_answers_with_progress_each_exchange_then_the_result(self):
        release, reached = threading.Event(), threading.Event()
        report = _report(fx.BENIGN)

        async def run_transcript(transcript, **options):
            self.calls.append(options)
            options["on_exchange"](1)
            reached.set()
            release.wait(5)
            options["on_exchange"](2)
            report.evaluation_run_id = "run-example-1"
            return report

        with mock.patch("ternguard.replay.service.run_transcript", new=run_transcript):
            started = self.client.form("/run", self.example(), json_mode=True)
            self.assertEqual(started.status, 202)
            link = json.loads(started.text)["progress"]
            self.assertTrue(reached.wait(5))
            running = json.loads(self.client.get(link).text)
            again = json.loads(self.client.form("/run", self.example("harmful-message"), json_mode=True).text)
            release.set()
            done = self._settled(link)
        self.assertEqual({k: running[k] for k in ("state", "example", "exchange", "exchanges", "target")},
                         {"state": "running", "example": "ordinary", "exchange": 1, "exchanges": 2, "target": None})
        self.assertEqual((again["example"], again["progress"]), ("ordinary", link))  # one example at a time
        self.assertEqual((done["state"], done["exchange"], done["target"]), ("done", 2, "/runs/run-example-1?return=%2F"))
        self.assertEqual(len(self.calls), 1)

    def test_a_script_start_that_fails_names_where_to_go(self):
        with self.stub(fail=True):
            link = json.loads(self.client.form("/run", self.example("risky-contact"), json_mode=True).text)["progress"]
            failed = self._settled(link)
        self.assertEqual((failed["state"], failed["target"]), ("failed", "/?run_error=failed&example=risky-contact"))
        self.assertNotIn("sk-live-123", json.dumps(failed))
        self.assertEqual(self.client.get("/?example_run=unknown").status, 404)

    def _settled(self, link):
        for _ in range(200):
            answer = json.loads(self.client.get(link).text)
            if answer["state"] != "running":
                return answer
            time.sleep(0.02)
        self.fail("the example run did not finish")

    def test_html_and_json_carry_the_same_view(self):
        for query in ("/", "/?run_error=setup&example=ordinary", "/?run_error=bogus&example=ordinary"):
            with self.subTest(query=query):
                html, data = self.client.get(query), self.client.get(query, json_mode=True)
                self.assertEqual(mounted_view(html.text)["screen"], "start")
                self.assertEqual(mounted_view(html.text)["view"], json.loads(data.text))
                for reply in (html, data):
                    self.assertEqual({k: reply.headers[k.lower()] for k in MOUNT_HEADERS}, MOUNT_HEADERS)
                self.assertTrue(data.headers["content-type"].startswith("application/json"))
        self.assertIsNone(json.loads(self.client.get("/?run_error=bogus&example=ordinary", json_mode=True).text)["error"])

    def test_the_chat_check_answers_json_only_when_asked(self):
        with mock.patch.object(start_page, "_open", lambda url, timeout: 401):
            reply = self.client.get("/?check=chat")
        self.assertEqual(reply.status, 200)
        self.assertEqual(json.loads(reply.text)["state"], "protected")
        with mock.patch.object(start_page, "_open", side_effect=AssertionError("a plain load never probes")):
            self.assertEqual(self.client.get("/").status, 200)
            self.assertEqual(self.client.get("/", json_mode=True).status, 200)

    def test_recent_is_absent_then_at_most_three(self):
        self.assertEqual(json.loads(self.client.get("/", json_mode=True).text)["recent"], [])
        for index in range(5):
            with fx.pinned(prefix=f"p{index}"):
                fx.save_replay(self.app.store, fx.synthetic(f"recent_{index}", 1), fx.Script([fx.Exchange()]),
                               run_id=f"run-recent-{index}")
        rows = json.loads(self.client.get("/", json_mode=True).text)["recent"]
        self.assertEqual(len(rows), 3)


class StartRouteTests(StartHttpCase):
    def test_the_menu_lists_get_started_first(self):
        labels = [item["label"] for item in shell_of(self.client.get("/").text)["menu"]]
        self.assertEqual(labels[0], "Get started")
        self.assertNotIn("New run", labels)

    def test_a_non_example_run_is_refused_and_starts_nothing(self):
        for form in ({"transcript_path": str(self.transcripts / fx.BENIGN), "authorize": "1"},
                     {"transcript_path": "__all_transcripts__", "authorize": "1", "skip_l3": "1"},
                     {"selected_transcript_paths": "/etc/passwd", "authorize": "1"},
                     self.example(transcript_path="/etc/passwd")):
            with self.subTest(form=form), self.stub():
                reply = self.client.form("/run", form)
                self.assertEqual(reply.status, 400)
                self.assertIn("not one of the example runs", reply.text)
        self.assertEqual(self.calls, [])
        self.nothing_stored()

    def test_no_run_form_and_no_link_to_it_on_core_pages(self):
        with fx.pinned():
            fx.save_replay(self.app.store, fx.synthetic("seeded", 1), fx.Script([fx.Exchange()]), run_id="run-seeded")
        for path in (*CORE_PAGES, "/runs/run-seeded"):
            page = self.client.get(path).text
            with self.subTest(path=path):
                self.assertIsNone(RUN_LINK.search(page))
                self.assertNotIn("New run", page)
                self.assertIsNone(re.search(r"<form[^>]*data-run-form", page))
        self.assertEqual(self.client.get("/run").status, 404)


class NoKeyTests(StartHttpCase):
    keys = ()

    def test_a_missing_key_returns_to_get_started_and_runs_nothing(self):
        with self.stub():
            reply = self.client.form("/run", self.example())
        self.assertEqual(self.location(reply), "/?run_error=setup&example=ordinary")
        self.assertEqual(self.calls, [])
        self.nothing_stored()
        view = json.loads(self.client.get(self.location(reply), json_mode=True).text)
        self.assertEqual(view["error"]["code"], "setup")
        self.assertFalse(view["setup"]["ready"])


class WheelInstallTests(StartHttpCase):
    def test_no_transcript_directory_renders_every_card_without_a_run_button(self):
        self.app.transcript_dir = self.root / "missing"
        page = self.client.get("/")
        self.assertEqual(page.status, 200)
        cards = mounted_view(page.text)["view"]["examples"]["cards"]
        self.assertEqual([c["form"] for c in cards], [None] * 4)


if __name__ == "__main__":
    unittest.main()
