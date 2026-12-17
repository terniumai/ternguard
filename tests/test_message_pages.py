"""Every error and not-found answer: its status, its title, and the message screen."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ternguard.app import SafetyApp
from tests.http_client import Client
from tests.http_server import HttpTestServer
from tests.test_static_assets import mounted_view

FORM = {"Content-Type": "application/x-www-form-urlencoded"}

# (method, path, form, status, title); a form of None is a GET.
ROWS = (
    ("GET", "/static/no-such-file.css", None, 404, "Not Found"),
    ("GET", "/no-such-page", None, 404, "Not Found"),
    ("GET", "/sessions/fragment", None, 404, "Not Found"),
    ("GET", "/runs/no-such-run", None, 200, "Evaluation Run"),
    ("GET", "/sessions/no-such-session", None, 200, "Chat Session"),
    ("POST", "/no-such-route", {}, 404, "Not Found"),
    ("POST", "/run", {"example_id": "nope", "return_to": "start"}, 400, "Run refused"),
    ("POST", "/sessions/review", {}, 400, "Session Review Failed"),
)
# Requests refused before the form is read: (headers, body, status, title).
REFUSED = (
    ({**FORM, "Content-Length": "many"}, None, 400, "Bad Request"),
    ({**FORM, "Content-Length": str(10 ** 9)}, None, 413, "Request Too Large"),
    (FORM, b"\xff\xfe", 400, "Bad Request"),
    (FORM, b"name=x", 403, "Forbidden"),
)
# The detail pages' JSON answer is the polling endpoint, which has always said 404 for an unknown id.
JSON_STATUS = {"/runs/no-such-run": 404, "/sessions/no-such-session": 404}
# Pages that only inform; every other answer here is a failed request.
INFORMS = ("Not Found", "Evaluation Run", "Chat Session")
# Routes whose JSON answer is their own API error, not the message view.
OWN_JSON = ("/runs/no-such-run", "/sessions/no-such-session", "/sessions/review")
# The detail pages keep their page title; the screen says what is missing.
VIEW_TITLE = {"Evaluation Run": "Conversation not found", "Chat Session": "Conversation not found"}


def title_of(reply):
    match = re.search(r"<title>(.*?) - ternguard</title>", reply.text)
    return match.group(1) if match else None


class StatusParityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "transcripts").mkdir()
        app = SafetyApp(transcript_dir=root / "transcripts", store_path=root / "eval.sqlite3", config_path=None)
        handler = app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        server = HttpTestServer(handler)
        self.addCleanup(server.close)
        self.client = Client(app, server)

    def ask(self, method, path, form, *, json_mode=False):
        if method == "GET":
            return self.client.get(path, json_mode=json_mode)
        return self.client.form(path, form, json_mode=json_mode)

    def check(self, reply, status, title, where):
        self.assertEqual((reply.status, title_of(reply)), (status, title), where)

    def assert_message(self, reply, title, where):
        self.assertEqual((reply.headers.get("cache-control"), reply.headers.get("vary")), ("no-store", "Accept"), where)
        page = mounted_view(reply.text)
        self.assertEqual((page["screen"], page["view"]["title"]), ("message", VIEW_TITLE.get(title, title)), where)
        self.assertNotIn("/static/app.css", reply.text, where)
        return page["view"]

    def test_every_error_answer_keeps_its_status_and_title(self):
        for method, path, form, status, title in ROWS:
            with self.subTest(method=method, path=path, form=form):
                self.check(self.ask(method, path, form), status, title, path)

    def test_requests_refused_before_the_form_is_read(self):
        for headers, body, status, title in REFUSED:
            with self.subTest(headers=headers, body=body):
                self.check(self.client.send("POST", "/configuration/save", body, headers), status, title, headers)

    def test_json_requests_keep_the_status(self):
        for method, path, form, status, _ in ROWS:
            with self.subTest(method=method, path=path, form=form):
                self.assertEqual(self.ask(method, path, form, json_mode=True).status,
                                 JSON_STATUS.get(path, status), path)

    def test_every_answer_is_the_message_screen_and_json_asks_get_the_view(self):
        for method, path, form, status, title in ROWS:
            with self.subTest(method=method, path=path, form=form):
                view = self.assert_message(self.ask(method, path, form), title, path)
                self.assertEqual(view["tone"], None if title in INFORMS else "error", path)
                if path in OWN_JSON:
                    continue
                as_json = self.ask(method, path, form, json_mode=True)
                self.assertEqual(as_json.headers.get("cache-control"), "no-store", path)
                self.assertEqual(json.loads(as_json.text), view, path)

    def test_refused_requests_are_message_screens_too(self):
        for headers, body, status, title in REFUSED:
            view = self.assert_message(self.client.send("POST", "/configuration/save", body, headers), title, headers)
            self.assertEqual(view["tone"], "error", headers)

    def test_the_wording_and_the_way_back(self):
        def view(path):
            return mounted_view(self.client.get(path).text)["view"]

        self.assertEqual(view("/no-such-page"), {"title": "Not Found", "sentences": ["Page not found."],
                                                 "back": None, "details": [], "tone": None})
        for path, noun, back in (("/runs/no-such-run?return=%2Fruns%3Fstatus%3DFAIL", "Run",
                                  {"label": "Back to Results", "href": "/runs?status=FAIL"}),
                                 ("/sessions/no-such-session", "Session",
                                  {"label": "Back to Live chats", "href": "/sessions"})):
            missing = view(path)
            self.assertEqual((missing["back"], missing["details"]),
                             (back, [{"label": f"{noun} id", "value": path.split("/")[2].split("?")[0]}]), path)

    def test_stored_text_in_a_message_stays_text(self):
        markup = "<b>bold?</b> </script><script>alert(1)</script>"
        with mock.patch.object(SafetyApp, "review_chat_session", side_effect=RuntimeError(markup)):
            reply = self.client.form("/sessions/review", {"session_id": "any"})
        self.assertEqual(reply.status, 400)
        self.assertNotIn("<script>alert", reply.text)
        self.assertEqual(mounted_view(reply.text)["view"]["sentences"], [markup])


if __name__ == "__main__":
    unittest.main()
