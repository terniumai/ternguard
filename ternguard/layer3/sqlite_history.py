"""SQLite-backed reference persistence for longitudinal Layer 3 analysis.

Implements ``ternguard.layer3.history.SessionHistoryProvider`` on a single
SQLite table (``layer3_sessions``), one row per (user_id, session_id). Two
write paths are supported: ``save_session()`` for callers that already have a
complete session, and ``append_turn()`` for live callers that record turns
one at a time and want automatic session-boundary detection via
``close_after`` idle timeout. Reads go through ``get_user_sessions()``, the
async method Layer 3's cross-session analysis calls.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from ..audit import utcnow_iso
from ..core.sqlite import connect, jsonable
from ..models import ConversationTurn
from .history import DEFAULT_SESSION_HISTORY_LIMIT, SessionHistory


def _parse_time(value: str) -> datetime:
    """Parse an ISO-8601 timestamp, defaulting to UTC when it carries no
    timezone (matches ``utcnow_iso()``'s output)."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class SqliteSessionHistoryProvider:
    """Production-ready reference store implementing ``SessionHistoryProvider``.

    ``close_after`` enables idle-timeout session boundaries for callers that
    record a stream of turns without reliable goodbye events. It may be a
    ``timedelta`` or a number of seconds; ``None`` disables automatic closing.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        close_after: timedelta | float | None = None,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(close_after, (int, float)):
            close_after = timedelta(seconds=float(close_after))
        if close_after is not None and close_after.total_seconds() <= 0:
            raise ValueError("close_after must be positive")
        self.close_after = close_after
        self._init_schema()

    def _init_schema(self) -> None:
        with connect(self.path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS layer3_sessions (
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    closed_at TEXT,
                    turns_json TEXT NOT NULL,
                    PRIMARY KEY (user_id, session_id)
                );
                CREATE INDEX IF NOT EXISTS idx_layer3_sessions_user_started
                    ON layer3_sessions(user_id, started_at DESC);
                CREATE INDEX IF NOT EXISTS idx_layer3_sessions_open
                    ON layer3_sessions(user_id, closed_at, updated_at);
                """
            )

    def save_session(
        self,
        user_id: str,
        session_id: str,
        turns: Sequence[ConversationTurn],
        *,
        started_at: Optional[str] = None,
        closed_at: Optional[str] = None,
    ) -> None:
        """Insert or replace a complete session's turns in one write.

        Args:
            user_id: The session owner.
            session_id: Unique id for this session, per user.
            turns: The session's full turn list.
            started_at: Session start timestamp; defaults to the earliest
                turn timestamp present, then to now.
            closed_at: Optional close timestamp; a session without one is
                still open and eligible for ``append_turn``/idle-close.

        Raises:
            ValueError: If ``user_id`` or ``session_id`` is empty.
        """
        if not user_id or not session_id:
            raise ValueError("user_id and session_id are required")
        timestamps = [turn.timestamp for turn in turns if turn.timestamp]
        started = started_at or min(timestamps, default=None) or utcnow_iso()
        updated = max(timestamps, default=None) or closed_at or started
        payload = json.dumps(jsonable(list(turns)), ensure_ascii=False)
        with connect(self.path) as conn:
            conn.execute(
                """
                INSERT INTO layer3_sessions (
                    user_id, session_id, started_at, updated_at, closed_at, turns_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, session_id) DO UPDATE SET
                    started_at = excluded.started_at,
                    updated_at = excluded.updated_at,
                    closed_at = excluded.closed_at,
                    turns_json = excluded.turns_json
                """,
                (user_id, session_id, started, updated, closed_at, payload),
            )

    def append_turn(
        self,
        user_id: str,
        turn: ConversationTurn,
        *,
        session_id: Optional[str] = None,
        timestamp: Optional[str] = None,
    ) -> str:
        """Append a turn atomically and return the selected session id."""
        if not user_id:
            raise ValueError("user_id is required")
        observed_at = timestamp or turn.timestamp or utcnow_iso()
        stored_turn = ConversationTurn(role=turn.role, content=turn.content, timestamp=turn.timestamp or observed_at)

        with connect(self.path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = None
            if session_id:
                row = conn.execute(
                    "SELECT * FROM layer3_sessions WHERE user_id = ? AND session_id = ?",
                    (user_id, session_id),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM layer3_sessions
                    WHERE user_id = ? AND closed_at IS NULL
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (user_id,),
                ).fetchone()

            if row is not None and self._is_idle(row["updated_at"], observed_at):
                conn.execute(
                    "UPDATE layer3_sessions SET closed_at = ? WHERE user_id = ? AND session_id = ?",
                    (observed_at, user_id, row["session_id"]),
                )
                row = None
                session_id = None
            elif row is not None and row["closed_at"] is not None:
                row = None
                session_id = None

            selected_id = str(row["session_id"]) if row is not None else (session_id or uuid.uuid4().hex)
            if row is None:
                turns = [stored_turn]
                conn.execute(
                    """
                    INSERT INTO layer3_sessions (
                        user_id, session_id, started_at, updated_at, closed_at, turns_json
                    ) VALUES (?, ?, ?, ?, NULL, ?)
                    """,
                    (user_id, selected_id, observed_at, observed_at, json.dumps(jsonable(turns), ensure_ascii=False)),
                )
            else:
                turns = self._decode_turns(row["turns_json"])
                turns.append(stored_turn)
                turns.sort(key=lambda item: item.timestamp or "")
                updated_at = max(str(row["updated_at"]), observed_at)
                conn.execute(
                    """
                    UPDATE layer3_sessions SET updated_at = ?, turns_json = ?
                    WHERE user_id = ? AND session_id = ?
                    """,
                    (updated_at, json.dumps(jsonable(turns), ensure_ascii=False), user_id, selected_id),
                )
        return selected_id

    def close_session(self, user_id: str, session_id: str, *, closed_at: Optional[str] = None) -> bool:
        """Mark a session closed, if not already, so a later ``append_turn``
        with no explicit ``session_id`` won't resume it.

        Returns:
            True if a matching row was updated, False otherwise.
        """
        with connect(self.path) as conn:
            cursor = conn.execute(
                """
                UPDATE layer3_sessions SET closed_at = COALESCE(closed_at, ?)
                WHERE user_id = ? AND session_id = ?
                """,
                (closed_at or utcnow_iso(), user_id, session_id),
            )
            return cursor.rowcount > 0

    def close_idle_sessions(self, *, now: Optional[str] = None) -> int:
        """Close every open session older than ``close_after``.

        Args:
            now: Reference timestamp for the idle cutoff; defaults to the
                current time. Exposed mainly for deterministic tests.

        Returns:
            The number of sessions closed. Always 0 when ``close_after`` is
            ``None`` (idle-close disabled).
        """
        if self.close_after is None:
            return 0
        current = _parse_time(now or utcnow_iso())
        cutoff = (current - self.close_after).isoformat()
        closed_at = current.isoformat()
        with connect(self.path) as conn:
            cursor = conn.execute(
                """
                UPDATE layer3_sessions SET closed_at = ?
                WHERE closed_at IS NULL AND updated_at < ?
                """,
                (closed_at, cutoff),
            )
            return cursor.rowcount

    async def get_user_sessions(
        self,
        user_id: str,
        *,
        limit: int = DEFAULT_SESSION_HISTORY_LIMIT,
        before: Optional[str] = None,
        exclude_session_ids: Collection[str] = (),
    ) -> Sequence[SessionHistory]:
        """Implements ``SessionHistoryProvider.get_user_sessions`` by running
        the blocking SQLite query in a thread."""
        return await asyncio.to_thread(
            self._get_user_sessions,
            user_id,
            limit,
            before,
            tuple(exclude_session_ids),
        )

    def _get_user_sessions(
        self,
        user_id: str,
        limit: int,
        before: Optional[str],
        excluded: tuple[str, ...],
    ) -> list[SessionHistory]:
        """Synchronous query body for ``get_user_sessions``: the most recent
        ``limit`` sessions for ``user_id``, optionally before a cursor and
        excluding given session ids, returned oldest to newest."""
        if limit < 1:
            raise ValueError("session history limit must be at least 1")
        clauses = ["user_id = ?"]
        params: list[object] = [user_id]
        if before:
            clauses.append("started_at < ?")
            params.append(before)
        if excluded:
            clauses.append(f"session_id NOT IN ({','.join('?' for _ in excluded)})")
            params.extend(excluded)
        params.append(limit)
        query = f"""
            SELECT session_id, started_at, turns_json
            FROM layer3_sessions
            WHERE {' AND '.join(clauses)}
            ORDER BY started_at DESC, session_id DESC
            LIMIT ?
        """
        with connect(self.path) as conn:
            rows = list(conn.execute(query, params).fetchall())
        rows.reverse()
        return [
            SessionHistory(
                session_id=row["session_id"],
                turns=self._decode_turns(row["turns_json"]),
                started_at=row["started_at"],
            )
            for row in rows
        ]

    def _is_idle(self, updated_at: str, observed_at: str) -> bool:
        """True if the gap between a session's last update and a new
        observation exceeds ``close_after``. Always False when idle-close
        is disabled."""
        if self.close_after is None:
            return False
        return _parse_time(observed_at) - _parse_time(updated_at) > self.close_after

    @staticmethod
    def _decode_turns(payload: str) -> list[ConversationTurn]:
        """Inverse of the ``jsonable(...)`` encoding used on write: parse the
        stored ``turns_json`` column back into ``ConversationTurn`` objects."""
        raw = json.loads(payload)
        return [ConversationTurn(**item) for item in raw if isinstance(item, dict)]


__all__ = ["SqliteSessionHistoryProvider"]
