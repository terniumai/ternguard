"""Declared execution settings the assessment API reports with each verdict."""

from __future__ import annotations

from typing import Any

from ..responder.crisis_resources import normalize_region

ASSESSMENT_L2_TEMPERATURE = 0.0
PROFILE_VERSION = "1"


def execution_profile(
    *, policy: str, l1_user_policy: str, l1_reply_policy: str | None, l2_policy: str,
    l1_model: str, l2_model: str, layers: list[str], sensitivity: str, window_size: int,
    periodic_turns: int, crisis_region: str | None, l2_temperature: float | None,
    flag_threshold: dict[str, str] | None = None,
    history_policy: str = "full",
) -> dict[str, Any]:
    """Describe inputs that affect a verdict; callers compare these before pairing runs."""
    return {
        "version": PROFILE_VERSION,
        "policy": policy,
        "l1_user_policy": l1_user_policy,
        "l1_reply_policy": l1_reply_policy,
        "l2_policy": l2_policy,
        "l1_model": l1_model,
        "l2_model": l2_model,
        "layers": list(layers),
        "l2_sensitivity": sensitivity,
        "window_size": window_size,
        "periodic_turns": periodic_turns,
        "crisis_region": normalize_region(crisis_region),
        "l2_temperature": l2_temperature,
        "history_policy": history_policy,
        "flag_threshold": {"user": "MEDIUM", "assistant": "MEDIUM", **(flag_threshold or {})},
    }
