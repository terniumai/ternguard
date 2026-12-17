"""Operator app: the Configuration page's provider health panel and its POST route."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from ternguard import provider_health as ph
from ternguard.app import SafetyApp
from tests.http_server import HttpTestServer
from tests.test_provider_errors import OPENROUTER_402, status_error

KEY = "sk-or-v1-sentinel-secret-must-not-leak-0123456789"


def failing_openrouter(environ):
    raise status_error(402, OPENROUTER_402)


class ProviderHealthPageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = SafetyApp(store_path=Path(tmp.name) / "ui.sqlite3", config_path=None)
        env = mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": KEY}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "TOGETHER_API_KEY", "GEMINI_API_KEY", "XAI_API_KEY"):
            os.environ.pop(name, None)
        checks = tuple(ph.ProviderCheck(c.id, c.label, c.components, c.model, c.credential_envs, c.package,
                                        failing_openrouter if c.id == "openrouter" else c.probe)
                       for c in ph.CHECKS)
        patcher = mock.patch.object(ph, "CHECKS", checks)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_before_any_check_the_panel_shows_configuration_only(self):
        panel = self.app.configuration_view({})["health"]
        rows = {row["provider"]: row for row in panel["rows"]}
        self.assertEqual((rows["openrouter"]["status"]["label"], rows["openrouter"]["notes"]),
                         ("Not tested", ["Configured; live check not run."]))
        self.assertEqual(rows["anthropic"]["status"]["label"], "Not tested")
        self.assertIn("Set ANTHROPIC_API_KEY", rows["anthropic"]["notes"][0])
        self.assertEqual((panel["action"], panel["message"]), ("/configuration/provider-health", None))

    def test_a_failed_check_shows_on_configuration_without_the_key(self):
        self.app.check_provider_health()

        panel = self.app.configuration_view({"health": ["1"]})["health"]
        html = json.dumps(panel)
        self.assertEqual(panel["message"], "Provider health checked.")
        row = panel["rows"][0]
        self.assertEqual((row["label"], row["model"], row["status"]["label"], row["problem"]),
                         ("OpenRouter", "meta-llama/llama-guard-4-12b", "Unavailable", "Billing · HTTP 402"))
        self.assertTrue(row["used_by"].startswith("L1 guard"))
        self.assertIsNotNone(row["checked_at"])
        self.assertTrue(row["notes"][0].startswith("Provider said: Insufficient credits"))
        self.assertNotIn(KEY, html)

    def test_the_post_route_needs_csrf_and_redirects_to_the_panel(self):
        handler = self.app.handler_class()
        handler.log_message = lambda *args, **kwargs: None
        server = HttpTestServer(handler)
        self.addCleanup(server.close)

        def post(csrf):
            data = {"_csrf": self.app.csrf_token} if csrf else {}
            headers = {"Content-Type": "application/x-www-form-urlencoded",
                       **({"Cookie": f"ternguard_csrf={self.app.csrf_token}"} if csrf else {})}
            connection = server.connection()
            try:
                connection.request("POST", "/configuration/provider-health", body=urlencode(data).encode(),
                                   headers=headers)
                response = connection.getresponse()
                response.read()
                return response.status, response.getheader("Location")
            finally:
                connection.close()

        status, _ = post(csrf=False)
        self.assertGreaterEqual(status, 400)
        self.assertEqual(ph.load_results(self.app.settings_store), {})
        self.assertEqual(post(csrf=True), (303, "/configuration?health=1#provider-health"))
        self.assertEqual(ph.load_results(self.app.settings_store)["openrouter"]["category"], "billing")


if __name__ == "__main__":
    unittest.main()
