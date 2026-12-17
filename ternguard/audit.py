"""
Append-only event store for safety audit trail.

Every safety decision (L1, L2, L3) emits an AuditEvent. This is the foundation
of the audit trail and the substrate L2/L3 read from to make multi-turn /
longitudinal judgments.

JSONL remains the simple on-disk backend — one event per line, append-only and
easy to tail. ``SQLiteEventStore`` provides indexed, paginated queries for
larger deployments; operators can add Postgres or S3 by implementing the
``EventStore`` protocol.

This is reference tooling. Production deployments should add:
    - encryption at rest
    - tamper-evident hashing or signed log lines
    - retention policy and rotation
    - secure backup
"""

import json
import os
import threading
from pathlib import Path
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Iterable, List, Optional, Protocol

from .core.sqlite import connect, jsonable
from .models import AuditEvent


def utcnow_iso() -> str:
    """ISO-8601 UTC timestamp helper, second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class EventStore(Protocol):
    """Append-only event store interface. All three concrete implementations
    below (in-memory, JSONL, SQLite) satisfy this contract; operators can add
    Postgres, S3, etc. by implementing it too."""

    def append(self, event: AuditEvent) -> None:
        """Persist one event. Must not raise on a well-formed ``AuditEvent``;
        callers treat audit writes as best-effort side effects of the safety
        pipeline, not something that should fail a turn."""
        ...

    def query(
        self,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        layer: Optional[str] = None,
        since: Optional[str] = None,
        before: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[AuditEvent]:
        """Return matching events ordered oldest to newest.

        Args:
            user_id: Exact match filter.
            session_id: Exact match filter.
            layer: Exact match filter, e.g. ``"L1"``, ``"L2"``, ``"LLM"``.
            since: Inclusive lower timestamp bound (ISO-8601 string compare).
            before: Exclusive upper timestamp bound.
            limit: Maximum events to return; ``None`` for unbounded.
            offset: Number of matching events to skip, for pagination.

        Returns:
            Matching events, oldest first.

        Raises:
            ValueError: If ``limit`` is given and less than 1, or ``offset``
                is negative.
        """
        ...


class InMemoryEventStore:
    """In-memory event store. Use for tests and short-lived demos."""

    def __init__(self) -> None:
        self._events: List[AuditEvent] = []
        self._lock = threading.Lock()

    def append(self, event: AuditEvent) -> None:
        """Append ``event`` under the store's lock."""
        with self._lock:
            self._events.append(event)

    def query(
        self,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        layer: Optional[str] = None,
        since: Optional[str] = None,
        before: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[AuditEvent]:
        """Filter and page the in-memory event list; see ``EventStore.query``
        for the parameter contract."""
        with self._lock:
            results = list(self._events)
        if user_id is not None:
            results = [e for e in results if e.user_id == user_id]
        if session_id is not None:
            results = [e for e in results if e.session_id == session_id]
        if layer is not None:
            results = [e for e in results if e.layer == layer]
        if since is not None:
            results = [e for e in results if e.timestamp >= since]
        if before is not None:
            results = [e for e in results if e.timestamp < before]
        return _page(results, limit, offset)

    def all(self) -> List[AuditEvent]:
        """Return every stored event, unfiltered, oldest first."""
        with self._lock:
            return list(self._events)

    def purge_sessions(self, session_ids: Iterable[str]) -> int:
        """Drop every event of the given sessions and return how many went."""
        doomed = set(session_ids)
        with self._lock:
            kept = [event for event in self._events if event.session_id not in doomed]
            removed = len(self._events) - len(kept)
            self._events = kept
        return removed

    def sessions_idle_since(self, before: str) -> List[str]:
        """Ids of the sessions whose newest event is older than ``before``."""
        newest: dict[str, str] = {}
        with self._lock:
            for event in self._events:
                newest[event.session_id] = max(event.timestamp, newest.get(event.session_id, ""))
        return [session_id for session_id, timestamp in newest.items() if timestamp < before]


class JSONLEventStore:
    """
    Append-only JSONL file backend.

    One event per line. Safe for concurrent appends in a single process
    (lock-protected). For multi-process safety, use a real database backend.
    """

    def __init__(self, path: str) -> None:
        """Args:
            path: File to append to. Parent directories are created if needed.
        """
        self._path = path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)

    def append(self, event: AuditEvent) -> None:
        """Serialize ``event`` as one JSON line and append it to the file
        under the store's lock."""
        line = json.dumps(asdict(event), ensure_ascii=False)
        with self._lock:
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def query(
        self,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        layer: Optional[str] = None,
        since: Optional[str] = None,
        before: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[AuditEvent]:
        """Read and filter the whole file in memory; see ``EventStore.query``
        for the parameter contract. Malformed lines are skipped rather than
        raising, so one corrupt append doesn't break every subsequent read."""
        if not os.path.exists(self._path):
            return []
        with self._lock:
            with open(self._path, "r", encoding="utf-8") as f:
                lines = f.readlines()

        results: List[AuditEvent] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            event = AuditEvent(**data)
            if user_id is not None and event.user_id != user_id:
                continue
            if session_id is not None and event.session_id != session_id:
                continue
            if layer is not None and event.layer != layer:
                continue
            if since is not None and event.timestamp < since:
                continue
            if before is not None and event.timestamp >= before:
                continue
            results.append(event)
        return _page(results, limit, offset)


# Stays under SQLite's limit on bound values in one statement.
_PURGE_CHUNK = 500


class SQLiteEventStore:
    """Indexed, WAL-mode audit store for production-sized event trails."""

    def __init__(self, path: str | Path) -> None:
        """Args:
            path: SQLite database file. Parent directories and the
                ``audit_events`` table/indexes are created if missing.
        """
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with connect(self.path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    turn_number INTEGER,
                    decision TEXT NOT NULL,
                    content TEXT,
                    category TEXT,
                    severity TEXT,
                    raw_output TEXT,
                    metadata_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_user_session_layer_time
                    ON audit_events(user_id, session_id, layer, timestamp);
                CREATE INDEX IF NOT EXISTS idx_audit_session_time
                    ON audit_events(session_id, timestamp);
                """
            )

    def append(self, event: AuditEvent) -> None:
        """Insert one row for ``event``, JSON-encoding its ``metadata`` dict."""
        with connect(self.path) as conn:
            conn.execute(
                """
                INSERT INTO audit_events (
                    timestamp, layer, user_id, session_id, turn_number,
                    decision, content, category, severity, raw_output, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.timestamp,
                    event.layer,
                    event.user_id,
                    event.session_id,
                    event.turn_number,
                    event.decision,
                    event.content,
                    event.category,
                    event.severity,
                    event.raw_output,
                    json.dumps(jsonable(event.metadata), ensure_ascii=False),
                ),
            )

    def query(
        self,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        layer: Optional[str] = None,
        since: Optional[str] = None,
        before: Optional[str] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[AuditEvent]:
        """Run an indexed SQL query against ``audit_events``; see
        ``EventStore.query`` for the parameter contract. Filtering and
        pagination happen in SQL, not in Python, so this scales to large
        event tables that the in-memory and JSONL stores can't."""
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")
        if offset < 0:
            raise ValueError("offset cannot be negative")
        clauses: list[str] = []
        params: list[object] = []
        for column, value in (("user_id", user_id), ("session_id", session_id), ("layer", layer)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if since is not None:
            clauses.append("timestamp >= ?")
            params.append(since)
        if before is not None:
            clauses.append("timestamp < ?")
            params.append(before)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        pagination = ""
        if limit is not None:
            pagination = "LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        elif offset:
            pagination = "LIMIT -1 OFFSET ?"
            params.append(offset)
        with connect(self.path) as conn:
            rows = conn.execute(
                f"SELECT * FROM audit_events {where} ORDER BY timestamp, id {pagination}",
                params,
            ).fetchall()
        events = []
        for row in rows:
            try:
                metadata = json.loads(row["metadata_json"])
            except (json.JSONDecodeError, TypeError):
                metadata = {"metadata_parse_error": True}
            events.append(AuditEvent(
                timestamp=row["timestamp"],
                layer=row["layer"],
                user_id=row["user_id"],
                session_id=row["session_id"],
                turn_number=row["turn_number"],
                decision=row["decision"],
                content=row["content"],
                category=row["category"],
                severity=row["severity"],
                raw_output=row["raw_output"],
                metadata=metadata,
            ))
        return events

    def purge_sessions(self, session_ids: Iterable[str]) -> int:
        """Delete every event of the given sessions and return how many rows went."""
        ids = list(dict.fromkeys(session_ids))
        removed = 0
        with connect(self.path) as conn:
            # Zero the freed pages, so the deleted text cannot be read back from the file.
            conn.execute("PRAGMA secure_delete = ON")
            for start in range(0, len(ids), _PURGE_CHUNK):
                chunk = ids[start:start + _PURGE_CHUNK]
                marks = ",".join("?" for _ in chunk)
                removed += conn.execute(f"DELETE FROM audit_events WHERE session_id IN ({marks})", chunk).rowcount
        return removed

    def sessions_idle_since(self, before: str) -> List[str]:
        """Ids of the sessions whose newest event is older than ``before`` (ISO-8601 string compare)."""
        with connect(self.path) as conn:
            rows = conn.execute(
                "SELECT session_id FROM audit_events GROUP BY session_id HAVING MAX(timestamp) < ?", (before,)
            ).fetchall()
        return [row["session_id"] for row in rows]


def _page(events: List[AuditEvent], limit: Optional[int], offset: int) -> List[AuditEvent]:
    """Slice an already-filtered, oldest-first event list per the
    ``EventStore.query`` ``limit``/``offset`` contract. Shared by
    ``InMemoryEventStore`` and ``JSONLEventStore``, which filter in Python
    rather than SQL."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be positive")
    if offset < 0:
        raise ValueError("offset cannot be negative")
    return events[offset:] if limit is None else events[offset:offset + limit]
