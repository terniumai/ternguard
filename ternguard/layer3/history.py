"""Session-history contracts for Layer 3's cross-session (``analyze_user``)
mode.

Layer 3 itself has no opinion on where session history comes from — an
operator supplies it via a ``SessionHistoryProvider`` (see
``ternguard.layer3.sqlite_history`` for the built-in SQLite implementation).
This module defines the shared ``SessionHistory`` shape both sides agree on,
plus small helpers for accepting legacy dict-shaped input and bounding how
many sessions get sent to the model per analysis.
"""

from dataclasses import dataclass
from typing import Any, Collection, Mapping, Optional, Protocol, Sequence, Union

from ..models import ConversationTurn


DEFAULT_SESSION_HISTORY_LIMIT = 3


@dataclass(frozen=True)
class SessionHistory:
    """One operator-provided conversation session for Layer 3 analysis."""

    session_id: str
    turns: Sequence[ConversationTurn]
    started_at: Optional[str] = None


SessionHistoryInput = Union[SessionHistory, Mapping[str, Any]]


class SessionHistoryProvider(Protocol):
    """Operator-owned retrieval boundary for longitudinal Layer 3 analysis."""

    async def get_user_sessions(
        self,
        user_id: str,
        *,
        limit: int = DEFAULT_SESSION_HISTORY_LIMIT,
        before: Optional[str] = None,
        exclude_session_ids: Collection[str] = (),
    ) -> Sequence[SessionHistory]:
        """Return up to ``limit`` sessions ordered oldest to newest.

        Args:
            user_id: The user whose sessions to retrieve.
            limit: Maximum number of sessions to return.
            before: Optional exclusive cursor (implementation-defined, e.g.
                a session id or timestamp) to page backward from.
            exclude_session_ids: Session ids to omit, e.g. the session
                currently being analyzed in a same-session L3 call.

        Returns:
            Up to ``limit`` sessions, oldest first.
        """
        ...


def normalize_session_history(session: SessionHistoryInput) -> SessionHistory:
    """Accept the typed contract while preserving legacy dict inputs.

    Args:
        session: Either a ``SessionHistory`` already, or a mapping with
            ``session_id``, ``turns``, and optional ``started_at`` keys.

    Returns:
        A ``SessionHistory`` instance.
    """
    if isinstance(session, SessionHistory):
        return session

    return SessionHistory(
        session_id=str(session.get("session_id", "")),
        turns=session.get("turns", ()),
        started_at=session.get("started_at"),
    )


def limit_session_history(
    sessions: Sequence[SessionHistoryInput],
    limit: int = DEFAULT_SESSION_HISTORY_LIMIT,
) -> list[SessionHistory]:
    """Keep the most recent sessions from an oldest-to-newest sequence.

    Args:
        sessions: Sessions ordered oldest to newest; dict or ``SessionHistory``.
        limit: Maximum number of trailing sessions to keep (must be at least 1).

    Returns:
        The last ``limit`` sessions, normalized to ``SessionHistory``, oldest first.

    Raises:
        ValueError: If ``limit`` is less than 1.
    """
    if limit < 1:
        raise ValueError("session history limit must be at least 1")

    normalized = [normalize_session_history(session) for session in sessions]
    return normalized[-limit:]
