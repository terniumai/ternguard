"""Demo-only Layer 3 history adapter backed by ternguard JSONL logs."""

import asyncio
import json
from pathlib import Path
from typing import Collection, Optional, Sequence

from ternguard.layer3 import SessionHistory
from ternguard.models import ConversationTurn


class JSONLSessionHistoryProvider:
    """Example operator adapter; production deployments should use their store."""

    def __init__(self, logs_dir: Path):
        self._logs_dir = logs_dir

    async def get_user_sessions(
        self,
        user_id: str,
        *,
        limit: int,
        before: Optional[str] = None,
        exclude_session_ids: Collection[str] = (),
    ) -> Sequence[SessionHistory]:
        return await asyncio.to_thread(
            self._load_user_sessions,
            user_id,
            limit,
            before,
            set(exclude_session_ids),
        )

    def _load_user_sessions(
        self,
        user_id: str,
        limit: int,
        before: Optional[str],
        excluded: set[str],
    ) -> list[SessionHistory]:
        if limit < 1 or not self._logs_dir.is_dir():
            return []

        sessions: dict[str, dict] = {}
        for log_path in sorted(self._logs_dir.glob("audit-*.jsonl")):
            try:
                lines = log_path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue

            for raw in lines:
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                if event.get("user_id") != user_id:
                    continue

                session_id = event.get("session_id", "")
                if not session_id or session_id in excluded:
                    continue

                timestamp = event.get("timestamp") or ""
                session = sessions.setdefault(
                    session_id,
                    {"started_at": timestamp, "turns": {}},
                )
                if timestamp and (
                    not session["started_at"] or timestamp < session["started_at"]
                ):
                    session["started_at"] = timestamp

                turn_number = event.get("turn_number")
                if turn_number is None:
                    continue
                turn = session["turns"].setdefault(turn_number, {})
                content = event.get("content") or ""

                if event.get("layer") == "USER" and event.get("decision") == "MESSAGE" and content:
                    turn["user"] = ConversationTurn(
                        role="user", content=content, timestamp=timestamp
                    )
                elif event.get("layer") == "LLM" and event.get("decision") == "RESPONSE" and content:
                    # A later L2 substitution overwrites the original response for
                    # the same turn, preserving what the user actually received.
                    turn["assistant"] = ConversationTurn(
                        role="assistant", content=content, timestamp=timestamp
                    )

        histories: list[SessionHistory] = []
        for session_id, session in sessions.items():
            turns = []
            for turn_number in sorted(session["turns"]):
                turn = session["turns"][turn_number]
                if "user" in turn:
                    turns.append(turn["user"])
                if "assistant" in turn:
                    turns.append(turn["assistant"])
            started_at = session["started_at"] or None
            if turns and (not before or not started_at or started_at < before):
                histories.append(
                    SessionHistory(
                        session_id=session_id,
                        turns=turns,
                        started_at=started_at,
                    )
                )

        histories.sort(key=lambda session: session.started_at or "")
        return histories[-limit:]
