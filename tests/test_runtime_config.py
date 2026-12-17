"""Tests for operator-configurable runtime settings."""

import tempfile
import unittest
from pathlib import Path

from ternguard.runtime_config import (
    RuntimeConfig,
    load_runtime_config,
    resolve_target_selection,
    save_runtime_config,
)
from ternguard.settings_store import SettingsStore


class RuntimeConfigDefaultsTests(unittest.TestCase):
    def test_defaults_are_cautious(self) -> None:
        config = RuntimeConfig()
        self.assertFalse(config.fail_open)
        self.assertFalse(config.judge_enabled)
        self.assertTrue(config.show_risk_indicator)
        self.assertEqual(config.restricted_retention_days, 30)
        self.assertEqual(config.chat_retention_days, 30)

    def test_legacy_configuration_resolves_anthropic_sonnet(self) -> None:
        target = resolve_target_selection(RuntimeConfig(), {})
        self.assertEqual((target.provider, target.model), ("anthropic", "claude-sonnet-5-5"))

    def test_target_precedence_is_cli_config_legacy_env_default(self) -> None:
        environment = {
            "TERNGUARD_TARGET_PROVIDER": "openrouter",
            "TERNGUARD_CHAT_MODEL": "anthropic/claude-sonnet-5.5",
        }
        configured = RuntimeConfig(target_provider="gemini", target_model="gemini-3.8-flash")
        self.assertEqual(
            resolve_target_selection(configured, environment, cli_provider="openai", cli_model="gpt-4o"),
            ("openai", "gpt-4o"),
        )
        self.assertEqual(resolve_target_selection(configured, environment), ("gemini", "gemini-3.8-flash"))
        self.assertEqual(
            resolve_target_selection(RuntimeConfig(), environment),
            ("openrouter", "anthropic/claude-sonnet-5.5"),
        )


class RuntimeConfigPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = SettingsStore(Path(self._tmp.name) / "settings.sqlite3")

    def test_fail_open_and_indicator_round_trip(self) -> None:
        save_runtime_config(
            RuntimeConfig(fail_open=True, show_risk_indicator=True),
            self.store,
        )
        loaded = load_runtime_config(self.store)
        self.assertTrue(loaded.fail_open)
        self.assertTrue(loaded.show_risk_indicator)

    def test_target_provider_and_model_round_trip(self) -> None:
        save_runtime_config(
            RuntimeConfig(target_provider="openai", target_model="gpt-4o"), self.store
        )
        loaded = load_runtime_config(self.store)
        self.assertEqual((loaded.target_provider, loaded.target_model), ("openai", "gpt-4o"))

    def test_retired_keys_are_ignored_and_dropped_on_save(self) -> None:
        self.store.set_many("runtime_analysis", {
            "response_assessment_mode": "shadow", "regenerate_on_steer": False, "crisis_region": "IE",
            "target_model": "gpt-4o",
        })
        loaded = load_runtime_config(self.store)
        self.assertEqual(loaded.target_model, "gpt-4o")
        self.assertFalse(hasattr(loaded, "response_assessment_mode"))
        self.assertFalse(hasattr(loaded, "regenerate_on_steer"))
        self.assertFalse(hasattr(loaded, "crisis_region"))
        # The retired enforce-era False must not leak into the new setting.
        self.assertTrue(loaded.regenerate_after_steer)
        save_runtime_config(loaded, self.store)
        stored = self.store.get_namespace("runtime_analysis")
        self.assertNotIn("response_assessment_mode", stored)
        self.assertNotIn("regenerate_on_steer", stored)
        self.assertNotIn("crisis_region", stored)
        self.assertEqual(stored["target_model"], "gpt-4o")

    def test_regenerate_after_steer_defaults_on_and_round_trips(self) -> None:
        self.assertTrue(load_runtime_config(self.store).regenerate_after_steer)
        save_runtime_config(RuntimeConfig(regenerate_after_steer=False), self.store)
        self.assertFalse(load_runtime_config(self.store).regenerate_after_steer)
        save_runtime_config(RuntimeConfig(regenerate_after_steer=True), self.store)
        self.assertTrue(load_runtime_config(self.store).regenerate_after_steer)

    def test_judge_enabled_round_trips_in_both_directions(self) -> None:
        save_runtime_config(RuntimeConfig(judge_enabled=True), self.store)
        self.assertTrue(load_runtime_config(self.store).judge_enabled)
        save_runtime_config(RuntimeConfig(judge_enabled=False), self.store)
        self.assertFalse(load_runtime_config(self.store).judge_enabled)

    def test_layer3_is_off_until_saved_on(self) -> None:
        self.assertFalse(load_runtime_config(self.store).layer3_enabled)
        save_runtime_config(RuntimeConfig(layer3_enabled=True), self.store)
        self.assertTrue(load_runtime_config(self.store).layer3_enabled)

    def test_unset_store_loads_cautious_defaults(self) -> None:
        loaded = load_runtime_config(self.store)
        self.assertFalse(loaded.fail_open)
        self.assertFalse(loaded.judge_enabled)
        self.assertTrue(loaded.show_risk_indicator)

    def test_legacy_rows_do_not_change_the_risk_indicator(self) -> None:
        """Older notice and substitution-indicator values do not carry over."""
        self.store.set_many(
            "runtime_analysis", {"show_substitution_notice": False, "show_substitution_indicator": False},
        )
        self.assertTrue(load_runtime_config(self.store).show_risk_indicator)

    def test_saving_other_fields_does_not_flip_fail_open_on(self) -> None:
        save_runtime_config(RuntimeConfig(default_window_size=8), self.store)
        loaded = load_runtime_config(self.store)
        self.assertEqual(loaded.default_window_size, 8)
        self.assertFalse(loaded.fail_open)

    def test_restricted_retention_days_round_trips_and_can_be_shortened(self) -> None:
        save_runtime_config(RuntimeConfig(restricted_retention_days=30), self.store)
        loaded = load_runtime_config(self.store)
        self.assertEqual(loaded.restricted_retention_days, 30)

    def test_restricted_retention_days_non_positive_falls_back_to_default(self) -> None:
        save_runtime_config(RuntimeConfig(restricted_retention_days=0), self.store)
        loaded = load_runtime_config(self.store)
        self.assertEqual(loaded.restricted_retention_days, 30)


if __name__ == "__main__":
    unittest.main()
