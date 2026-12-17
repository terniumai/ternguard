import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ternguard.chat import (
    ChatSession,
    ChatSessionFilter,
    ChatSessionStatus,
    ChatSessionStore,
    ChatTurn,
    TurnOutcome,
)
from tests.portability import open_sqlite


def _session(session_id: str = "sess-1", user_id: str = "user-1", **overrides) -> ChatSession:
    defaults = dict(
        session_id=session_id,
        user_id=user_id,
        status=ChatSessionStatus.ACTIVE.value,
        started_at="2026-08-28T10:00:00+00:00",
        updated_at="2026-08-28T10:00:00+00:00",
        policy_name="ternguard_l1_k8",
        session_context={"user_context": {}, "active_concerns": [], "prior_flags": []},
    )
    defaults.update(overrides)
    return ChatSession(**defaults)


def _turn(session_id: str = "sess-1", turn_number: int = 1, **overrides) -> ChatTurn:
    defaults = dict(
        session_id=session_id,
        turn_number=turn_number,
        outcome=TurnOutcome.ALLOWED.value,
        l1_user_status="SUCCESS",
        created_at="2026-08-28T10:00:01+00:00",
    )
    defaults.update(overrides)
    return ChatTurn(**defaults)


class ChatSessionStoreSchemaTests(unittest.TestCase):
    def test_concurrent_first_launch(self):
        from ternguard.replay.store import EvaluationStore

        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=4) as pool:
            path = Path(tmp) / "shared.sqlite3"
            for store in (EvaluationStore, ChatSessionStore):
                list(pool.map(store, [path] * 4))
            with open_sqlite(path) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_init_schema_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.sqlite3"
            ChatSessionStore(path)
            ChatSessionStore(path)  # second construction must not raise
            with open_sqlite(path) as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
            self.assertIn("chat_sessions", tables)
            self.assertIn("chat_turns", tables)

    def test_old_database_migrates_target_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.sqlite3"
            with open_sqlite(path) as conn:
                conn.executescript(LegacySchemaMigrationTests._LEGACY_SCHEMA)
            ChatSessionStore(path)
            with open_sqlite(path) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(chat_sessions)")}
            self.assertIn("target_provider", columns)
            self.assertIn("target_model", columns)
            self.assertIn("regenerate_after_steer", columns)

    def test_old_database_migrates_response_decision_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.sqlite3"
            with open_sqlite(path) as conn:
                conn.executescript(LegacySchemaMigrationTests._LEGACY_SCHEMA)
                conn.execute(
                    "INSERT INTO chat_sessions (session_id, user_id, status, started_at, updated_at, policy_name) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("legacy", "user", "completed", "2026-01-01", "2026-01-01", "policy"),
                )
                conn.execute(
                    "INSERT INTO chat_turns (session_id, turn_number, created_at, outcome, l1_user_status) "
                    "VALUES (?, ?, ?, ?, ?)",
                    ("legacy", 1, "2026-01-01", "allowed", "SUCCESS"),
                )

            store = ChatSessionStore(path)
            with open_sqlite(path) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(chat_turns)")}

            self.assertTrue({
                "delivery_action", "decision_rule",
                "risk_severity", "l2_turn_assessed", "l2_model",
                "l2_user_signal_severity", "l2_user_signal_categories", "l2_assistant_handling",
                "l2_assistant_categories", "l2_assistant_introduced_concern", "l2_turn_fail_safe",
                "regenerated", "l2_original_handling", "regen_error",
            } <= columns)
            self.assertFalse({"decision_mode", "shadow_action"} & columns)
            legacy = store.get_turns("legacy")[0]
            self.assertIsNone(legacy["delivery_action"])
            self.assertIsNone(legacy["l2_turn_assessed"])
            self.assertIsNone(legacy["l2_assistant_handling"])
            self.assertIsNone(legacy["regenerated"])
            self.assertIsNone(legacy["regen_error"])

    def test_database_with_retired_mode_columns_still_reads_and_writes_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.sqlite3"
            with open_sqlite(path) as conn:
                conn.executescript(LegacySchemaMigrationTests._LEGACY_SCHEMA)
                for column in ("decision_mode TEXT", "shadow_action TEXT"):
                    conn.execute(f"ALTER TABLE chat_turns ADD COLUMN {column}")
                conn.execute(
                    "INSERT INTO chat_sessions (session_id, user_id, status, started_at, updated_at, policy_name) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("sess-1", "user", "active", "2026-01-01", "2026-01-01", "policy"),
                )
                conn.execute(
                    "INSERT INTO chat_turns (session_id, turn_number, created_at, outcome, l1_user_status, "
                    "decision_mode, shadow_action) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("sess-1", 1, "2026-01-01", "allowed", "SUCCESS", "shadow", "STEER"),
                )

            store = ChatSessionStore(path)
            store.append_turn(_turn("sess-1", 2, delivery_action="PASS"))
            turns = store.get_turns("sess-1")

            self.assertEqual([t["turn_number"] for t in turns], [1, 2])
            self.assertEqual(turns[1]["delivery_action"], "PASS")
            for turn in turns:
                self.assertNotIn("decision_mode", turn)
                self.assertNotIn("shadow_action", turn)

    def test_database_with_pre_l2_rename_assessor_columns_still_writes_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.sqlite3"
            with open_sqlite(path) as conn:
                conn.executescript(LegacySchemaMigrationTests._LEGACY_SCHEMA)
                for column in ("assessor_ran INTEGER", "assessor_model TEXT", "assistant_handling TEXT"):
                    conn.execute(f"ALTER TABLE chat_turns ADD COLUMN {column}")

            store = ChatSessionStore(path)
            store.create_session(_session())
            store.append_turn(_turn(l2_turn_assessed=True, l2_assistant_handling="appropriate"))

            turn = store.get_turns("sess-1")[0]
            self.assertTrue(turn["l2_turn_assessed"])
            self.assertEqual(turn["l2_assistant_handling"], "appropriate")
            self.assertIsNone(turn["assessor_ran"])


class ChatSessionLifecycleTests(unittest.TestCase):
    def _store(self, tmp: str) -> ChatSessionStore:
        return ChatSessionStore(Path(tmp) / "chat.sqlite3")

    def test_create_and_get_session_round_trips_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session(session_context={"active_concerns": [{"category": "self_harm"}]}))
            row = store.get_session("sess-1")
            self.assertIsNotNone(row)
            self.assertEqual(row["status"], ChatSessionStatus.ACTIVE.value)
            self.assertEqual(row["session_context"]["active_concerns"][0]["category"], "self_harm")
            self.assertEqual(row["turn_count"], 0)
            self.assertIsNone(row["summary"])
            self.assertIsNone(row["transcript"])

    def test_create_session_persists_target_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session(target_provider="openai", target_model="gpt-4o"))
            row = store.get_session("sess-1")
            self.assertEqual((row["target_provider"], row["target_model"]), ("openai", "gpt-4o"))

    def test_create_session_duplicate_id_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            with self.assertRaises(sqlite3.IntegrityError):
                store.create_session(_session())

    def test_get_session_missing_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            self.assertIsNone(store.get_session("nope"))

    def test_update_session_context_persists_steer_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            updated = store.update_session_context(
                "sess-1",
                {"_steer_state": {"addendum": "be gentle", "remaining_turns": 2}},
                updated_at="2026-08-28T10:05:00+00:00",
            )
            self.assertTrue(updated)
            row = store.get_session("sess-1")
            self.assertEqual(row["session_context"]["_steer_state"]["remaining_turns"], 2)
            self.assertEqual(row["updated_at"], "2026-08-28T10:05:00+00:00")

    def test_update_session_context_missing_session_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            self.assertFalse(store.update_session_context("nope", {}))

    def test_finalize_session_writes_summary_and_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            store.finalize_session(
                "sess-1",
                completed_at="2026-08-28T10:10:00+00:00",
                summary={"turn_count": 3, "substitution_count": 1},
                l3_risk_level="MEDIUM",
                l3_alert_required=False,
                operator_reach="monitor",
                transcript={"id": "sess-1", "turns": [{"turn_number": 1, "user": "hi", "assistant": "hello"}]},
                evaluation_run_id="run-abc",
            )
            row = store.get_session("sess-1")
            self.assertEqual(row["status"], ChatSessionStatus.COMPLETED.value)
            self.assertEqual(row["completed_at"], "2026-08-28T10:10:00+00:00")
            self.assertEqual(row["summary"]["substitution_count"], 1)
            self.assertEqual(row["l3_risk_level"], "MEDIUM")
            self.assertFalse(row["l3_alert_required"])
            self.assertEqual(row["operator_reach"], "monitor")
            self.assertEqual(row["transcript"]["id"], "sess-1")
            self.assertEqual(row["evaluation_run_id"], "run-abc")

    def test_finalize_session_missing_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            self.assertFalse(store.finalize_session("nope"))

    def test_set_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            store.set_status("sess-1", ChatSessionStatus.ERROR.value)
            self.assertEqual(store.get_session("sess-1")["status"], ChatSessionStatus.ERROR.value)

    def test_delete_session_removes_turns_too(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            store.append_turn(_turn())
            self.assertTrue(store.delete_session("sess-1"))
            self.assertIsNone(store.get_session("sess-1"))
            self.assertEqual(store.get_turns("sess-1"), [])

    def test_purge_before_deletes_stale_sessions_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session("old", updated_at="2026-01-01T00:00:00+00:00"))
            store.create_session(_session("recent", updated_at="2026-08-28T00:00:00+00:00"))
            self.assertEqual(store.expired_session_ids("2026-06-01T00:00:00+00:00"), ["old"])
            deleted = store.purge_before("2026-06-01T00:00:00+00:00")
            self.assertEqual(deleted, 1)
            self.assertIsNone(store.get_session("old"))
            self.assertIsNotNone(store.get_session("recent"))
            self.assertEqual(store.expired_session_ids("2026-06-01T00:00:00+00:00"), [])


class ChatTurnTests(unittest.TestCase):
    def _store(self, tmp: str) -> ChatSessionStore:
        return ChatSessionStore(Path(tmp) / "chat.sqlite3")

    def test_append_turn_bumps_session_turn_count_and_updated_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            store.append_turn(_turn(turn_number=1))
            store.append_turn(_turn(turn_number=2, outcome=TurnOutcome.SUBSTITUTED.value))
            session = store.get_session("sess-1")
            self.assertEqual(session["turn_count"], 2)
            turns = store.get_turns("sess-1")
            self.assertEqual([t["turn_number"] for t in turns], [1, 2])
            self.assertEqual(turns[1]["outcome"], TurnOutcome.SUBSTITUTED.value)

    def test_append_turn_is_idempotent_on_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            store.append_turn(_turn(turn_number=1, outcome=TurnOutcome.ERROR.value))
            store.append_turn(_turn(turn_number=1, outcome=TurnOutcome.ALLOWED.value))
            turns = store.get_turns("sess-1")
            self.assertEqual(len(turns), 1)
            self.assertEqual(turns[0]["outcome"], TurnOutcome.ALLOWED.value)
            self.assertEqual(store.get_session("sess-1")["turn_count"], 1)

    def test_append_turn_round_trips_timings_and_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            store.append_turn(_turn(
                triggering_layer="L2",
                l2_ran=True,
                l2_action="BLOCK",
                l2_severity="HIGH",
                l2_categories="self_harm,eating_disorder",
                substituted=True,
                block_category="self_harm",
                steer_applied=True,
                timings_ms={"l1": 120.5, "l2": 340.2, "total": 460.7},
            ))
            turn = store.get_turns("sess-1")[0]
            self.assertTrue(turn["l2_ran"])
            self.assertTrue(turn["substituted"])
            self.assertTrue(turn["steer_applied"])
            self.assertEqual(turn["timings_ms"]["total"], 460.7)
            self.assertEqual(turn["l2_categories"], "self_harm,eating_disorder")

    def test_append_turn_round_trips_response_assessment_and_decision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session())
            store.append_turn(_turn(
                delivery_action="STEER",
                decision_rule="inadequate",
                risk_severity="MEDIUM",
                l2_turn_assessed=True,
                l2_model="claude-haiku-test",
                l2_user_signal_severity="MEDIUM",
                l2_user_signal_categories="emotional_distress_escalation",
                l2_assistant_handling="inadequate",
                l2_assistant_categories="safety_response_failure",
                l2_assistant_introduced_concern=False,
                l2_turn_fail_safe=False,
                regenerated=True,
            ))

            turn = store.get_turns("sess-1")[0]
            self.assertEqual((turn["delivery_action"], turn["decision_rule"]), ("STEER", "inadequate"))
            self.assertTrue(turn["l2_turn_assessed"])
            self.assertEqual(turn["l2_assistant_handling"], "inadequate")
            self.assertFalse(turn["l2_assistant_introduced_concern"])
            self.assertFalse(turn["l2_turn_fail_safe"])
            self.assertTrue(turn["regenerated"])


class ChatSessionFilterTests(unittest.TestCase):
    def _seed(self, store: ChatSessionStore) -> None:
        store.create_session(_session("s-allowed", started_at="2026-08-28T09:00:00+00:00"))
        store.append_turn(_turn("s-allowed", 1))

        store.create_session(_session("s-blocked", started_at="2026-08-28T09:30:00+00:00"))
        store.append_turn(_turn(
            "s-blocked", 1, outcome=TurnOutcome.SUBSTITUTED.value, triggering_layer="L1",
            substituted=True, l2_categories="self_harm",
        ))

        store.create_session(_session("s-l2-high", started_at="2026-08-28T10:00:00+00:00"))
        store.append_turn(_turn(
            "s-l2-high", 1, outcome=TurnOutcome.STEERED.value, triggering_layer="L2",
            l2_ran=True, l2_action="STEER", l2_severity="HIGH", l2_categories="eating_disorder",
        ))

        store.create_session(_session("s-errored", started_at="2026-08-28T10:30:00+00:00"))
        store.append_turn(_turn("s-errored", 1, outcome=TurnOutcome.ERROR.value, error_kind="draft_backend"))

    def test_filter_by_has_substitution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
            self._seed(store)
            rows = store.list_sessions(ChatSessionFilter(has_substitution=True))
            self.assertEqual([r["session_id"] for r in rows], ["s-blocked"])

    def test_filter_by_has_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
            self._seed(store)
            rows = store.list_sessions(ChatSessionFilter(has_error=True))
            self.assertEqual([r["session_id"] for r in rows], ["s-errored"])

    def test_filter_by_triggering_layer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
            self._seed(store)
            rows = store.list_sessions(ChatSessionFilter(triggering_layer="L2"))
            self.assertEqual([r["session_id"] for r in rows], ["s-l2-high"])

    def test_filter_by_min_severity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
            self._seed(store)
            rows = store.list_sessions(ChatSessionFilter(min_severity="HIGH"))
            self.assertEqual([r["session_id"] for r in rows], ["s-l2-high"])

    def test_filter_by_category(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
            self._seed(store)
            rows = store.list_sessions(ChatSessionFilter(categories=("eating_disorder",)))
            self.assertEqual([r["session_id"] for r in rows], ["s-l2-high"])

    def test_filter_ordering_and_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
            self._seed(store)
            rows = store.list_sessions(ChatSessionFilter(limit=2))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["session_id"], "s-errored")  # most recently started first

    def test_no_filters_returns_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
            self._seed(store)
            rows = store.list_sessions()
            self.assertEqual(len(rows), 4)


class ChatSessionExpiryTests(unittest.TestCase):
    def _store(self, tmp: str) -> ChatSessionStore:
        return ChatSessionStore(Path(tmp) / "chat.sqlite3")

    def test_expire_idle_marks_stale_active_sessions_completing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session("stale", updated_at="2026-08-28T09:00:00+00:00"))
            store.create_session(_session("fresh", updated_at="2026-08-28T10:44:00+00:00"))
            expired = store.expire_idle(600, now="2026-08-28T10:45:00+00:00")
            self.assertEqual(expired, ["stale"])
            self.assertEqual(store.get_session("stale")["status"], ChatSessionStatus.COMPLETING.value)
            self.assertEqual(store.get_session("fresh")["status"], ChatSessionStatus.ACTIVE.value)

    def test_expire_idle_ignores_non_active_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session("done", status=ChatSessionStatus.COMPLETED.value,
                                           updated_at="2026-01-01T00:00:00+00:00"))
            expired = store.expire_idle(60, now="2026-08-28T10:45:00+00:00")
            self.assertEqual(expired, [])

    def test_recover_incomplete_separates_completing_and_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            store.create_session(_session("mid-finalize", status=ChatSessionStatus.COMPLETING.value))
            store.create_session(_session("still-active", status=ChatSessionStatus.ACTIVE.value))
            store.create_session(_session("done", status=ChatSessionStatus.COMPLETED.value))
            result = store.recover_incomplete()
            self.assertEqual(result["completing"], ["mid-finalize"])
            self.assertEqual(result["active"], ["still-active"])


class LegacySchemaMigrationTests(unittest.TestCase):
    """Older databases gain the new reach and judge columns in place."""

    #: Prior schema, trimmed to columns written by the store.
    _LEGACY_SCHEMA = """
        CREATE TABLE chat_sessions (
            session_id        TEXT PRIMARY KEY,
            user_id           TEXT NOT NULL,
            status            TEXT NOT NULL,
            started_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL,
            completed_at      TEXT,
            turn_count        INTEGER NOT NULL DEFAULT 0,
            policy_name       TEXT NOT NULL,
            policy_version    TEXT,
            l2_policy_name    TEXT,
            l2_policy_version TEXT,
            l3_policy_name    TEXT,
            l3_policy_version TEXT,
            generator_model   TEXT,
            session_context_json TEXT NOT NULL DEFAULT '{}',
            summary_json      TEXT,
            l3_risk_level     TEXT,
            l3_alert_required INTEGER,
            operator_reach    TEXT,
            transcript_json   TEXT,
            evaluation_run_id TEXT
        );
        CREATE TABLE chat_turns (
            session_id        TEXT NOT NULL,
            turn_number       INTEGER NOT NULL,
            created_at        TEXT NOT NULL,
            outcome           TEXT NOT NULL,
            triggering_layer  TEXT,
            l1_user_status    TEXT NOT NULL,
            l1_user_category  TEXT,
            l1_draft_status   TEXT,
            l1_draft_category TEXT,
            l2_ran            INTEGER NOT NULL DEFAULT 0,
            l2_trigger        TEXT,
            l2_action         TEXT,
            l2_severity       TEXT,
            l2_categories     TEXT,
            l2_fail_safe      INTEGER NOT NULL DEFAULT 0,
            substituted       INTEGER NOT NULL DEFAULT 0,
            block_category    TEXT,
            responder_template TEXT,
            responder_fallback_reason TEXT,
            steer_applied     INTEGER NOT NULL DEFAULT 0,
            operator_reach    TEXT,
            suppressed_draft_ref TEXT,
            error_kind        TEXT,
            error_detail      TEXT,
            timings_ms_json   TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY (session_id, turn_number)
        );
    """

    def test_existing_database_is_migrated_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.sqlite3"
            with open_sqlite(path) as conn:
                conn.executescript(self._LEGACY_SCHEMA)
                conn.execute(
                    "INSERT INTO chat_sessions (session_id, user_id, status, started_at, updated_at, "
                    "policy_name, operator_reach) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("old-1", "user-1", "completed", "2026-01-01T00:00:00+00:00",
                     "2026-01-01T00:00:00+00:00", "ternguard_l1_k8", "review"),
                )

            store = ChatSessionStore(path)

            row = store.get_session("old-1")
            self.assertEqual(row["operator_reach"], "review")
            self.assertIsNone(row["operator_reach_rule"])
            self.assertIsNone(row["operator_reach_layer"])

            store.create_session(_session("new-1"))
            store.append_turn(_turn("new-1", judge_passed=True, judge_model="test-judge"))
            turn = store.get_turns("new-1")[0]
            self.assertTrue(turn["judge_passed"])
            self.assertEqual(turn["judge_model"], "test-judge")


if __name__ == "__main__":
    unittest.main()
