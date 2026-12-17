"""A page that only says something (``message`` screen): errors and not-found answers."""

from __future__ import annotations

from typing import Any, Optional, Sequence


def message_view(title: str, sentences: Sequence[str], back: Optional[dict[str, str]] = None,
                 details: Sequence[tuple[str, str]] = (), tone: Optional[str] = None) -> dict[str, Any]:
    """``back`` is ``{"label", "href"}``; ``details`` are ``(label, value)`` pairs such as the id that was asked for.
    ``tone`` is ``"error"`` for a request that failed, None for a page that only informs."""
    return {
        "title": title,
        "sentences": [sentence for sentence in sentences if sentence],
        "back": {"label": back["label"], "href": back["href"]} if back else None,
        "details": [{"label": label, "value": value} for label, value in details],
        "tone": tone,
    }


def missing_conversation_view(noun: str, identifier: str, back: dict[str, str]) -> dict[str, Any]:
    """A run or chat session id that names nothing."""
    return message_view("Conversation not found",
                        [f"This {noun} may have been deleted, or the id in the link is wrong."], back,
                        [(f"{noun.capitalize()} id", identifier)])
