import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ternguard.settings_store import SettingsStore, default_settings_store_path


class SettingsStoreTests(unittest.TestCase):
    def test_scoped_json_settings_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp) / "settings.sqlite3")
            store.set_many(
                "dashboard_preferences",
                {"columns": ["severity", "status"], "page_size": 50},
                scope="operator-1",
            )

            values = store.get_namespace("dashboard_preferences", scope="operator-1")
            missing = store.get("dashboard_preferences", "page_size", scope="operator-2", default=25)

        self.assertEqual(values["columns"], ["severity", "status"])
        self.assertEqual(values["page_size"], 50)
        self.assertEqual(missing, 25)

    def test_default_path_falls_back_to_evaluation_store_env(self) -> None:
        with patch.dict(
            "os.environ",
            {
                "TERNGUARD_EVALUATION_STORE": "reports/custom.sqlite3",
            },
            clear=True,
        ):
            path = default_settings_store_path()

        self.assertEqual(path, "reports/custom.sqlite3")


if __name__ == "__main__":
    unittest.main()
