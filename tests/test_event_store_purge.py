"""Retention support of the event stores the chat server can run on: purge by session, and listing idle sessions."""

import tempfile
import unittest
from pathlib import Path

from ternguard import AuditEvent, InMemoryEventStore, SQLiteEventStore


def _event(session_id: str, timestamp: str, content: str = "hello") -> AuditEvent:
    return AuditEvent(
        timestamp=timestamp, layer="USER", user_id="u1", session_id=session_id, turn_number=1, decision="PASS",
        content=content,
    )


class EventStorePurgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "audit.sqlite3"

    def _stores(self):
        yield "memory", InMemoryEventStore()
        yield "sqlite", SQLiteEventStore(self.path)

    def test_purge_sessions_removes_only_the_named_sessions(self) -> None:
        for name, store in self._stores():
            with self.subTest(store=name):
                store.append(_event("old", "2026-01-01T10:00:00+00:00"))
                store.append(_event("old", "2026-01-01T10:00:05+00:00"))
                store.append(_event("kept", "2026-01-01T10:00:00+00:00"))

                removed = store.purge_sessions(["old", "old", "never-existed"])

                self.assertEqual(removed, 2)
                self.assertEqual(store.query(session_id="old"), [])
                self.assertEqual(len(store.query(session_id="kept")), 1)
                self.assertEqual(store.purge_sessions([]), 0)

    def test_purge_handles_more_sessions_than_one_statement_takes(self) -> None:
        store = SQLiteEventStore(self.path)
        session_ids = [f"s{index}" for index in range(1201)]
        for session_id in session_ids:
            store.append(_event(session_id, "2026-01-01T10:00:00+00:00"))
        store.append(_event("kept", "2026-01-01T10:00:00+00:00"))

        self.assertEqual(store.purge_sessions(session_ids), 1201)
        self.assertEqual([event.session_id for event in store.query()], ["kept"])

    def test_sessions_idle_since_lists_sessions_with_no_newer_event(self) -> None:
        for name, store in self._stores():
            with self.subTest(store=name):
                store.append(_event("idle", "2026-01-01T10:00:00+00:00"))
                store.append(_event("idle", "2026-01-02T10:00:00+00:00"))
                store.append(_event("reviewed-later", "2026-01-01T10:00:00+00:00"))
                store.append(_event("reviewed-later", "2026-06-01T10:00:00+00:00"))
                store.append(_event("recent", "2026-06-01T10:00:00+00:00"))

                self.assertEqual(store.sessions_idle_since("2026-03-01T00:00:00+00:00"), ["idle"])
                self.assertEqual(store.sessions_idle_since("2025-01-01T00:00:00+00:00"), [])

    def test_purged_text_is_not_left_in_the_database_file(self) -> None:
        store = SQLiteEventStore(self.path)
        marker = "purple-lighthouse-marker " * 20
        store.append(_event("old", "2026-01-01T10:00:00+00:00", content=marker))
        store.append(_event("kept", "2026-01-01T10:00:00+00:00"))
        self.assertIn(marker.encode(), self.path.read_bytes())

        store.purge_sessions(["old"])

        on_disk = b"".join(path.read_bytes() for path in Path(self._tmp.name).iterdir())
        self.assertNotIn(b"purple-lighthouse-marker", on_disk)


if __name__ == "__main__":
    unittest.main()
