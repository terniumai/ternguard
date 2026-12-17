"""A blank TERNGUARD_EVALUATION_STORE, as a copied .env template leaves it, uses the default path."""

import os
import unittest
from unittest import mock

from ternguard import app as app_module
from ternguard.chat import app as chat_module
from ternguard.replay.store import DEFAULT_EVALUATION_STORE


class _Stop(Exception):
    pass


class BlankStoreSettingTests(unittest.TestCase):
    def test_dashboard_uses_the_default_store(self):
        seen = {}

        def build(**kwargs):
            seen.update(kwargs)
            raise _Stop

        environment = {"TERNGUARD_EVALUATION_STORE": "", "TERNGUARD_SETTINGS_STORE": ""}
        with mock.patch.object(app_module, "SafetyApp", build), \
                mock.patch.object(app_module, "_load_dotenv", lambda: None), \
                mock.patch.dict(os.environ, environment, clear=True), \
                mock.patch("sys.argv", ["ternguard-app"]), self.assertRaises(_Stop):
            app_module.main()
        self.assertEqual(seen["store_path"], DEFAULT_EVALUATION_STORE)

    def test_chat_app_uses_the_default_store(self):
        seen = []

        def settings(path):
            seen.append(path)
            raise _Stop

        environment = {"TERNGUARD_EVALUATION_STORE": "", "OPENROUTER_API_KEY": "synthetic", "ANTHROPIC_API_KEY": "synthetic"}
        with mock.patch("ternguard.settings_store.SettingsStore", settings), \
                mock.patch("ternguard._dotenv.load_dotenv", lambda path: None), \
                mock.patch("importlib.util.find_spec", lambda name: object()), \
                mock.patch.dict(os.environ, environment, clear=True), \
                mock.patch("sys.argv", ["ternguard-chat"]), self.assertRaises(_Stop):
            chat_module.main()
        self.assertEqual(seen, [DEFAULT_EVALUATION_STORE])


if __name__ == "__main__":
    unittest.main()
