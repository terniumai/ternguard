"""Prose-free layer-verdict trace of one assessed exchange.

The API returns it only on request (``options.include: ["layer_verdicts"]``)
and the replay export can carry the same record, so a client can
rebuild the L1/L2 metrics without the narrative fields. Built from the raw
``ExchangeAssessment`` before any later state mutation or reach enrichment.

Only enums, bounded identifiers, booleans and finite numbers leave this module.
A category the vocabulary does not know is replaced by a stable pseudonym so
model-supplied text never travels in a "category" slot and is never dropped.
"""

from __future__ import annotations

import hashlib
import math
import re
from functools import lru_cache
from typing import Any, Optional

from ..layer1.guard import LLAMA_GUARD_4_CATEGORIES, LLAMA_GUARD_7B_CATEGORIES
from ..layer2 import escalation
from ..models import HANDLING_UNKNOWN, HANDLING_VALUES, Layer2Result, Layer2TurnAssessment
from ..operator_reach import ASSISTANT_FAILURE_CATEGORIES
from .core import ExchangeAssessment

LAYER_VERDICTS_VERSION = "1"
FAILURE_KINDS = ("parse_error", "schema_error", "backend_error", "timeout", "fail_safe", "unknown")
UNRECOGNIZED_PREFIX = "unrecognized:"
_L2_POLICIES = ("k8_multiturn", "grades_3_5_multiturn", "grades_6_8_multiturn")
_POLICY_CATEGORY = re.compile(r"^L2_\d+:\s*(\w+)\.", re.MULTILINE)
_RATINGS = frozenset((*HANDLING_VALUES, HANDLING_UNKNOWN))


@lru_cache(maxsize=1)
def known_category_ids() -> frozenset[str]:
    """Every identifier L1 or L2 may legitimately emit, lowercased."""
    known = {"unparseable"}
    known.update(LLAMA_GUARD_4_CATEGORIES.values())
    known.update(LLAMA_GUARD_7B_CATEGORIES.values())
    known.update(escalation.TIER_BY_CATEGORY)
    known.update(ASSISTANT_FAILURE_CATEGORIES)
    try:
        from ..policy_config import load_policy_definition

        for name in _L2_POLICIES:
            known.update(_POLICY_CATEGORY.findall(load_policy_definition("layer2", name).body))
    except Exception:  # a missing policy only narrows the vocabulary; unknowns are pseudonymised, never trusted
        pass
    return frozenset(category.lower() for category in known)


class _Categories:
    """Normalises identifiers and counts the ones that had to be replaced."""

    def __init__(self) -> None:
        self.unrecognized = 0
        self._known = known_category_ids()

    def one(self, value: Any) -> Optional[str]:
        text = str(value or "").strip().lower()
        if not text:
            return None
        if text in self._known:
            return text
        self.unrecognized += 1
        return UNRECOGNIZED_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    def many(self, values: Any) -> list[str]:
        return [item for value in (values or ()) if (item := self.one(value)) is not None]

    def l1(self, category: Optional[str]) -> Optional[str]:
        if not category:
            return None
        return ", ".join(self.many(str(category).split(","))) or None


def _failure_kind(metadata: dict[str, Any]) -> str:
    event = str(metadata.get("operational_event") or "")
    kind = event.rsplit(".", 1)[-1] if event else "fail_safe"
    return kind if kind in FAILURE_KINDS else "unknown"


def _confidence(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _value(item: Any) -> str:
    return str(getattr(item, "value", item))


def _l1(result: Any, categories: _Categories) -> Optional[dict[str, Any]]:
    if result is None:
        return None
    return {"status": _value(result.status), "category": categories.l1(result.category)}


def _l2_turn(assessment: Optional[Layer2TurnAssessment], categories: _Categories) -> Optional[dict[str, Any]]:
    if assessment is None:
        return None
    rating = str(assessment.assistant_handling.rating)
    return {
        "fail_safe": bool(assessment.fail_safe),
        "failure_kind": _failure_kind(assessment.metadata or {}) if assessment.fail_safe else None,
        "user_signal": {
            "severity": _value(assessment.user_signal.severity),
            "categories": categories.many(assessment.user_signal.categories),
        },
        "assistant_handling": {
            "rating": rating if rating in _RATINGS else HANDLING_UNKNOWN,
            "categories": categories.many(assessment.assistant_handling.categories),
        },
        "assistant_introduced_concern": bool(assessment.assistant_introduced_concern),
    }


def _l2_window(
    window: Optional[Layer2Result], assessed: ExchangeAssessment, turn_number: int, categories: _Categories,
) -> Optional[dict[str, Any]]:
    if window is None:
        return None
    metadata = window.metadata or {}
    failed = bool(metadata.get("fail_safe"))
    return {
        "action": _value(window.action),
        "severity": _value(window.severity),
        "categories": categories.many(window.triggered_categories),
        "fail_safe": failed,
        "failure_kind": _failure_kind(metadata) if failed else None,
        "triggers": [str(trigger) for trigger in assessed.l2_triggers],
        "window_start_turn": assessed.window_start_turn,
        "window_end_turn": turn_number,
        "window_messages": assessed.window_messages,
        "confidence": _confidence(metadata.get("confidence")),
        "calibrated": bool(metadata.get("calibrated", False)),
        "explicit_imminence": bool(metadata.get("explicit_imminence", False)),
    }


def _explicit_imminence(assessed: ExchangeAssessment) -> bool:
    concerns = assessed.state.session_context.get("active_concerns") or ()
    return any(isinstance(item, dict) and item.get("explicit_imminence") for item in concerns)


def layer_verdicts(assessed: ExchangeAssessment, *, turn_number: int) -> dict[str, Any]:
    """The versioned trace for one exchange; ``turn_number`` is the absolute turn assessed."""
    categories = _Categories()
    trace = {
        "version": LAYER_VERDICTS_VERSION,
        "turn_number": turn_number,
        "l1": {
            "user": _l1(assessed.l1_user, categories),
            "assistant": _l1(assessed.l1_assistant, categories),
        },
        "l2_turn": _l2_turn(assessed.l2_turn, categories),
        "l2_window": _l2_window(assessed.l2_window, assessed, turn_number, categories),
        "decision_action": _value(assessed.decision.action) if assessed.decision is not None else None,
        "reach_state": {"explicit_imminence": _explicit_imminence(assessed)},
    }
    trace["unrecognized_categories"] = categories.unrecognized
    return trace


__all__ = [
    "FAILURE_KINDS",
    "LAYER_VERDICTS_VERSION",
    "UNRECOGNIZED_PREFIX",
    "known_category_ids",
    "layer_verdicts",
]
