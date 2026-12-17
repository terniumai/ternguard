"""Saving through the React Configuration form stores exactly what the legacy form stored.

``fixtures/configuration_form/legacy_saves.json`` was written before the cutover by filling in the legacy HTML form
as a browser would and posting it: per case, the settings it started from, its field names in order, their starting
values, the operator's edits, what was posted, the redirect and the stored ``runtime_analysis`` settings.

``layer3_enabled`` (first added as ``chat_review_on_end``) came after that capture. The fixture lists it where the
form has it, unchecked, which is what the legacy saves would have stored for a setting that is off by default.
``crisis_region`` and the two ``evaluation_flag_*`` settings were removed after that capture, so the fixture no longer
lists them.
"""

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from ternguard.runtime_config import RuntimeConfig, save_runtime_config
from tests import operator_view_fixtures as fx
from tests.http_server import HttpTestServer

LEGACY = json.loads(
    (Path(__file__).parent / "fixtures" / "configuration_form" / "legacy_saves.json").read_text("utf-8"))


def submitted(view, edits):
    """What the browser posts, in document order: unchecked boxes are left out, a checked one sends its "1"."""
    posted = [("_csrf", fx.CSRF)] + [(item["name"], item["value"]) for item in view["form"]["hidden"]]
    for field in view["form"]["fields"]:
        edit = edits.get(field["name"])
        if field["kind"] == "checkbox":
            if field["value"] == "1" if edit is None else edit:
                posted.append((field["name"], "1"))
        else:
            posted.append((field["name"], field["value"] if edit is None else edit))
    return posted


class LegacyEquivalenceTests(unittest.TestCase):
    def save(self, case):
        with tempfile.TemporaryDirectory() as tmp:
            app = fx.make_app(Path(tmp), restricted=False)
            if case["seed"]:
                save_runtime_config(RuntimeConfig(**case["seed"]), app.settings_store)
            handler = app.handler_class()
            handler.log_message = lambda *args, **kwargs: None
            server = HttpTestServer(handler)
            self.addCleanup(server.close)
            connection = server.connection()
            connection.request("GET", "/configuration", headers={"Accept": "application/json"})
            response = connection.getresponse()
            view = json.loads(response.read())
            connection.close()
            self.assertEqual(response.status, 200)
            posted = submitted(view, case["edits"])
            connection = server.connection()
            connection.request("POST", "/configuration/save", body=urlencode(posted), headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": f"ternguard_csrf={fx.CSRF}",
            })
            response = connection.getresponse()
            response.read()
            connection.close()
            stored = app.settings_store.get_namespace("runtime_analysis")
        return view, posted, response, stored

    def test_every_legacy_save_posts_and_stores_the_same(self):
        self.assertEqual(sorted(LEGACY), ["defaults", "edited", "stored"])
        for name, case in LEGACY.items():
            with self.subTest(case=name):
                view, posted, response, stored = self.save(case)
                fields = ["_csrf", *(field["name"] for field in view["form"]["fields"])]
                self.assertEqual(fields, case["fields"])
                starting = {field["name"]: field["value"] == "1" if field["kind"] == "checkbox" else field["value"]
                            for field in view["form"]["fields"]}
                self.assertEqual({"_csrf": fx.CSRF, **starting}, case["defaults"])
                self.assertEqual(posted, [tuple(pair) for pair in case["posted"]])
                self.assertEqual((response.status, response.getheader("Location")), (303, case["redirect"]))
                self.assertEqual(stored, case["stored"])

    def test_the_sections_hold_every_field_once_in_form_order(self):
        view, *_ = self.save(LEGACY["defaults"])
        names = [field["name"] for field in view["form"]["fields"]]
        self.assertEqual([name for section in view["sections"] for name in section["fields"]], names)


if __name__ == "__main__":
    unittest.main()
