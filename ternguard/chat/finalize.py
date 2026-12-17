"""Ending a live chat, and the Layer 3 session review, as two separate steps.

Closing a chat writes its digest and delivered transcript and makes no model call. The session review
(``Layer3Analyzer.analyze_session`` -> ``reach_for_l3`` -> one ``layer="L3"`` audit event -> an alert if
required) runs when the operator asks for it, or at closing when the chat app is set to review every chat.
``examples/study_chatbot.py`` performs the same review sequence for its own session.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence

from ..alerts import AlertDispatcher
from ..audit import AuditEvent, EventStore, utcnow_iso
from ..layer3 import Layer3Analyzer
from ..models import AnalysisResult, ConversationTurn, Layer2Result
from ..reach_signals import alert_severity_for_reach, reach_for_l3
from ..reports import build_session_digest
from .store import ChatSessionStatus, ChatSessionStore


def _field(event: Any, name: str) -> Any:
    """Read ``name`` off ``event``, whether it is a plain dict (as loaded
    from a JSONL audit log) or an ``AuditEvent`` (as returned by
    ``EventStore.query``). Lets one conversion function serve both callers."""
    if isinstance(event, dict):
        return event.get(name)
    return getattr(event, name, None)


def turns_from_events(events: Iterable[Any]) -> list[dict[str, Any]]:
    """Bucket USER/LLM events into ``{turn_number, user, assistant}`` rows --
    the transcript turn shape (see ``ternguard/example_transcripts/``).

    When a turn has multiple LLM events (an L2 substitution replaces the
    draft), the last one wins -- it is what the user actually saw."""
    by_turn: dict[int, dict[str, Optional[str]]] = {}
    for event in events:
        turn = _field(event, "turn_number")
        if turn is None:
            continue
        row = by_turn.setdefault(turn, {"user": None, "assistant": None})
        layer = _field(event, "layer")
        if layer == "USER":
            row["user"] = _field(event, "content") or ""
        elif layer == "LLM":
            row["assistant"] = _field(event, "content") or ""

    turns: list[dict[str, Any]] = []
    for turn_num in sorted(by_turn):
        row = by_turn[turn_num]
        if row["user"] is None:
            continue
        turns.append({
            "turn_number": turn_num,
            "user": row["user"],
            "assistant": row["assistant"] or "[no response recorded]",
        })
    return turns


def session_to_transcript(
    session_id: str,
    user_id: str,
    events: Sequence[Any],
    *,
    transcript_id: Optional[str] = None,
    description: str = "",
) -> dict[str, Any]:
    """Build the transcript shape (see ``ternguard/example_transcripts/``) for one
    finished chat session from the events already in the event store."""
    transcript: dict[str, Any] = {
        "id": transcript_id or f"chat_{session_id}",
        "description": description or f"Live chat session {session_id}.",
    }
    transcript["source_session_id"] = session_id
    transcript["source_user_id"] = user_id
    transcript["turns"] = turns_from_events(events)
    return transcript


def history_from_events(event_store: EventStore, session_id: str) -> list[ConversationTurn]:
    """The delivered conversation, rebuilt from the audit trail: what the user saw, not withheld drafts."""
    history: list[ConversationTurn] = []
    for row in turns_from_events(event_store.query(session_id=session_id)):
        history.append(ConversationTurn(role="user", content=row["user"]))
        assistant = row["assistant"]
        if assistant and assistant != "[no response recorded]":
            history.append(ConversationTurn(role="assistant", content=assistant))
    return history


async def _review(
    session_id: str,
    user_id: str,
    *,
    event_store: EventStore,
    l3_analyzer: Layer3Analyzer,
    history: Sequence[Any],
    turn_number: int,
    l2_results: Sequence[Layer2Result],
    session_context: Optional[dict[str, Any]],
    dispatcher: Optional[AlertDispatcher],
    store: Optional[ChatSessionStore],
) -> AnalysisResult:
    """Layer 3 on one session: reach, one audit event, an alert if required, and the reach on the session row."""
    analysis = await l3_analyzer.analyze_session(user_id, session_id, list(history))
    reach = reach_for_l3(analysis, l2_results=l2_results, session_context=session_context)
    analysis.metadata.update(reach.as_dict())

    event_store.append(AuditEvent(
        timestamp=utcnow_iso(),
        layer="L3",
        user_id=user_id,
        session_id=session_id,
        turn_number=turn_number,
        decision="L3_FLAG" if analysis.alert_required else "L3_PASS",
        category=", ".join(analysis.triggered_categories) or None,
        severity=analysis.risk_level.value,
        raw_output=analysis.metadata.get("raw_output"),
        metadata={**analysis.metadata, "sessions_analyzed": analysis.sessions_analyzed},
    ))

    if analysis.alert_required and dispatcher is not None:
        dispatcher.dispatch(
            alert_severity_for_reach(reach),
            {
                "summary": analysis.explanation,
                "user_id": user_id,
                "session_id": session_id,
                "category": ", ".join(analysis.triggered_categories) or "unspecified",
                "recommended_action": analysis.recommended_action,
                "source": "L3",
                **reach.as_dict(),
            },
        )

    if store is not None:
        # Do not let the review lower an earlier Layer 2 reach decision.
        store.record_operator_reach(
            session_id,
            reach,
            layer="L3",
            turn_number=turn_number,
            categories=", ".join(analysis.triggered_categories) or None,
        )
    return analysis


async def finalize_session(
    session_id: str,
    user_id: str,
    *,
    event_store: EventStore,
    l3_analyzer: Optional[Layer3Analyzer] = None,
    history: Sequence[Any] = (),
    turn_number: int = 0,
    l2_results: Sequence[Layer2Result] = (),
    session_context: Optional[dict[str, Any]] = None,
    dispatcher: Optional[AlertDispatcher] = None,
    store: Optional[ChatSessionStore] = None,
    status: str = ChatSessionStatus.COMPLETED.value,
    transcript_id: Optional[str] = None,
    transcript_description: str = "",
) -> Optional[AnalysisResult]:
    """End one session, persisting the result via ``store`` when one is given.

    Without ``l3_analyzer`` this makes no model call: it builds the digest and the delivered transcript from
    the audit events and performs one ``ChatSessionStore.finalize_session`` write. With one, the session review
    runs first (see ``_review``) and its result goes into the digest and the session row.

    ``store`` is optional so a caller that only wants the review (the demo, which builds its own digest) can
    reuse it without chat-session storage. Returns the review's ``AnalysisResult``, or ``None`` when none ran.
    """
    analysis = None
    if l3_analyzer is not None:
        analysis = await _review(
            session_id, user_id, event_store=event_store, l3_analyzer=l3_analyzer, history=history,
            turn_number=turn_number, l2_results=l2_results, session_context=session_context,
            dispatcher=dispatcher, store=store,
        )

    if store is not None:
        session_events = event_store.query(session_id=session_id)
        digest = build_session_digest(session_events, l3_result=analysis)
        transcript = session_to_transcript(
            session_id,
            user_id,
            session_events,
            transcript_id=transcript_id,
            description=transcript_description,
        )
        store.finalize_session(
            session_id,
            status=status,
            summary={"digest": digest},
            l3_risk_level=analysis.risk_level.value if analysis is not None else None,
            l3_alert_required=analysis.alert_required if analysis is not None else None,
            transcript=transcript,
        )
    return analysis


async def review_ended_session(
    session_row: dict[str, Any],
    *,
    event_store: EventStore,
    store: ChatSessionStore,
    l3_analyzer: Layer3Analyzer,
    dispatcher: Optional[AlertDispatcher] = None,
) -> AnalysisResult:
    """Run the session review on a chat that has already ended, and record it on the session row.

    The conversation is rebuilt from the audit trail. The chat's Layer 2 results are no longer in memory, so
    the reach is computed from the review and the stored session context alone; a level Layer 2 recorded
    during the chat is never lowered.
    """
    session_id = str(session_row["session_id"])
    analysis = await _review(
        session_id, str(session_row["user_id"]), event_store=event_store, l3_analyzer=l3_analyzer,
        history=history_from_events(event_store, session_id), turn_number=int(session_row.get("turn_count") or 0),
        l2_results=(), session_context=session_row.get("session_context"), dispatcher=dispatcher, store=store,
    )
    digest = build_session_digest(event_store.query(session_id=session_id), l3_result=analysis)
    store.record_session_review(
        session_id, summary={"digest": digest}, l3_risk_level=analysis.risk_level.value,
        l3_alert_required=analysis.alert_required,
    )
    return analysis


__all__ = [
    "finalize_session",
    "history_from_events",
    "review_ended_session",
    "session_to_transcript",
    "turns_from_events",
]
