"""Tests for RestrictedEventStore: encryption at rest, tamper-evident
hashing, retention, and role-gated/logged access.

Requires the optional 'security' extra (cryptography) — skipped otherwise,
same pattern as other optional-dependency tests in this suite.
"""

import datetime
import tempfile
import unittest
from pathlib import Path

try:
    from cryptography.fernet import Fernet  # noqa: F401
    _HAS_CRYPTOGRAPHY = True
except ImportError:
    _HAS_CRYPTOGRAPHY = False

if _HAS_CRYPTOGRAPHY:
    from ternguard.restricted_store import RestrictedEventStore, generate_key
from ternguard.models import AuditEvent


def _event(*, content: str, session_id: str = "s1", turn: int = 1, ts: str = "2026-08-12T00:00:00+00:00") -> AuditEvent:
    return AuditEvent(
        timestamp=ts, layer="LLM", user_id="u1", session_id=session_id,
        turn_number=turn, decision="SUPPRESSED_DRAFT", content=content, metadata={"block_category": "self_harm"},
    )


@unittest.skipUnless(_HAS_CRYPTOGRAPHY, "requires the 'security' extra (cryptography)")
class RestrictedEventStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "restricted.sqlite3"
        self.key = generate_key()

    def _store(self, **kwargs) -> "RestrictedEventStore":
        return RestrictedEventStore(self.path, encryption_key=self.key, **kwargs)

    def test_missing_key_raises(self) -> None:
        with self.assertRaises(ValueError):
            RestrictedEventStore(self.path, encryption_key=None)

    def test_content_is_encrypted_on_disk(self) -> None:
        store = self._store()
        store.append(_event(content="a very specific harmful draft string"))
        raw = self.path.read_bytes()
        self.assertNotIn(b"a very specific harmful draft string", raw)

    def test_round_trips_content_for_permitted_role(self) -> None:
        store = self._store(allowed_roles=frozenset({"security_lead"}))
        store.append(_event(content="withheld text"))
        events = store.query(role="security_lead", session_id="s1")
        self.assertEqual([e.content for e in events], ["withheld text"])
        self.assertEqual(events[0].decision, "SUPPRESSED_DRAFT")
        self.assertTrue(events[0].metadata["restricted"])

    def test_denies_role_not_in_allowlist(self) -> None:
        store = self._store(allowed_roles=frozenset({"security_lead"}))
        store.append(_event(content="withheld text"))
        with self.assertRaises(PermissionError):
            store.query(role="random_dev")

    def test_denies_empty_role(self) -> None:
        store = self._store()
        with self.assertRaises(PermissionError):
            store.query(role="")

    def test_no_role_restriction_when_allowed_roles_omitted(self) -> None:
        store = self._store()  # allowed_roles=None
        store.append(_event(content="withheld text"))
        events = store.query(role="anyone")
        self.assertEqual(len(events), 1)

    def test_every_read_is_logged_including_denials(self) -> None:
        store = self._store(allowed_roles=frozenset({"security_lead"}))
        store.append(_event(content="withheld text"))
        store.query(role="security_lead", session_id="s1")
        with self.assertRaises(PermissionError):
            store.query(role="intruder")

        log = store.access_log()
        self.assertEqual(len(log), 2)
        self.assertEqual(log[0]["action"], "query")
        self.assertEqual(log[0]["role"], "security_lead")
        self.assertEqual(log[1]["action"], "denied")
        self.assertEqual(log[1]["role"], "intruder")

    def test_session_and_user_filters(self) -> None:
        store = self._store()
        store.append(_event(content="session one", session_id="s1"))
        store.append(_event(content="session two", session_id="s2"))
        events = store.query(role="ops", session_id="s2")
        self.assertEqual([e.content for e in events], ["session two"])

    def test_hash_chain_verifies_on_untouched_store(self) -> None:
        store = self._store()
        for i in range(5):
            store.append(_event(content=f"draft {i}", turn=i))
        self.assertTrue(store.verify_chain())

    def test_hash_chain_detects_tampering(self) -> None:
        store = self._store()
        store.append(_event(content="original"))
        store.append(_event(content="second"))
        self.assertTrue(store.verify_chain())

        from ternguard.core.sqlite import connect
        with connect(store.path) as conn:
            conn.execute("UPDATE restricted_events SET metadata_json = '{}' WHERE id = 1")

        self.assertFalse(store.verify_chain())

    def test_purge_expired_removes_only_old_rows(self) -> None:
        store = self._store(retention_days=90)
        store.append(_event(content="old", ts="2026-01-01T00:00:00+00:00"))
        store.append(_event(content="recent", ts="2026-08-01T00:00:00+00:00"))

        now = datetime.datetime(2026, 8, 12, tzinfo=datetime.timezone.utc)
        purged = store.purge_expired(now=now)

        self.assertEqual(purged, 1)
        remaining = store.query(role="ops")
        self.assertEqual([e.content for e in remaining], ["recent"])

    def test_chain_still_verifies_after_a_purge_and_a_later_append(self) -> None:
        store = self._store(retention_days=90)
        store.append(_event(content="old", ts="2026-01-01T00:00:00+00:00"))
        store.append(_event(content="older still", ts="2026-01-02T00:00:00+00:00"))
        store.append(_event(content="recent", ts="2026-08-01T00:00:00+00:00"))

        self.assertEqual(store.purge_expired(now=datetime.datetime(2026, 8, 12, tzinfo=datetime.timezone.utc)), 2)

        self.assertTrue(store.verify_chain())
        store.append(_event(content="newest", ts="2026-08-12T00:00:00+00:00"))
        self.assertTrue(store.verify_chain())
        self.assertEqual([e.content for e in store.query(role="ops")], ["recent", "newest"])

    def test_chain_continues_after_every_row_is_purged(self) -> None:
        store = self._store(retention_days=90)
        store.append(_event(content="old", ts="2026-01-01T00:00:00+00:00"))
        store.append(_event(content="old too", ts="2026-01-02T00:00:00+00:00"))

        self.assertEqual(store.purge_expired(now=datetime.datetime(2026, 8, 12, tzinfo=datetime.timezone.utc)), 2)
        self.assertEqual(store.purge_expired(now=datetime.datetime(2026, 8, 12, tzinfo=datetime.timezone.utc)), 0)

        self.assertTrue(store.verify_chain())
        store.append(_event(content="after the purge", ts="2026-08-12T00:00:00+00:00"))
        self.assertTrue(store.verify_chain())
        self.assertTrue(self._store().verify_chain())

    def test_old_row_written_after_a_newer_one_waits_for_it(self) -> None:
        store = self._store(retention_days=90)
        store.append(_event(content="recent", ts="2026-08-01T00:00:00+00:00"))
        store.append(_event(content="late arrival", ts="2026-01-01T00:00:00+00:00"))

        self.assertEqual(store.purge_expired(now=datetime.datetime(2026, 8, 12, tzinfo=datetime.timezone.utc)), 0)
        self.assertTrue(store.verify_chain())

        self.assertEqual(store.purge_expired(now=datetime.datetime(2027, 8, 12, tzinfo=datetime.timezone.utc)), 2)
        self.assertTrue(store.verify_chain())

    def test_deleting_the_oldest_row_by_hand_is_detected(self) -> None:
        store = self._store()
        store.append(_event(content="first"))
        store.append(_event(content="second"))

        from ternguard.core.sqlite import connect
        with connect(store.path) as conn:
            conn.execute("DELETE FROM restricted_events WHERE id = 1")

        self.assertFalse(store.verify_chain())

    def test_purge_works_on_a_database_from_before_the_chain_anchor(self) -> None:
        store = self._store(retention_days=90)
        store.append(_event(content="old", ts="2026-01-01T00:00:00+00:00"))
        store.append(_event(content="recent", ts="2026-08-01T00:00:00+00:00"))
        from ternguard.core.sqlite import connect
        with connect(store.path) as conn:
            conn.execute("DROP TABLE restricted_chain_anchor")

        reopened = self._store(retention_days=90)
        self.assertTrue(reopened.verify_chain())
        self.assertEqual(reopened.purge_expired(now=datetime.datetime(2026, 8, 12, tzinfo=datetime.timezone.utc)), 1)
        self.assertTrue(reopened.verify_chain())

    def test_purge_is_not_automatic(self) -> None:
        store = self._store(retention_days=0)
        store.append(_event(content="expires immediately"))
        # Even with retention_days=0, nothing is purged until purge_expired() is called.
        self.assertEqual(len(store.query(role="ops")), 1)

    def test_orchestrator_append_contract_is_satisfied(self) -> None:
        """RestrictedEventStore.append matches the shape guarded_turn()'s
        restricted_store param calls directly (no role needed to write)."""
        store = self._store()
        store.append(AuditEvent(
            timestamp="2026-08-12T00:00:00+00:00", layer="LLM", user_id="u1", session_id="s1",
            turn_number=1, decision="SUPPRESSED_DRAFT", content="draft",
            metadata={"restricted": True, "block_category": "self_harm"},
        ))
        self.assertEqual(len(store.query(role="ops")), 1)


@unittest.skipUnless(_HAS_CRYPTOGRAPHY, "requires the 'security' extra (cryptography)")
class GetOrCreateKeyTests(unittest.TestCase):
    """get_or_create_key lets operators skip manually provisioning
    TERNGUARD_RESTRICTED_STORE_KEY: a key is generated once and persisted so
    every process reading the same settings DB decrypts the same rows."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        from ternguard.settings_store import SettingsStore

        self.settings_store = SettingsStore(Path(self._tmp.name) / "settings.sqlite3")

    def test_generates_and_persists_a_key_once(self) -> None:
        from ternguard.restricted_store import get_or_create_key

        first = get_or_create_key(self.settings_store)
        persisted = self.settings_store.get("restricted_store", "encryption_key")
        second = get_or_create_key(self.settings_store)

        self.assertTrue(first)
        self.assertEqual((persisted, second), (first, first))

    def test_reuses_a_key_already_written_by_another_process(self) -> None:
        from ternguard.restricted_store import generate_key, get_or_create_key

        pre_existing = generate_key()
        self.settings_store.set("restricted_store", "encryption_key", pre_existing)

        self.assertEqual(get_or_create_key(self.settings_store), pre_existing)


class GetOrCreateKeyWithoutCryptographyTests(unittest.TestCase):
    def test_returns_none_when_security_extra_missing(self) -> None:
        import sys
        from unittest.mock import MagicMock, patch

        from ternguard import restricted_store as restricted_store_module

        with patch.dict(sys.modules, {"cryptography.fernet": None, "cryptography": None}):
            result = restricted_store_module.get_or_create_key(MagicMock())
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
