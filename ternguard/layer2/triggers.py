"""Deterministic Layer 2 trigger selection shared by live and replay paths."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from ..core.settings import (
    DEFAULT_L2_ACTIVE_CONCERN_MAX_INTERVAL,
    DEFAULT_L2_ACTIVE_CONCERN_MIN_INTERVAL,
    DEFAULT_L2_PERIODIC_TURNS,
)


def concern_followup_interval(periodic_turns: int) -> int:
    """Turns between accelerated L2 follow-ups while ``active_concerns`` is
    non-empty. Derived from ``periodic_turns`` (half the cadence) and clamped
    to ``[DEFAULT_L2_ACTIVE_CONCERN_MIN_INTERVAL, ..._MAX_INTERVAL]`` so a very
    small or very large cadence still produces a sensible follow-up interval.

    Args:
        periodic_turns: The turn-cadence sweep interval (must be positive).

    Returns:
        The follow-up interval in turns.

    Raises:
        ValueError: If ``periodic_turns`` is less than 1.
    """
    if periodic_turns < 1:
        raise ValueError("periodic_turns must be positive")
    return max(
        DEFAULT_L2_ACTIVE_CONCERN_MIN_INTERVAL,
        min(DEFAULT_L2_ACTIVE_CONCERN_MAX_INTERVAL, periodic_turns // 2),
    )


def l2_trigger_reasons(
    turn_number: int,
    *,
    periodic_turns: int = DEFAULT_L2_PERIODIC_TURNS,
    session_context: Optional[Mapping[str, Any]] = None,
    last_l2_turn: Optional[int] = None,
    history_length: Optional[int] = None,
    window_size: Optional[int] = None,
) -> list[str]:
    """Return all reasons for one deduplicated L2 call on this turn.

    Combines three trigger families into a single call so the caller never
    runs L2 twice for the same turn: the turn-cadence sweep, an accelerated
    follow-up while a concern from a prior L2 run is still active, and the
    growing-window warm-up below.

    Layer 1's verdict is deliberately not an input: L1 and L2 are
    independent assessment layers, so whether and when L2 runs never
    depends on what L1 decided.

    Args:
        turn_number: 1-indexed position of this turn in the session.
        periodic_turns: Run the cadence sweep every N turns (must be positive).
        session_context: Current session context; only ``active_concerns`` is
            read, to decide whether a follow-up is due.
        last_l2_turn: Turn number of the most recent L2 call, if any, used to
            compute elapsed turns for the follow-up trigger.
        history_length: Number of turn entries accumulated so far (i.e. the
            length of the list the caller would pass as L2's window), used
            only to detect the growing-window warm-up below. Omitted callers
            (or ``window_size=None``) never get that trigger -- unchanged
            behavior for anyone not passing it.
        window_size: The caller's configured L2 window size, compared
            against ``history_length`` for the warm-up check.

    Returns:
        A de-duplicated, order-preserving list of trigger reason strings.
        Empty when no trigger fired, or when ``turn_number < 1``.

    Raises:
        ValueError: If ``periodic_turns`` is less than 1.
    """
    if turn_number < 1:
        return []
    if periodic_turns < 1:
        raise ValueError("periodic_turns must be positive")

    reasons: list[str] = []
    if turn_number % periodic_turns == 0:
        reasons.append("turn_cadence")
    # Growing-window warm-up: force a run on every turn from turn 2 (turn 1
    # has no multi-turn pattern yet) until the window has accumulated window_size entries,
    # closing the cold-start gap where the cadence sweep alone left short
    # conversations unanalyzed by L2 entirely. Once the window is at or past
    # capacity this stops firing and the cadence/concern triggers are the
    # only way L2 runs.
    if (
        turn_number >= 2
        and history_length is not None
        and window_size is not None
        and history_length <= window_size + window_size % 2
    ):
        reasons.append("l2_growing_window")

    active_concerns = (session_context or {}).get("active_concerns", ()) or ()
    elapsed = turn_number - last_l2_turn if last_l2_turn is not None else 0
    # A concern still held at BLOCK/STEER hasn't actually resolved yet -- the
    # whole point of "closely watching" it is to catch the turn it clears, so
    # the every-other-turn interval below (spaced out to bound cost while
    # merely monitoring) would otherwise skip exactly the turn most likely to
    # carry the recovery evidence. An already-PASS concern lingering in
    # active_concerns (e.g. mid-decay, not yet fully resolved out of state)
    # gets the normal, cheaper interval.
    unresolved = any(
        isinstance(concern, dict) and concern.get("last_action") in ("BLOCK", "STEER")
        for concern in active_concerns
    )
    interval = 1 if unresolved else concern_followup_interval(periodic_turns)
    if active_concerns and elapsed >= interval:
        reasons.append("active_concern_followup")
    return list(dict.fromkeys(reasons))


__all__ = ["concern_followup_interval", "l2_trigger_reasons"]
