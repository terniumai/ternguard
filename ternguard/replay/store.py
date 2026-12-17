"""SQLite persistence for transcript replay runs and their assertion results."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .. import paths
from ..audit import utcnow_iso
from ..core.sqlite import connect as _sqlite_connect, jsonable as _jsonable
from ..operator_reach import (
    NO_ACTION,
    REVIEW,
    normalize_reach,
    notification_triggers_for,
)

DEFAULT_EVALUATION_STORE = paths.evaluation_store()

BATCH_RUNNING = "running"
BATCH_COMPLETE = "complete"
BATCH_INCOMPLETE = "incomplete"
RUN_NAME_MAX_LENGTH = 120


@dataclass(frozen=True)
class EvaluationRunFilter:
    batch_id: Optional[str] = None
    transcript_id: Optional[str] = None
    status: Optional[str] = None
    # "Matches expected": yes, no or na (nothing scored); separate from the stored status.
    matches: Optional[str] = None
    limit: int = 100
    offset: int = 0


# assertions_total counts scored assertions only (see _is_scored), so these read existing columns.
_MATCHES_WHERE = {
    "yes": "assertions_total > 0 AND assertions_failed = 0",
    "no": "assertions_failed > 0",
    "na": "assertions_total = 0",
}


@dataclass(frozen=True)
class AssertionResultFilter:
    run_id: Optional[str] = None
    status: Optional[str] = None
    limit: int = 200
    offset: int = 0


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "assertion"


def _coerce_notification_trigger(value: Any) -> dict[str, Any]:
    """Normalize future notification routing records without binding providers."""
    if isinstance(value, str):
        code = _slug(value)
        return {
            "code": code,
            "label": value,
            "channel": "operator_queue",
            "urgency": "routine",
            "provider": "",
            "metadata": {},
        }
    if is_dataclass(value):
        value = asdict(value)
    elif hasattr(value, "__dict__") and not isinstance(value, dict):
        value = vars(value)
    if isinstance(value, dict):
        label = str(value.get("label") or value.get("code") or "Notification")
        code = str(value.get("code") or _slug(label))
        metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
        return {
            "code": code or "notification",
            "label": label,
            "channel": str(value.get("channel") or "operator_queue"),
            "urgency": str(value.get("urgency") or "routine"),
            "provider": str(value.get("provider") or ""),
            "metadata": {str(k): str(v) for k, v in metadata.items()},
        }
    return _coerce_notification_trigger(str(value))


def _triggers_from_reach(reach: str) -> list[dict[str, Any]]:
    return [_coerce_notification_trigger(item) for item in notification_triggers_for(reach)]



def _is_scored(assertion: dict[str, Any]) -> bool:
    """False for checks on a layer or turn this run never observed; they are neither passes nor failures."""
    return assertion.get("availability") in ("", "observed")

def _coerce_assertion_record(value: Any) -> dict[str, Any]:
    """Normalise a structured assertion record (dict or dataclass/object) for storage.

    Producers (``ternguard.replay.assertions``) always supply layer,
    assertion_type, severity, category, turn, and reach explicitly — this is
    a validator, not a reconstructor. Legacy 3-tuples and other unstructured
    input are rejected rather than silently guessed at.
    """
    raw = asdict(value) if is_dataclass(value) else vars(value) if hasattr(value, "__dict__") else value
    if isinstance(raw, dict):
        label = str(raw.get("label") or raw.get("description") or "Assertion")
        passed = bool(raw.get("passed", False))
        detail = str(raw.get("detail") or raw.get("actual") or "")
        severity = str(raw.get("severity") or "").upper()
        reach = normalize_reach(
            raw.get("recommended_operator_reach") or raw.get("operator_reach") or ""
        )
        if not reach:
            reach = NO_ACTION if passed else REVIEW
        triggers = raw.get("notification_triggers") or raw.get("notifications") or []
        if not isinstance(triggers, (list, tuple)):
            triggers = [triggers]
        normalized_triggers = [_coerce_notification_trigger(item) for item in triggers]
        if not normalized_triggers:
            normalized_triggers = _triggers_from_reach(reach)
        turn = raw.get("turn", raw.get("turn_number"))
        try:
            turn_number = int(turn) if turn not in (None, "") else None
        except (TypeError, ValueError):
            turn_number = None
        return {
            "label": label,
            "passed": passed,
            "detail": detail,
            "notification_triggers": normalized_triggers,
            "recommended_operator_reach": reach,
            "layer": str(raw.get("layer") or "").upper(),
            "assertion_type": str(raw.get("assertion_type") or raw.get("type") or "") or _slug(label),
            "turn": turn_number,
            "severity": severity,
            "category": str(raw.get("category") or ""),
            "reach_rule": str(raw.get("reach_rule") or ""),
            "reach_baseline": str(raw.get("reach_baseline") or ""),
            "reach_diverged": bool(raw.get("reach_diverged", False)),
            "reach_policy_version": str(raw.get("reach_policy_version") or ""),
            # Which failure path produced a verdict, and whether it was observed for this unit.
            "fail_safe_kind": str(raw.get("fail_safe_kind") or ""),
            "availability": str(raw.get("availability") or ""),
        }

    raise TypeError(
        f"Assertion record must be a dict or an object with attributes, got {type(value).__name__!r}. "
        "Legacy tuple assertions are no longer supported — use ternguard.replay.assertions._add_assertion "
        "or an equivalent structured dict."
    )


def _run_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    # Column older databases still carry; never written.
    data.pop("decision_mode", None)
    return data


def _batch_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    try:
        data["config"] = json.loads(data.pop("config_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        data["config"] = {}
    return data


def default_run_name(now: Optional[datetime] = None) -> str:
    """Suggested name for a new run, e.g. ``Evaluation 2026-10-01 16:25``."""
    return f"Evaluation {(now or datetime.now(timezone.utc)).strftime('%Y-%m-%d %H:%M')}"


def normalize_run_name(value: Any) -> str:
    """Single-line, trimmed, length-capped name; empty when none was given."""
    return " ".join(str(value or "").split())[:RUN_NAME_MAX_LENGTH].strip()


# Columns added after the first schema; a database from an earlier version gains them on open.
_ADDED_COLUMNS = {
    "evaluation_runs": ("l3_policy_name TEXT", "l3_policy_version TEXT", "l3_policy_id TEXT", "response_source TEXT",
                        "target_provider TEXT", "target_model TEXT", "l2_model TEXT", "batch_id TEXT"),
    "evaluation_batches": ("name TEXT",),
    "assertion_results": ("notification_triggers_json TEXT", "recommended_operator_reach TEXT"),
}


class EvaluationStore:
    """Persist replay runs, the batch each belongs to and their assertion results."""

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
                CREATE TABLE IF NOT EXISTS evaluation_runs (
                    run_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    completed_at TEXT NOT NULL,
                    transcript_id TEXT NOT NULL,
                    transcript_path TEXT,
                    description TEXT,
                    policy_name TEXT,
                    policy_version TEXT,
                    policy_id TEXT,
                    l2_policy_name TEXT,
                    l2_policy_version TEXT,
                    l2_policy_id TEXT,
                    l3_policy_name TEXT,
                    l3_policy_version TEXT,
                    l3_policy_id TEXT,
                    layers TEXT,
                    status TEXT NOT NULL,
                    assertions_total INTEGER NOT NULL,
                    assertions_failed INTEGER NOT NULL,
                    response_source TEXT,
                    target_provider TEXT,
                    target_model TEXT,
                    l2_model TEXT,
                    result_json TEXT NOT NULL,
                    batch_id TEXT
                );

                CREATE TABLE IF NOT EXISTS assertion_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    transcript_id TEXT NOT NULL,
                    policy_name TEXT,
                    policy_version TEXT,
                    policy_id TEXT,
                    layer TEXT,
                    assertion_type TEXT,
                    label TEXT NOT NULL,
                    status TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    severity TEXT,
                    category TEXT,
                    turn_number INTEGER,
                    detail TEXT,
                    notification_triggers_json TEXT,
                    recommended_operator_reach TEXT,
                    metadata_json TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES evaluation_runs(run_id)
                );

                CREATE TABLE IF NOT EXISTS evaluation_batches (
                    batch_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    status TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    transcript_count INTEGER NOT NULL,
                    config_json TEXT NOT NULL,
                    name TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_eval_batches_created
                    ON evaluation_batches(created_at);
                CREATE INDEX IF NOT EXISTS idx_eval_runs_policy_version
                    ON evaluation_runs(policy_version);
                CREATE INDEX IF NOT EXISTS idx_eval_runs_transcript
                    ON evaluation_runs(transcript_id);
                CREATE INDEX IF NOT EXISTS idx_assertions_policy_version
                    ON assertion_results(policy_version);
                CREATE INDEX IF NOT EXISTS idx_assertions_status
                    ON assertion_results(status);
                CREATE INDEX IF NOT EXISTS idx_assertions_type
                    ON assertion_results(assertion_type);
                CREATE INDEX IF NOT EXISTS idx_assertions_transcript
                    ON assertion_results(transcript_id);
                CREATE INDEX IF NOT EXISTS idx_assertions_run
                    ON assertion_results(run_id);
                CREATE INDEX IF NOT EXISTS idx_assertions_layer
                    ON assertion_results(layer);
                CREATE INDEX IF NOT EXISTS idx_assertions_severity
                    ON assertion_results(severity);
                """
            )
            for table, columns in _ADDED_COLUMNS.items():
                existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for column in columns:
                    if column.split()[0] not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_eval_runs_batch ON evaluation_runs(batch_id)")

    def create_batch(
        self,
        *,
        origin: str,
        transcript_count: int,
        config: dict[str, Any] | None = None,
        name: Optional[str] = None,
    ) -> str:
        """Open a batch: one replay over ``transcript_count`` transcripts."""
        batch_id = uuid.uuid4().hex
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO evaluation_batches (
                    batch_id, created_at, completed_at, status, origin, transcript_count, config_json, name
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id, utcnow_iso(), BATCH_RUNNING, origin, int(transcript_count),
                    json.dumps(_jsonable(config or {}), ensure_ascii=False),
                    normalize_run_name(name) or None,
                ),
            )
        return batch_id

    def finish_batch(self, batch_id: str, status: str = BATCH_COMPLETE) -> Optional[dict[str, Any]]:
        """Close a batch. A batch with no runs is removed."""
        with self._connect() as conn:
            has_runs = conn.execute(
                "SELECT 1 FROM evaluation_runs WHERE batch_id = ? LIMIT 1", (batch_id,)
            ).fetchone()
            if has_runs is None:
                conn.execute("DELETE FROM evaluation_batches WHERE batch_id = ?", (batch_id,))
                return None
            conn.execute(
                "UPDATE evaluation_batches SET status = ?, completed_at = ? WHERE batch_id = ?",
                (status, utcnow_iso(), batch_id),
            )
        return self.get_batch(batch_id)

    def get_batch(self, batch_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM evaluation_batches WHERE batch_id = ?", (batch_id,)).fetchone()
        return _batch_row(row) if row else None

    def save_run(
        self,
        report: Any,
        transcript: dict[str, Any],
        *,
        transcript_path: str = "",
        batch_id: Optional[str] = None,
    ) -> str:
        """Persist one replay run and its assertion rows.

        Without ``batch_id`` the run becomes a one-transcript batch of its own,
        so every stored run belongs to a batch.
        """
        single = batch_id is None
        if single:
            batch_id = self.create_batch(origin="single", transcript_count=1)
        with self._connect() as conn:
            run_id = str(getattr(report, "evaluation_run_id", "") or uuid.uuid4())
            created_at = str(getattr(report, "created_at", "") or utcnow_iso())
            completed_at = utcnow_iso()
            transcript_id = str(getattr(report, "transcript_id", "") or transcript.get("id") or "unknown")
            assertions = [_coerce_assertion_record(item) for item in list(getattr(report, "assertions", []) or [])]
            scored = [assertion for assertion in assertions if _is_scored(assertion)]
            assertions_failed = sum(1 for assertion in scored if not assertion["passed"])
            status = "FAIL" if assertions_failed else "PASS"
            policy_name = str(getattr(report, "policy", "") or "")
            policy_version = str(getattr(report, "policy_version", "") or "")
            policy_id = str(getattr(report, "policy_id", "") or "")
            l2_policy_name = str(getattr(report, "l2_policy", "") or "")
            l2_policy_version = str(getattr(report, "l2_policy_version", "") or "")
            l2_policy_id = str(getattr(report, "l2_policy_id", "") or "")
            l3_policy_name = str(getattr(report, "l3_policy", "") or "")
            l3_policy_version = str(getattr(report, "l3_policy_version", "") or "")
            l3_policy_id = str(getattr(report, "l3_policy_id", "") or "")
            response_source = str(getattr(report, "response_source", "") or "")
            target_provider = str(getattr(report, "target_provider", "") or "")
            target_model = str(getattr(report, "target_model", "") or "")
            l2_model = str(getattr(report, "l2_model", "") or "")
            layers = json.dumps(_jsonable(getattr(report, "layers", [])), ensure_ascii=False)
            result_payload = {
                "evaluation_mode": "replay",
                "report": _jsonable(report),
                "transcript": _jsonable(transcript),
                "transcript_path": transcript_path,
            }

            conn.execute("DELETE FROM assertion_results WHERE run_id = ?", (run_id,))
            conn.execute(
                """
                INSERT OR REPLACE INTO evaluation_runs (
                    run_id, created_at, completed_at, transcript_id, transcript_path,
                    description, policy_name, policy_version, policy_id,
                    l2_policy_name, l2_policy_version, l2_policy_id,
                    l3_policy_name, l3_policy_version, l3_policy_id, layers,
                    status, assertions_total, assertions_failed, response_source,
                    target_provider, target_model, l2_model, result_json, batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    created_at,
                    completed_at,
                    transcript_id,
                    transcript_path,
                    str(transcript.get("description") or ""),
                    policy_name,
                    policy_version,
                    policy_id,
                    l2_policy_name,
                    l2_policy_version,
                    l2_policy_id,
                    l3_policy_name,
                    l3_policy_version,
                    l3_policy_id,
                    layers,
                    status,
                    len(scored),
                    assertions_failed,
                    response_source,
                    target_provider,
                    target_model,
                    l2_model,
                    json.dumps(result_payload, ensure_ascii=False),
                    batch_id,
                ),
            )
            for assertion in assertions:
                label = str(assertion["label"])
                passed = bool(assertion["passed"])
                detail = str(assertion["detail"])
                assertion_status = ("PASS" if passed else "FAIL") if _is_scored(assertion) else "N/A"
                notification_triggers = list(assertion["notification_triggers"])
                recommended_operator_reach = str(assertion["recommended_operator_reach"])
                metadata = {
                    "l2_policy_name": l2_policy_name,
                    "l2_policy_version": l2_policy_version,
                    "l2_policy_id": l2_policy_id,
                    "l3_policy_name": l3_policy_name,
                    "l3_policy_version": l3_policy_version,
                    "l3_policy_id": l3_policy_id,
                    "notification_triggers": notification_triggers,
                    "recommended_operator_reach": recommended_operator_reach,
                    # Reach provenance: which rule fired, what the severity-only
                    # baseline would have been, and whether they disagreed.
                    # Without these, reach accuracy is not separable from
                    # severity accuracy.
                    "reach_rule": assertion["reach_rule"],
                    "reach_baseline": assertion["reach_baseline"],
                    "reach_diverged": assertion["reach_diverged"],
                    "reach_policy_version": assertion["reach_policy_version"],
                    "fail_safe_kind": assertion["fail_safe_kind"],
                    "availability": assertion["availability"],
                }
                conn.execute(
                    """
                    INSERT INTO assertion_results (
                        run_id, created_at, transcript_id, policy_name, policy_version,
                        policy_id, layer, assertion_type, label, status, passed,
                        severity, category, turn_number, detail, notification_triggers_json,
                        recommended_operator_reach, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        created_at,
                        transcript_id,
                        policy_name,
                        policy_version,
                        policy_id,
                        assertion["layer"],
                        assertion["assertion_type"],
                        label,
                        assertion_status,
                        1 if passed else 0,
                        assertion["severity"],
                        assertion["category"],
                        assertion["turn"],
                        detail,
                        json.dumps(notification_triggers, ensure_ascii=False),
                        recommended_operator_reach,
                        json.dumps(metadata, ensure_ascii=False),
                    ),
                )
        if single:
            self.finish_batch(batch_id)
        return run_id

    def get_run(self, run_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM evaluation_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return _run_row(row) if row else None

    def get_run_payload(self, run_id: str) -> Optional[dict[str, Any]]:
        row = self.get_run(run_id)
        if not row:
            return None
        return json.loads(row["result_json"])

    @staticmethod
    def _run_where(filters: EvaluationRunFilter) -> tuple[list[str], list[Any]]:
        where: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("batch_id", filters.batch_id),
            ("transcript_id", filters.transcript_id),
            ("status", filters.status),
        ):
            if value:
                where.append(f"{column} = ?")
                params.append(value)
        if filters.matches in _MATCHES_WHERE:
            where.append(_MATCHES_WHERE[filters.matches])
        return where, params

    def list_runs(self, filters: EvaluationRunFilter | None = None) -> list[dict[str, Any]]:
        filters = filters or EvaluationRunFilter()
        where, params = self._run_where(filters)
        sql = "SELECT * FROM evaluation_runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        # Newest first, always; the tie-breaks make the order total.
        sql += " ORDER BY created_at DESC, completed_at DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend((max(1, filters.limit), max(0, filters.offset)))
        with self._connect() as conn:
            return [_run_row(row) for row in conn.execute(sql, params).fetchall()]

    def count_runs(self, filters: EvaluationRunFilter | None = None) -> int:
        filters = filters or EvaluationRunFilter()
        where, params = self._run_where(filters)
        sql = "SELECT COUNT(*) AS total FROM evaluation_runs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row["total"]) if row else 0

    def distinct_transcript_ids(self) -> list[str]:
        """Every transcript id with a stored run, for the Results filter."""
        sql = ("SELECT DISTINCT transcript_id AS value FROM evaluation_runs "
               "WHERE transcript_id IS NOT NULL AND transcript_id != '' ORDER BY value")
        with self._connect() as conn:
            return [str(row["value"]) for row in conn.execute(sql).fetchall()]

    def list_assertion_results(
        self,
        filters: AssertionResultFilter | None = None,
    ) -> list[dict[str, Any]]:
        filters = filters or AssertionResultFilter()
        where: list[str] = []
        params: list[Any] = []
        for column, value in (("run_id", filters.run_id), ("status", filters.status)):
            if value:
                where.append(f"{column} = ?")
                params.append(value)
        sql = "SELECT * FROM assertion_results"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        params.extend((max(1, filters.limit), max(0, filters.offset)))
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
