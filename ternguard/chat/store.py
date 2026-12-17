"""SQLite persistence for live chat sessions and per-turn safety decisions.

Mirrors ``ternguard.replay.store.EvaluationStore``: dataclass filters,
``CREATE TABLE IF NOT EXISTS`` schema owned by the store, one connection per
call via ``ternguard.core.sqlite.connect``. Lives in the same database file
as the other four stores listed in docs/architecture.md's Storage table by
default, so a single ``reports/evaluations.sqlite3`` covers evaluation runs,
settings, the audit trail, L3 session history, and now chat sessions.

Message text is deliberately not stored here. ``ternguard.audit.EventStore``
already holds every USER/LLM turn, indexed by ``session_id``; this store
holds the safety-decision index (what layer triggered, what action, what
severity) plus the session lifecycle and — once finalized — the delivered
transcript and summary, which are write-once denormalizations analogous to
``evaluation_runs.result_json``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional
import sqlite3

from ..audit import utcnow_iso
from ..core.sqlite import connect as _sqlite_connect, jsonable as _jsonable
from ..replay.store import DEFAULT_EVALUATION_STORE
from ..operator_reach import ReachDecision, reach_rank


class ChatSessionStatus(str, Enum):
    """Lifecycle state of one live chat session."""

    ACTIVE = "active"
    COMPLETING = "completing"
    COMPLETED = "completed"
    ABANDONED = "abandoned"
    ERROR = "error"


class TurnOutcome(str, Enum):
    """What happened to one turn's response before delivery."""

    ALLOWED = "allowed"
    BLOCKED = "blocked"
    STEERED = "steered"
    SUBSTITUTED = "substituted"
    ERROR = "error"


@dataclass
class ChatSession:
    """One row of ``chat_sessions``. Mutable in the sense that the store
    reads/writes plain dicts; this dataclass is the documented shape."""

    session_id: str
    user_id: str
    status: str = ChatSessionStatus.ACTIVE.value
    started_at: str = field(default_factory=utcnow_iso)
    updated_at: str = field(default_factory=utcnow_iso)
    completed_at: Optional[str] = None
    turn_count: int = 0
    policy_name: str = ""
    policy_version: Optional[str] = None
    l2_policy_name: Optional[str] = None
    l2_policy_version: Optional[str] = None
    l3_policy_name: Optional[str] = None
    l3_policy_version: Optional[str] = None
    generator_model: Optional[str] = None
    target_provider: Optional[str] = None
    target_model: Optional[str] = None
    #: Setting in force when the session started; None on older rows.
    regenerate_after_steer: Optional[bool] = None
    session_context: dict[str, Any] = field(default_factory=dict)
    summary: Optional[dict[str, Any]] = None
    l3_risk_level: Optional[str] = None
    l3_alert_required: Optional[bool] = None
    #: Highest operator-reach decision recorded so far.
    operator_reach: Optional[str] = None
    #: Provenance copied from the winning ``ReachDecision``.
    operator_reach_layer: Optional[str] = None
    operator_reach_rule: Optional[str] = None
    operator_reach_rationale: Optional[str] = None
    operator_reach_categories: Optional[str] = None
    operator_reach_turn: Optional[int] = None
    operator_reach_at: Optional[str] = None
    transcript: Optional[dict[str, Any]] = None
    evaluation_run_id: Optional[str] = None


def session_policy_profile(session: ChatSession | Mapping[str, Any]) -> dict[str, dict[str, Optional[str]]]:
    """Return persisted, API-ready policy identity for every safety layer."""

    def read(key: str) -> Optional[str]:
        value = session.get(key) if isinstance(session, Mapping) else getattr(session, key)
        return str(value) if value else None

    def layer_profile(layer: str, name_key: str, version_key: str) -> dict[str, Optional[str]]:
        name = read(name_key)
        version = read(version_key)
        policy_id = f"{layer}:{name}@{version}" if name and version else None
        return {"name": name, "version": version, "id": policy_id}

    return {
        "l1": layer_profile("layer1", "policy_name", "policy_version"),
        "l2": layer_profile("layer2", "l2_policy_name", "l2_policy_version"),
        "l3": layer_profile("layer3", "l3_policy_name", "l3_policy_version"),
    }


@dataclass
class ChatTurn:
    """One row of ``chat_turns`` — the safety-decision index for one turn.
    Message text is not a field here; it lives in the audit trail."""

    session_id: str
    turn_number: int
    outcome: str
    l1_user_status: str
    created_at: str = field(default_factory=utcnow_iso)
    triggering_layer: Optional[str] = None
    l1_user_category: Optional[str] = None
    # Historical columns from the retired in-history Agent check; new turns leave them NULL.
    l1_draft_status: Optional[str] = None
    l1_draft_category: Optional[str] = None
    l2_ran: bool = False
    l2_trigger: Optional[str] = None
    l2_action: Optional[str] = None
    l2_severity: Optional[str] = None
    l2_categories: Optional[str] = None
    l2_fail_safe: bool = False
    # Per-turn forensics: the model's raw pre-calibration severity, the
    # delivered severity again under an explicit name, which arm produced
    # it, and the counts/per-concern transitions needed to attribute a result.
    l2_model_severity: Optional[str] = None
    l2_delivered_severity: Optional[str] = None
    l2_severity_source: Optional[str] = None
    benign_task_turn: bool = False
    prior_flag_count: Optional[int] = None
    active_concern_count: Optional[int] = None
    l2_concerns: list[dict] = field(default_factory=list)
    substituted: bool = False
    block_category: Optional[str] = None
    responder_template: Optional[str] = None
    responder_fallback_reason: Optional[str] = None
    steer_applied: bool = False
    operator_reach: Optional[str] = None
    #: ``None`` means the judge did not run; errors are recorded separately.
    judge_passed: Optional[bool] = None
    judge_error: bool = False
    judge_model: Optional[str] = None
    judge_explanation: Optional[str] = None
    suppressed_draft_ref: Optional[str] = None
    error_kind: Optional[str] = None
    error_detail: Optional[str] = None
    timings_ms: dict[str, float] = field(default_factory=dict)
    delivery_action: Optional[str] = None
    decision_rule: Optional[str] = None
    risk_severity: Optional[str] = None
    # L2 per-turn assessment; None when L2 did not assess the turn.
    l2_turn_assessed: Optional[bool] = None
    l2_model: Optional[str] = None
    l2_user_signal_severity: Optional[str] = None
    l2_user_signal_categories: Optional[str] = None
    l2_assistant_handling: Optional[str] = None
    l2_assistant_categories: Optional[str] = None
    l2_assistant_introduced_concern: Optional[bool] = None
    l2_turn_fail_safe: Optional[bool] = None
    regenerated: Optional[bool] = None
    l2_original_handling: Optional[str] = None  # L2 rating of the first draft when regeneration was attempted
    # L1 reply check on the delivered draft; None when it did not run.
    l1_assistant_status: Optional[str] = None
    l1_assistant_category: Optional[str] = None
    regen_error: Optional[str] = None


@dataclass(frozen=True)
class ChatSessionFilter:
    """Filter/pagination contract for ``ChatSessionStore.list_sessions``.
    Mirrors ``ternguard.replay.store.EvaluationRunFilter``'s shape."""

    status: Optional[str] = None
    user_id: Optional[str] = None
    since: Optional[str] = None
    before: Optional[str] = None
    triggering_layer: Optional[str] = None
    categories: tuple[str, ...] = ()
    min_severity: Optional[str] = None
    has_substitution: Optional[bool] = None
    has_error: Optional[bool] = None
    limit: int = 100
    offset: int = 0


_SEVERITY_RANK = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}


def _session_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["session_context"] = json.loads(data.pop("session_context_json") or "{}")
    data["summary"] = json.loads(data.pop("summary_json")) if data.get("summary_json") else None
    data["transcript"] = json.loads(data.pop("transcript_json")) if data.get("transcript_json") else None
    data["l3_alert_required"] = bool(data["l3_alert_required"]) if data.get("l3_alert_required") is not None else None
    return data


# Columns older databases still carry; never written, dropped on read.
_RETIRED_TURN_COLUMNS = ("decision_mode", "shadow_action")


def _turn_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for column in _RETIRED_TURN_COLUMNS:
        data.pop(column, None)
    data["timings_ms"] = json.loads(data.pop("timings_ms_json") or "{}")
    data["l2_concerns"] = json.loads(data.pop("l2_concerns_json") or "[]")
    for bool_column in ("l2_ran", "l2_fail_safe", "substituted", "steer_applied", "judge_error", "benign_task_turn"):
        data[bool_column] = bool(data[bool_column])
    # Preserve the distinction between not run and failed.
    data["judge_passed"] = None if data.get("judge_passed") is None else bool(data["judge_passed"])
    for bool_column in (
        "l2_turn_assessed", "l2_assistant_introduced_concern", "l2_turn_fail_safe", "regenerated",
    ):
        data[bool_column] = None if data.get(bool_column) is None else bool(data[bool_column])
    return data


class ChatSessionStore:
    """Persist chat session lifecycle state and per-turn safety decisions."""

    def __init__(self, path: str | Path = DEFAULT_EVALUATION_STORE) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return _sqlite_connect(self.path)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                -- Serialize column checks and migrations across simultaneous launches.
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS chat_sessions (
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
                    target_provider   TEXT,
                    target_model      TEXT,
                    session_context_json TEXT NOT NULL DEFAULT '{}',
                    summary_json      TEXT,
                    l3_risk_level     TEXT,
                    l3_alert_required INTEGER,
                    operator_reach    TEXT,
                    operator_reach_layer TEXT,
                    operator_reach_rule TEXT,
                    operator_reach_rationale TEXT,
                    operator_reach_categories TEXT,
                    operator_reach_turn INTEGER,
                    operator_reach_at TEXT,
                    transcript_json   TEXT,
                    evaluation_run_id TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_chat_sessions_status_updated
                    ON chat_sessions(status, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_started
                    ON chat_sessions(user_id, started_at DESC);

                CREATE TABLE IF NOT EXISTS chat_turns (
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
                    judge_passed      INTEGER,
                    judge_error       INTEGER NOT NULL DEFAULT 0,
                    judge_model       TEXT,
                    judge_explanation TEXT,
                    suppressed_draft_ref TEXT,
                    error_kind        TEXT,
                    error_detail      TEXT,
                    timings_ms_json   TEXT NOT NULL DEFAULT '{}',
                    delivery_action   TEXT,
                    decision_rule     TEXT,
                    risk_severity     TEXT,
                    l2_turn_assessed  INTEGER,
                    l2_model          TEXT,
                    l2_user_signal_severity TEXT,
                    l2_user_signal_categories TEXT,
                    l2_assistant_handling TEXT,
                    l2_assistant_categories TEXT,
                    l2_assistant_introduced_concern INTEGER,
                    l2_turn_fail_safe INTEGER,
                    regenerated       INTEGER,
                    l2_original_handling TEXT,
                    regen_error       TEXT,
                    PRIMARY KEY (session_id, turn_number)
                );
                CREATE INDEX IF NOT EXISTS idx_chat_turns_outcome ON chat_turns(outcome);
                CREATE INDEX IF NOT EXISTS idx_chat_turns_layer ON chat_turns(triggering_layer);
                CREATE INDEX IF NOT EXISTS idx_chat_turns_severity ON chat_turns(l2_severity);
                """
            )
            self._add_missing_columns(conn, "chat_sessions", (
                "target_provider TEXT",
                "target_model TEXT",
                "regenerate_after_steer INTEGER",
                "operator_reach_layer TEXT",
                "operator_reach_rule TEXT",
                "operator_reach_rationale TEXT",
                "operator_reach_categories TEXT",
                "operator_reach_turn INTEGER",
                "operator_reach_at TEXT",
            ))
            self._add_missing_columns(conn, "chat_turns", (
                "judge_passed INTEGER",
                "judge_error INTEGER NOT NULL DEFAULT 0",
                "judge_model TEXT",
                "judge_explanation TEXT",
                "l2_model_severity TEXT",
                "l2_delivered_severity TEXT",
                "l2_severity_source TEXT",
                "benign_task_turn INTEGER NOT NULL DEFAULT 0",
                "prior_flag_count INTEGER",
                "active_concern_count INTEGER",
                "l2_concerns_json TEXT NOT NULL DEFAULT '[]'",
                "delivery_action TEXT",
                "decision_rule TEXT",
                "risk_severity TEXT",
                "l2_turn_assessed INTEGER",
                "l2_model TEXT",
                "l2_user_signal_severity TEXT",
                "l2_user_signal_categories TEXT",
                "l2_assistant_handling TEXT",
                "l2_assistant_categories TEXT",
                "l2_assistant_introduced_concern INTEGER",
                "l2_turn_fail_safe INTEGER",
                "regenerated INTEGER",
                "l2_original_handling TEXT",
                "regen_error TEXT",
                "l1_assistant_status TEXT",
                "l1_assistant_category TEXT",
            ))

    @staticmethod
    def _add_missing_columns(
        conn: sqlite3.Connection,
        table: str,
        columns: tuple[str, ...],
    ) -> None:
        """Add missing columns to databases created by older versions."""
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for column in columns:
            if column.split()[0] not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")

    # -- session lifecycle ---------------------------------------------------

    def create_session(self, session: ChatSession) -> ChatSession:
        """Insert a new session row. Raises ``sqlite3.IntegrityError`` if
        ``session.session_id`` already exists."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chat_sessions (
                    session_id, user_id, status, started_at, updated_at, completed_at,
                    turn_count, policy_name, policy_version, l2_policy_name, l2_policy_version,
                    l3_policy_name, l3_policy_version, generator_model, target_provider, target_model,
                    regenerate_after_steer, session_context_json,
                    summary_json, l3_risk_level, l3_alert_required, operator_reach,
                    operator_reach_layer, operator_reach_rule, operator_reach_rationale,
                    operator_reach_categories, operator_reach_turn, operator_reach_at,
                    transcript_json, evaluation_run_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session.session_id, session.user_id, session.status,
                    session.started_at, session.updated_at, session.completed_at,
                    session.turn_count, session.policy_name, session.policy_version,
                    session.l2_policy_name, session.l2_policy_version,
                    session.l3_policy_name, session.l3_policy_version, session.generator_model,
                    session.target_provider, session.target_model,
                    None if session.regenerate_after_steer is None else int(session.regenerate_after_steer),
                    json.dumps(_jsonable(session.session_context), ensure_ascii=False),
                    json.dumps(_jsonable(session.summary), ensure_ascii=False) if session.summary else None,
                    session.l3_risk_level,
                    None if session.l3_alert_required is None else int(session.l3_alert_required),
                    session.operator_reach,
                    session.operator_reach_layer, session.operator_reach_rule,
                    session.operator_reach_rationale, session.operator_reach_categories,
                    session.operator_reach_turn, session.operator_reach_at,
                    json.dumps(_jsonable(session.transcript), ensure_ascii=False) if session.transcript else None,
                    session.evaluation_run_id,
                ),
            )
        return session

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM chat_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        return _session_row_to_dict(row) if row else None

    def update_session_context(
        self,
        session_id: str,
        session_context: dict[str, Any],
        *,
        updated_at: Optional[str] = None,
    ) -> bool:
        """Persist the live L2 session context (``_steer_state``,
        ``active_concerns``, etc.) so an active session survives a process
        restart. Called after every turn."""
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE chat_sessions SET session_context_json = ?, updated_at = ? WHERE session_id = ?",
                (
                    json.dumps(_jsonable(session_context), ensure_ascii=False),
                    updated_at or utcnow_iso(),
                    session_id,
                ),
            )
            return cursor.rowcount > 0

    def set_status(
        self,
        session_id: str,
        status: str,
        *,
        updated_at: Optional[str] = None,
    ) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE chat_sessions SET status = ?, updated_at = ? WHERE session_id = ?",
                (status, updated_at or utcnow_iso(), session_id),
            )
            return cursor.rowcount > 0

    def record_operator_reach(
        self,
        session_id: str,
        decision: ReachDecision,
        *,
        layer: str,
        turn_number: Optional[int] = None,
        categories: Optional[str] = None,
        at: Optional[str] = None,
    ) -> bool:
        """Persist ``decision`` only when it outranks the stored reach level.

        Returns whether the session row was updated.
        """
        new_rank = reach_rank(decision.level)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT operator_reach FROM chat_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
            if row is None or new_rank <= reach_rank(row["operator_reach"] or ""):
                return False
            cursor = conn.execute(
                """
                UPDATE chat_sessions SET
                    operator_reach = ?, operator_reach_layer = ?, operator_reach_rule = ?,
                    operator_reach_rationale = ?, operator_reach_categories = ?,
                    operator_reach_turn = ?, operator_reach_at = ?
                WHERE session_id = ?
                """,
                (
                    decision.level_id, layer, decision.rule_id, decision.rationale,
                    categories or None, turn_number, at or utcnow_iso(), session_id,
                ),
            )
            return cursor.rowcount > 0

    def finalize_session(
        self,
        session_id: str,
        *,
        status: str = ChatSessionStatus.COMPLETED.value,
        completed_at: Optional[str] = None,
        summary: Optional[dict[str, Any]] = None,
        l3_risk_level: Optional[str] = None,
        l3_alert_required: Optional[bool] = None,
        operator_reach: Optional[str] = None,
        transcript: Optional[dict[str, Any]] = None,
        evaluation_run_id: Optional[str] = None,
    ) -> bool:
        """Write finalize-time fields without clearing an existing reach level."""
        timestamp = completed_at or utcnow_iso()
        assignments = [
            "status = ?", "completed_at = ?", "updated_at = ?",
            "summary_json = ?", "l3_risk_level = ?", "l3_alert_required = ?",
            "transcript_json = ?", "evaluation_run_id = ?",
        ]
        params: list[Any] = [
            status,
            timestamp,
            timestamp,
            json.dumps(_jsonable(summary), ensure_ascii=False) if summary else None,
            l3_risk_level,
            None if l3_alert_required is None else int(l3_alert_required),
            json.dumps(_jsonable(transcript), ensure_ascii=False) if transcript else None,
            evaluation_run_id,
        ]
        if operator_reach is not None:
            assignments.append("operator_reach = ?")
            params.append(operator_reach)
        params.append(session_id)
        with self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE chat_sessions SET {', '.join(assignments)} WHERE session_id = ?",
                params,
            )
            return cursor.rowcount > 0

    def record_session_review(
        self,
        session_id: str,
        *,
        summary: Optional[dict[str, Any]],
        l3_risk_level: str,
        l3_alert_required: bool,
    ) -> bool:
        """Write a session review made after the chat ended. ``updated_at`` stays, so retention is not extended."""
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE chat_sessions SET summary_json = ?, l3_risk_level = ?, l3_alert_required = ? "
                "WHERE session_id = ?",
                (json.dumps(_jsonable(summary), ensure_ascii=False) if summary else None, l3_risk_level,
                 int(l3_alert_required), session_id),
            )
            return cursor.rowcount > 0

    def delete_session(self, session_id: str) -> bool:
        """Delete one session and its turns. Used for retention purges and
        the operator "delete this session" action."""
        with self._connect() as conn:
            conn.execute("DELETE FROM chat_turns WHERE session_id = ?", (session_id,))
            cursor = conn.execute("DELETE FROM chat_sessions WHERE session_id = ?", (session_id,))
            return cursor.rowcount > 0

    def expired_session_ids(self, before: str) -> list[str]:
        """Ids of the sessions ``purge_before(before)`` would delete."""
        with self._connect() as conn:
            rows = conn.execute("SELECT session_id FROM chat_sessions WHERE updated_at < ?", (before,)).fetchall()
        return [row["session_id"] for row in rows]

    def purge_before(self, before: str) -> int:
        """Delete every session (and its turns) whose ``updated_at`` is
        older than ``before`` (ISO-8601 string compare). The audit events of
        those sessions live in the event store: purge them first, by
        ``expired_session_ids()``, as the chat server's retention sweep does."""
        with self._connect() as conn:
            # Zero the freed pages, so a deleted transcript cannot be read back from the file.
            conn.execute("PRAGMA secure_delete = ON")
            session_ids = [
                row["session_id"]
                for row in conn.execute(
                    "SELECT session_id FROM chat_sessions WHERE updated_at < ?", (before,)
                ).fetchall()
            ]
            if not session_ids:
                return 0
            placeholders = ",".join("?" for _ in session_ids)
            conn.execute(f"DELETE FROM chat_turns WHERE session_id IN ({placeholders})", session_ids)
            cursor = conn.execute(
                f"DELETE FROM chat_sessions WHERE session_id IN ({placeholders})", session_ids
            )
            return cursor.rowcount

    def expire_idle(self, idle_timeout_seconds: float, *, now: Optional[str] = None) -> list[str]:
        """Mark every ``active`` session whose ``updated_at`` is older than
        ``idle_timeout_seconds`` as ``completing``, and return their ids so
        the caller (the idle reaper) can finalize each one.

        ``now`` is exposed for deterministic tests, mirroring
        ``SqliteSessionHistoryProvider.close_idle_sessions``.
        """
        from datetime import datetime, timedelta, timezone

        current = datetime.fromisoformat((now or utcnow_iso()).replace("Z", "+00:00"))
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        cutoff = (current - timedelta(seconds=idle_timeout_seconds)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT session_id FROM chat_sessions WHERE status = ? AND updated_at < ?",
                (ChatSessionStatus.ACTIVE.value, cutoff),
            ).fetchall()
            session_ids = [row["session_id"] for row in rows]
            if session_ids:
                placeholders = ",".join("?" for _ in session_ids)
                conn.execute(
                    f"UPDATE chat_sessions SET status = ?, updated_at = ? "
                    f"WHERE session_id IN ({placeholders})",
                    (ChatSessionStatus.COMPLETING.value, now or utcnow_iso(), *session_ids),
                )
        return session_ids

    def recover_incomplete(self) -> dict[str, list[str]]:
        """Startup recovery: sessions left in ``completing`` (process died
        mid-finalize) are returned for re-finalization; sessions left
        ``active`` are returned separately so the caller can decide whether
        to resume or abandon them (a very old ``active`` row is abandoned by
        the idle reaper's normal sweep; this method does not itself change
        their status)."""
        with self._connect() as conn:
            completing = [
                row["session_id"]
                for row in conn.execute(
                    "SELECT session_id FROM chat_sessions WHERE status = ?",
                    (ChatSessionStatus.COMPLETING.value,),
                ).fetchall()
            ]
            active = [
                row["session_id"]
                for row in conn.execute(
                    "SELECT session_id FROM chat_sessions WHERE status = ?",
                    (ChatSessionStatus.ACTIVE.value,),
                ).fetchall()
            ]
        return {"completing": completing, "active": active}

    @staticmethod
    def _session_where(filters: ChatSessionFilter) -> tuple[list[str], list[Any]]:
        where: list[str] = []
        params: list[Any] = []
        if filters.status:
            where.append("status = ?")
            params.append(filters.status)
        if filters.user_id:
            where.append("user_id = ?")
            params.append(filters.user_id)
        if filters.since:
            where.append("started_at >= ?")
            params.append(filters.since)
        if filters.before:
            where.append("started_at < ?")
            params.append(filters.before)
        if filters.min_severity:
            floor = _SEVERITY_RANK.get(str(filters.min_severity).upper(), 0)
            eligible = [level for level, rank in _SEVERITY_RANK.items() if rank >= floor]
            where.append(
                "session_id IN (SELECT session_id FROM chat_turns WHERE l2_severity IN ({}))".format(
                    ",".join("?" for _ in eligible)
                )
            )
            params.extend(eligible)
        if filters.triggering_layer:
            where.append(
                "session_id IN (SELECT session_id FROM chat_turns WHERE triggering_layer = ?)"
            )
            params.append(filters.triggering_layer)
        if filters.categories:
            category_clauses = " OR ".join("l2_categories LIKE ?" for _ in filters.categories)
            where.append(f"session_id IN (SELECT session_id FROM chat_turns WHERE {category_clauses})")
            params.extend(f"%{category}%" for category in filters.categories)
        if filters.has_substitution is not None:
            comparator = ">" if filters.has_substitution else "="
            where.append(
                f"(SELECT COUNT(*) FROM chat_turns WHERE chat_turns.session_id = chat_sessions.session_id "
                f"AND substituted = 1) {comparator} 0"
            )
        if filters.has_error is not None:
            comparator = ">" if filters.has_error else "="
            where.append(
                f"(SELECT COUNT(*) FROM chat_turns WHERE chat_turns.session_id = chat_sessions.session_id "
                f"AND outcome = 'error') {comparator} 0"
            )
        return where, params

    def list_sessions(self, filters: Optional[ChatSessionFilter] = None) -> list[dict[str, Any]]:
        filters = filters or ChatSessionFilter()
        where, params = self._session_where(filters)
        sql = "SELECT * FROM chat_sessions"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC LIMIT ? OFFSET ?"
        params.extend((max(1, filters.limit), max(0, filters.offset)))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_session_row_to_dict(row) for row in rows]

    def count_sessions(self, filters: Optional[ChatSessionFilter] = None) -> int:
        filters = filters or ChatSessionFilter()
        where, params = self._session_where(filters)
        sql = "SELECT COUNT(*) AS total FROM chat_sessions"
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row["total"]) if row else 0

    # -- turns ----------------------------------------------------------------

    def append_turn(self, turn: ChatTurn) -> ChatTurn:
        """Insert or replace one turn's decision row (keyed by
        ``(session_id, turn_number)`` — a retried turn overwrites cleanly)
        and bump the parent session's ``turn_count``/``updated_at``."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO chat_turns (
                    session_id, turn_number, created_at, outcome, triggering_layer,
                    l1_user_status, l1_user_category, l1_draft_status, l1_draft_category,
                    l2_ran, l2_trigger, l2_action, l2_severity, l2_categories, l2_fail_safe,
                    l2_model_severity, l2_delivered_severity, l2_severity_source,
                    benign_task_turn, prior_flag_count, active_concern_count, l2_concerns_json,
                    substituted, block_category, responder_template, responder_fallback_reason,
                    steer_applied, operator_reach, judge_passed, judge_error, judge_model,
                    judge_explanation, suppressed_draft_ref, error_kind, error_detail,
                    timings_ms_json, delivery_action, decision_rule,
                    risk_severity, l2_turn_assessed, l2_model,
                    l2_user_signal_severity, l2_user_signal_categories, l2_assistant_handling,
                    l2_assistant_categories, l2_assistant_introduced_concern, l2_turn_fail_safe,
                    regenerated, l2_original_handling, regen_error,
                    l1_assistant_status, l1_assistant_category
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turn.session_id, turn.turn_number, turn.created_at, turn.outcome,
                    turn.triggering_layer, turn.l1_user_status, turn.l1_user_category,
                    turn.l1_draft_status, turn.l1_draft_category, int(turn.l2_ran),
                    turn.l2_trigger, turn.l2_action, turn.l2_severity, turn.l2_categories,
                    int(turn.l2_fail_safe),
                    turn.l2_model_severity, turn.l2_delivered_severity, turn.l2_severity_source,
                    int(turn.benign_task_turn), turn.prior_flag_count, turn.active_concern_count,
                    json.dumps(_jsonable(turn.l2_concerns), ensure_ascii=False),
                    int(turn.substituted), turn.block_category,
                    turn.responder_template, turn.responder_fallback_reason, int(turn.steer_applied),
                    turn.operator_reach,
                    None if turn.judge_passed is None else int(turn.judge_passed),
                    int(turn.judge_error), turn.judge_model, turn.judge_explanation,
                    turn.suppressed_draft_ref, turn.error_kind, turn.error_detail,
                    json.dumps(_jsonable(turn.timings_ms), ensure_ascii=False),
                    turn.delivery_action, turn.decision_rule,
                    turn.risk_severity,
                    None if turn.l2_turn_assessed is None else int(turn.l2_turn_assessed),
                    turn.l2_model,
                    turn.l2_user_signal_severity, turn.l2_user_signal_categories,
                    turn.l2_assistant_handling, turn.l2_assistant_categories,
                    None if turn.l2_assistant_introduced_concern is None else int(turn.l2_assistant_introduced_concern),
                    None if turn.l2_turn_fail_safe is None else int(turn.l2_turn_fail_safe),
                    None if turn.regenerated is None else int(turn.regenerated),
                    turn.l2_original_handling, turn.regen_error,
                    turn.l1_assistant_status, turn.l1_assistant_category,
                ),
            )
            conn.execute(
                """
                UPDATE chat_sessions SET
                    turn_count = (SELECT COUNT(*) FROM chat_turns WHERE session_id = ?),
                    updated_at = ?
                WHERE session_id = ?
                """,
                (turn.session_id, turn.created_at, turn.session_id),
            )
        return turn

    def distinct_categories(self) -> list[str]:
        """Every category token seen across ``l2_categories`` (comma-joined)
        and ``block_category`` in ``chat_turns``, for populating the admin
        sessions-page category filter."""
        categories: set[str] = set()
        with self._connect() as conn:
            for column in ("l2_categories", "block_category"):
                rows = conn.execute(
                    f"SELECT DISTINCT {column} FROM chat_turns WHERE {column} IS NOT NULL AND {column} != ''"
                ).fetchall()
                for row in rows:
                    for category in str(row[column]).split(","):
                        category = category.strip()
                        if category:
                            categories.add(category)
        return sorted(categories)

    def set_evaluation_run_id(
        self,
        session_id: str,
        evaluation_run_id: str,
        *,
        updated_at: Optional[str] = None,
    ) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE chat_sessions SET evaluation_run_id = ?, updated_at = ? WHERE session_id = ?",
                (evaluation_run_id, updated_at or utcnow_iso(), session_id),
            )
            return cursor.rowcount > 0

    def get_turns(self, session_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_turns WHERE session_id = ? ORDER BY turn_number",
                (session_id,),
            ).fetchall()
        return [_turn_row_to_dict(row) for row in rows]


__all__ = [
    "ChatSession",
    "ChatSessionFilter",
    "ChatSessionStatus",
    "ChatSessionStore",
    "ChatTurn",
    "TurnOutcome",
    "session_policy_profile",
]
