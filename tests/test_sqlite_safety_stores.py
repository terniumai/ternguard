import asyncio
import tempfile
import unittest
from pathlib import Path

from ternguard import AuditEvent, SQLiteEventStore
from ternguard.layer3 import SqliteSessionHistoryProvider
from ternguard.models import ConversationTurn


class SqliteSessionHistoryProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_order_limit_before_and_exclusions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            provider = SqliteSessionHistoryProvider(Path(temp_dir) / "history.sqlite3")
            for index in range(4):
                provider.save_session(
                    "u1",
                    f"s{index}",
                    [ConversationTurn("user", str(index), f"2026-01-0{index + 1}T10:00:00+00:00")],
                    started_at=f"2026-01-0{index + 1}T10:00:00+00:00",
                )

            sessions = await provider.get_user_sessions("u1", limit=2, exclude_session_ids={"s3"})
            before = await provider.get_user_sessions(
                "u1", limit=3, before="2026-01-04T00:00:00+00:00"
            )

        self.assertEqual([session.session_id for session in sessions], ["s1", "s2"])
        self.assertEqual([session.session_id for session in before], ["s0", "s1", "s2"])

    async def test_concurrent_appends_do_not_lose_turns(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            provider = SqliteSessionHistoryProvider(Path(temp_dir) / "history.sqlite3")
            await asyncio.gather(*[
                asyncio.to_thread(
                    provider.append_turn,
                    "u1",
                    ConversationTurn("user", f"turn-{index}"),
                    session_id="s1",
                    timestamp=f"2026-01-01T10:00:{index:02d}+00:00",
                )
                for index in range(10)
            ])
            sessions = await provider.get_user_sessions("u1", limit=1)

        self.assertEqual(len(sessions), 1)
        self.assertEqual(len(sessions[0].turns), 10)
        self.assertEqual({turn.content for turn in sessions[0].turns}, {f"turn-{i}" for i in range(10)})

    async def test_idle_timeout_closes_and_rotates_session(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            provider = SqliteSessionHistoryProvider(Path(temp_dir) / "history.sqlite3", close_after=60)
            first_id = provider.append_turn(
                "u1", ConversationTurn("user", "first"), session_id="requested",
                timestamp="2026-01-01T10:00:00+00:00",
            )
            second_id = provider.append_turn(
                "u1", ConversationTurn("user", "later"), session_id="requested",
                timestamp="2026-01-01T10:02:00+00:00",
            )
            sessions = await provider.get_user_sessions("u1", limit=3)

        self.assertEqual(first_id, "requested")
        self.assertNotEqual(second_id, first_id)
        self.assertEqual(len(sessions), 2)


class SQLiteEventStoreTests(unittest.TestCase):
    def test_indexed_filters_and_pagination(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = SQLiteEventStore(Path(temp_dir) / "audit.sqlite3")
            for index in range(5):
                store.append(AuditEvent(
                    timestamp=f"2026-01-01T10:00:0{index}+00:00",
                    layer="L2" if index % 2 else "L1",
                    user_id="u1",
                    session_id="s1",
                    turn_number=index + 1,
                    decision="PASS",
                    metadata={"index": index},
                ))

            page = store.query(user_id="u1", session_id="s1", limit=2, offset=1)
            l2 = store.query(user_id="u1", layer="L2")

        self.assertEqual([event.metadata["index"] for event in page], [1, 2])
        self.assertEqual([event.metadata["index"] for event in l2], [1, 3])


if __name__ == "__main__":
    unittest.main()
