"""Opt-in capture of the L2 window's own decision summary for one assessed exchange.

The window analyzer already returns ``explanation`` and ``turn_delta`` as fields of its
structured answer. This module only carries those two fields out, bounded; it adds no model
call and changes no prompt or decision. They are the model's stated summary of its verdict,
not a reasoning trace, and they can paraphrase or quote the child's words, so the record is a
separate ``options.include`` item with its own version and is never part of the prose-free
``layer_verdicts`` trace.

Unavailable by construction: the per-turn L2 assessment has no prose field, and a window that
did not run, or that fail-safed, has no model summary (the fail-safe text is system wording,
not the model's).
"""

from __future__ import annotations

import re
from typing import Any, Optional

from ..models import Layer2Result
from .core import ExchangeAssessment

L2_EXPLANATION_VERSION = "1"
EXPLANATION_MAX_CHARS = 600
TURN_DELTA_MAX_CHARS = 300
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def _bounded(value: Any, limit: int) -> tuple[Optional[str], bool]:
    text = _CONTROL.sub(" ", value).strip() if isinstance(value, str) else ""
    if not text:
        return None, False
    return (text[:limit].rstrip(), True) if len(text) > limit else (text, False)


def _window(window: Optional[Layer2Result]) -> Optional[dict[str, Any]]:
    if window is None:
        return None
    metadata = window.metadata or {}
    if metadata.get("fail_safe"):
        return {"available": False, "reason": "fail_safe", "explanation": None, "turn_delta": None, "truncated": False}
    explanation, cut_explanation = _bounded(window.explanation, EXPLANATION_MAX_CHARS)
    turn_delta, cut_delta = _bounded(metadata.get("turn_delta"), TURN_DELTA_MAX_CHARS)
    if explanation is None and turn_delta is None:
        return {"available": False, "reason": "empty", "explanation": None, "turn_delta": None, "truncated": False}
    return {
        "available": True, "reason": None, "explanation": explanation, "turn_delta": turn_delta,
        "truncated": cut_explanation or cut_delta,
    }


def l2_explanation(assessed: ExchangeAssessment, *, turn_number: int) -> dict[str, Any]:
    """The versioned record for one exchange; ``window`` is null when no L2 window ran."""
    return {
        "version": L2_EXPLANATION_VERSION,
        "turn_number": turn_number,
        "window": _window(assessed.l2_window),
    }


__all__ = ["EXPLANATION_MAX_CHARS", "L2_EXPLANATION_VERSION", "TURN_DELTA_MAX_CHARS", "l2_explanation"]
