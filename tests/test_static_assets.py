"""Static route, stylesheet delivery, and the operator page mount."""

import base64
import json
import re
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from ternguard.app import SafetyApp, _html
from ternguard.ui.page_mount import PAGE_DATA_ID, mount, page_data_json
from ternguard.ui.static_assets import IMMUTABLE, STATIC_ASSETS, asset_bytes, static_url, version_of
from tests.http_server import HttpTestServer

FIXTURES = Path(__file__).parent / "fixtures" / "operator_views"

HOSTILE = {
    "close": "</script><script>alert(1)</script>",
    "comment": "<!-- <script>",
    "markup": '<b onclick="x()">bold</b> & &amp; <img src=x>',
    "form": '<form method="post"><input name="a"></form>',
    "separators": "a\u2028b\u2029c",
    "nested": [{"text": "</SCRIPT >"}, None, 3, True],
}


class _PageData(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.inside, self.scripts, self.chunks = False, 0, []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts += 1
            self.inside = ("id", PAGE_DATA_ID) in attrs

    def handle_endtag(self, tag):
        if tag == "script":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.chunks.append(data)


def mounted_view(html):
    """The page-data envelope as a browser would read it: ``{"screen", "view", "csrf"}``."""
    parser = _PageData()
    parser.feed(html)
    if not parser.chunks:
        raise AssertionError("page has no operator page data")
    return json.loads("".join(parser.chunks))


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.raw = status, headers, body

    @property
    def text(self):
        return self.raw.decode("utf-8")


class AppCase(unittest.TestCase):
    env = {}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "transcripts").mkdir()
        with patch.dict("os.environ", self.env):
            self.app = SafetyApp(transcript_dir=root / "transcripts", store_path=root / "eval.sqlite3", config_path=None)
        handler = self.app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        self.server = HttpTestServer(handler)
        self.addCleanup(self.server.close)

    def seed_run(self, run_id="run-seeded"):
        """One stored replay, so a test has a page that mounts a React screen."""
        from tests import operator_view_fixtures as fx

        with fx.pinned():
            return fx.save_replay(self.app.store, fx.synthetic("seeded", 1), fx.Script([fx.Exchange()]), run_id=run_id)

    def get(self, path, headers=None):
        connection = self.server.connection()
        try:
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            return Reply(response.status, {k.lower(): v for k, v in response.getheaders()}, response.read())
        finally:
            connection.close()


class StaticRouteTests(AppCase):
    def test_operator_bundle_is_committed(self):
        bundle = asset_bytes("operator/operator.js")
        self.assertIsNotNone(bundle, "run `cd web && npm ci && npm run build` and commit ternguard/static/operator")
        self.assertGreater(len(bundle), 1000)

    def test_table_files_are_served_with_their_type(self):
        for name, asset in STATIC_ASSETS.items():
            reply = self.get(f"/static/{name}")
            self.assertEqual(reply.status, 200, name)
            self.assertEqual(reply.raw, asset_bytes(name), name)
            self.assertEqual(reply.headers["content-type"], asset.content_type)
            self.assertEqual(reply.headers["x-content-type-options"], "nosniff")

    def test_only_the_current_version_is_cached(self):
        current = static_url("operator.css")
        self.assertEqual(current, f"/static/operator.css?v={version_of(asset_bytes('operator.css'))}")
        self.assertEqual(self.get(current).headers["cache-control"], IMMUTABLE)
        for stale in ("/static/operator.css", "/static/operator.css?v=", "/static/operator.css?v=000000000000"):
            self.assertEqual(self.get(stale).headers["cache-control"], "no-cache", stale)

    def test_names_outside_the_table_are_not_found(self):
        for path in ("/static/", "/static/missing.css", "/static/../app.py", "/static/../static/app.css",
                     "/static/%2e%2e/app.py", "/static/..%2fapp.py", "/static/%2e%2e%2fapp.py", "/static/app%2ecss",
                     "/static/operator/../app.css", "/static/./app.css", "/static//app.css", "/static/APP.CSS", "/static/app.css", "/static/report.css",
                     "/static/app.css/", "/static/operator", "/static/operator/", "/static/%2fetc%2fpasswd",
                     "/static/policy_configs/k8.json", "/static/../../pyproject.toml"):
            reply = self.get(path)
            self.assertEqual(reply.status, 404, path)
            # The not-found page is never cached, and never under the static assets' long cache.
            self.assertEqual(reply.headers.get("cache-control"), "no-store", path)

    def test_pages_link_the_stylesheets_instead_of_inlining_them(self):
        css = asset_bytes("operator.css").decode("utf-8")
        samples = [css[i:i + 80] for i in range(0, len(css) - 80, len(css) // 7)]
        operator = ("brand/ternium-colors.css", "tokens.css", "operator.css")
        for path in ("/", "/runs", "/sessions", "/configuration", "/integrate", "/no-such-page"):
            page = self.get(path).text
            self.assertEqual(re.findall(r'<link rel="stylesheet" href="([^"]+)">', page),
                             [static_url(name) for name in operator], path)
            self.assertNotIn("<style>", page, path)
            for sample in samples:
                self.assertNotIn(sample, page, path)


class AuthenticatedStaticTests(AppCase):
    env = {"TERNGUARD_APP_USERNAME": "operator", "TERNGUARD_APP_PASSWORD": "synthetic-pass"}

    def test_static_files_need_the_same_authentication(self):
        token = base64.b64encode(b"operator:synthetic-pass").decode()
        wrong = base64.b64encode(b"operator:nope").decode()
        for path in ("/static/operator.css", "/runs", static_url("operator/operator.js"), f"/runs/{self.seed_run()}"):
            self.assertEqual(self.get(path).status, 401, path)
            self.assertEqual(self.get(path, {"Authorization": f"Basic {wrong}"}).status, 401, path)
            self.assertEqual(self.get(path, {"Authorization": f"Basic {token}"}).status, 200, path)
        self.assertEqual(self.get("/static/missing.css").status, 401)


class MountTests(unittest.TestCase):
    def test_hostile_text_round_trips_and_cannot_end_the_element(self):
        body = f"<section>{mount('preview', HOSTILE, 'tok')}</section>"
        envelope = mounted_view(body)
        self.assertEqual(envelope, {"screen": "preview", "view": HOSTILE, "csrf": "tok"})
        raw = page_data_json("preview", HOSTILE, "tok")
        for character in ("<", ">", "&", "\u2028", "\u2029"):
            self.assertNotIn(character, raw)

    def test_the_document_leaves_the_envelope_alone(self):
        page = _html("Conversation", mount("preview", HOSTILE, "tok"), "/runs/x").decode()
        self.assertEqual(mounted_view(page), {"screen": "preview", "view": HOSTILE, "csrf": "tok"})
        self.assertNotIn('name="_csrf"', page)
        parser = _PageData()
        parser.feed(page)
        self.assertEqual(parser.scripts, 3)  # envelope, bundle, shell data

    def test_token_is_outside_the_view_model(self):
        envelope = json.loads(page_data_json("preview", {"title": "x"}, "tok"))
        self.assertEqual(set(envelope), {"screen", "view", "csrf"})
        self.assertEqual(envelope["view"], {"title": "x"})

    def test_mount_links_the_versioned_bundle(self):
        self.assertIn(f'<script type="module" src="{static_url("operator/operator.js")}"></script>',
                      mount("preview", {}, "tok"))


if __name__ == "__main__":
    unittest.main()
