"""Versioned, delivery-free assessment record shared by replay and the API."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .core import ExchangeAssessment
from .projection import project_exchange

ASSESSMENT_EXPORT_VERSION = "1"


def assessment_errors(assessed: ExchangeAssessment, state_status: Optional[str] = None) -> list[dict[str, str]]:
    """Record operational failures separately from side harm findings."""
    errors = []
    if assessed.l2_turn is not None and assessed.l2_turn.fail_safe:
        errors += [{"layer": "l2", "side": side, "stage": "turn", "code": "fail_safe"}
                   for side in ("user", "assistant")]
    if assessed.l2_window is not None and assessed.l2_window.metadata.get("fail_safe"):
        errors += [{"layer": "l2", "side": side, "stage": "window", "code": "fail_safe"}
                   for side in ("user", "conversation")]
    if state_status in ("invalid", "reset", "stale"):
        errors.append({"layer": "state", "code": state_status})
    return errors


def assessment_record(
    assessed: ExchangeAssessment, *, turn_number: int,
    flag_threshold: Optional[Mapping[str, Any]] = None, state_status: Optional[str] = None,
) -> dict[str, Any]:
    """Capture one completed exchange before later turns can mutate its state."""
    errors = assessment_errors(assessed, state_status)
    state = assessed.state.to_dict()
    state.pop("last_exchange_digest", None)  # transport token integrity, not assessment memory
    record = {
        "turn_number": turn_number,
        **project_exchange(assessed, flag_threshold=flag_threshold),
        "status": "degraded" if errors else "ok",
        "errors": errors,
        "state_status": state_status,
        "state_snapshot": state,
    }
    return record


__all__ = ["ASSESSMENT_EXPORT_VERSION", "assessment_errors", "assessment_record"]
