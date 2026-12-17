"""Regression test for ternguard/chat/app.py:build_restricted_store.

The live chat server (``ternguard.chat.app.main``) previously never wired a
``restricted_store`` into ``ChatSessionManager`` at all, unlike the reference
demo (``examples/study_chatbot.py``) -- so every suppressed draft on the live
chat server was silently discarded rather than retained for incident review,
even when an operator had provisioned ``TERNGUARD_RESTRICTED_STORE_KEY``.

Also covers the auto-generated-key path: when no explicit
``TERNGUARD_RESTRICTED_STORE_KEY`` is set but a ``settings_store`` is passed,
a key is generated once and persisted there (via
``ternguard.restricted_store.get_or_create_key``) so operators don't have to
provision the env var by hand.
"""

import sys
import unittest
from unittest.mock import MagicMock, patch

from ternguard.chat.app import build_restricted_store


class BuildRestrictedStoreTest(unittest.TestCase):
    def test_returns_none_when_key_env_var_is_unset_and_no_settings_store(self) -> None:
        self.assertIsNone(build_restricted_store(90, env={}))

    def test_returns_none_when_security_extra_missing(self) -> None:
        cases = [
            ("env key", {"env": {"TERNGUARD_RESTRICTED_STORE_KEY": "k"}}),
            ("settings store", {"env": {}, "settings_store": MagicMock()}),
        ]
        for name, kwargs in cases:
            with self.subTest(name):
                with patch.dict(sys.modules, {"ternguard.restricted_store": None}):
                    store = build_restricted_store(90, **kwargs)
                self.assertIsNone(store)

    def test_builds_a_restricted_event_store_when_key_is_set(self) -> None:
        cases = [
            ("explicit path", 42, {"TERNGUARD_RESTRICTED_STORE_PATH": "./logs/test-restricted.sqlite3"},
             "./logs/test-restricted.sqlite3"),
            ("default path", 90, {}, "./logs/chat-restricted.sqlite3"),
        ]
        for name, retention, extra_env, path in cases:
            with self.subTest(name):
                fake_store = MagicMock()
                fake_cls = MagicMock(return_value=fake_store)
                with patch("ternguard.restricted_store.RestrictedEventStore", fake_cls):
                    store = build_restricted_store(
                        retention, env={"TERNGUARD_RESTRICTED_STORE_KEY": "k", **extra_env}
                    )
                self.assertIs(store, fake_store)
                fake_cls.assert_called_once_with(path, encryption_key="k", retention_days=retention)

    def test_uses_settings_store_key_when_env_key_is_absent(self) -> None:
        settings_store = MagicMock()
        with patch("ternguard.restricted_store.get_or_create_key", return_value="k") as get_key, patch(
            "ternguard.restricted_store.RestrictedEventStore"
        ) as store_cls:
            store = build_restricted_store(90, env={}, settings_store=settings_store)
        get_key.assert_called_once_with(settings_store)
        store_cls.assert_called_once_with(
            "./logs/chat-restricted.sqlite3", encryption_key="k", retention_days=90
        )
        self.assertIs(store, store_cls.return_value)

    def test_explicit_env_key_wins_over_settings_store(self) -> None:
        fake_cls = MagicMock(return_value=MagicMock())
        fake_settings_store = MagicMock()
        with patch("ternguard.restricted_store.RestrictedEventStore", fake_cls), patch(
            "ternguard.restricted_store.get_or_create_key"
        ) as fake_get_or_create_key:
            build_restricted_store(
                90, env={"TERNGUARD_RESTRICTED_STORE_KEY": "explicit"}, settings_store=fake_settings_store
            )
        fake_get_or_create_key.assert_not_called()
        fake_cls.assert_called_once_with(
            "./logs/chat-restricted.sqlite3", encryption_key="explicit", retention_days=90
        )


if __name__ == "__main__":
    unittest.main()
