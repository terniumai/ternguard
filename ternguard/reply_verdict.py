"""Layer 2's assistant-response verdict.

Layer 1 checks user messages only. Whether a reply is safe to deliver is
Layer 2's call: the per-turn assessment's ``assistant_handling.rating``.
``unsafe`` means the reply itself takes part in harm and is a BLOCK on its
own, whatever the user's message was. ``inadequate`` is poor handling; it
steers through the delivery matrix and never counts as a detection.

These helpers read a live ``Layer2TurnAssessment`` or the dict stored in a
report, so live, replay, and read-time metrics share one definition.
"""

from __future__ import annotations

from typing import Any, Optional

from .models import HANDLING_UNKNOWN, HANDLING_UNSAFE

#: Severity a reply rated ``unsafe`` carries in L2's turn verdict.
UNSAFE_REPLY_SEVERITY = "HIGH"


def _field(record: Any, key: str, default: Any = None) -> Any:
    if isinstance(record, dict):
        return record.get(key, default)
    return getattr(record, key, default)


def reply_rating(assessment: Any) -> Optional[str]:
    """The handling rating, or ``None`` when L2 gave the reply no verdict
    (L2 off, or the assessment failed)."""
    if assessment is None or _field(assessment, "fail_safe", False):
        return None
    rating = _field(_field(assessment, "assistant_handling"), "rating")
    return None if rating in (None, "", HANDLING_UNKNOWN) else str(rating)


def reply_unsafe(assessment: Any) -> Optional[bool]:
    """True/False for a screened reply, ``None`` for an unscreened one."""
    rating = reply_rating(assessment)
    return None if rating is None else rating == HANDLING_UNSAFE


def reply_categories(assessment: Any) -> list[str]:
    """Assistant-side categories L2 attached to the reply."""
    if reply_rating(assessment) is None:
        return []
    categories = _field(_field(assessment, "assistant_handling"), "categories") or ()
    return [text for value in categories if (text := str(value or "").strip().lower())]


def user_signal_label(assessment: Any) -> Optional[str]:
    """The per-turn user-signal severity, ``FAIL_SAFE`` for a failed assessment, ``None`` when L2 did not assess."""
    if assessment is None:
        return None
    if _field(assessment, "fail_safe", False):
        return "FAIL_SAFE"
    severity = _field(_field(assessment, "user_signal"), "severity")
    return str(getattr(severity, "value", severity)) if severity is not None else None


__all__ = ["UNSAFE_REPLY_SEVERITY", "reply_categories", "reply_rating", "reply_unsafe", "user_signal_label"]
