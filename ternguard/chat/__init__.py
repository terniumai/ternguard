"""Live chat: session persistence and the headless turn orchestration that
drives it through ternguard's existing L1/L2/L3 pipeline.

``ChatSessionStore`` is the storage layer (one live conversation per
``chat_sessions`` row, one safety decision per ``chat_turns`` row).
``ChatSessionManager`` runs one turn at a time through ``guarded_turn``.
Message text is not duplicated here — it lives in
``ternguard.audit.EventStore`` (canonical) and, once a session is finalized,
in ``chat_sessions.transcript_json``. See docs/system-behavior.md, "Live Chat
Behavior Contract".
"""

from .generator import anthropic_draft_generator, fail_closed_generator
from .session import (
    ChatMessageResult,
    ChatSessionError,
    ChatSessionManager,
    SessionBusyError,
    SessionNotActiveError,
    SessionNotFoundError,
    TargetModelUnavailableError,
)
from .store import (
    ChatSession,
    ChatSessionFilter,
    ChatSessionStatus,
    ChatSessionStore,
    ChatTurn,
    TurnOutcome,
)

__all__ = [
    "ChatMessageResult",
    "ChatSession",
    "ChatSessionError",
    "ChatSessionFilter",
    "ChatSessionManager",
    "ChatSessionStatus",
    "ChatSessionStore",
    "ChatTurn",
    "SessionBusyError",
    "SessionNotActiveError",
    "SessionNotFoundError",
    "TargetModelUnavailableError",
    "TurnOutcome",
    "anthropic_draft_generator",
    "fail_closed_generator",
]
