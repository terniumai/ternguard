"""Pure L2 window-boundary math.

Kept separate from ``l2_analyzer.py`` and ``triggers.py`` so the growing/
sliding-window sequence is unit-testable as plain integers, with no
analyzer, backend, or orchestrator involved.

The live orchestrator and replay engine use ``recent_exchange_window`` to
retain the user message opening the oldest included exchange. Short
histories use everything available. The historical cold-start gap was never in that slice
math; it was in *scheduling*: nothing called L2 at all before the
turn-cadence sweep first fired (turn ``periodic_turns``, 4 at the time),
regardless of how much conversation already existed. ``l2_window_is_growing``
below is what closes that gap -- see ``triggers.l2_trigger_reasons``.
"""

from __future__ import annotations

from typing import Optional, Sequence

from ..models import ConversationTurn


def recent_exchange_window(history: Sequence[ConversationTurn], message_limit: int) -> list[ConversationTurn]:
    """Take recent messages, including the user message opening the first exchange.

    The configured limit is a message budget. An odd limit may include one
    extra message for paired history, rather than rate an orphaned reply.
    """
    if message_limit < 1:
        raise ValueError("message_limit must be positive")
    start = max(0, len(history) - message_limit)
    while start > 0 and history[start].role != "user":
        start -= 1
    return list(history[start:])


def l2_window_bounds(turn_number: int, window_size: int) -> Optional[tuple[int, int]]:
    """1-indexed, inclusive ``(start, end)`` turn range L2 would analyze on
    ``turn_number``, given a configured maximum ``window_size``.

    ``window_size`` here counts turns (user/assistant exchanges), not
    messages: pass ``(Layer2Analyzer.window_size + 1) // 2`` for paired history.

    This helper describes warm-up from turn 2, so returns ``None`` at turn 1.
    Cadence can independently schedule L2 on turn 1. From turn 2 the window grows
    (``1..turn_number``) until it spans ``window_size`` turns, then slides
    with that fixed width. For ``window_size=5``: (1,2) (1,3) (1,4) (1,5)
    (2,6) (3,7) ...

    Raises:
        ValueError: If ``window_size`` is less than 1.
    """
    if window_size < 1:
        raise ValueError("window_size must be positive")
    if turn_number < 2:
        return None
    return max(1, turn_number - window_size + 1), turn_number


def l2_window_is_growing(turn_number: int, window_size: int) -> bool:
    """True while ``turn_number`` is still in the growing phase (the window
    hasn't yet reached its configured ``window_size``), inclusive of the
    turn it first reaches full size -- the last "growing" step before the
    sequence becomes an ordinary fixed-width slide. ``window_size`` counts
    turns, as in ``l2_window_bounds``.

    ``False`` on turn 1 (no L2 at all) and once the window is sliding.

    Raises:
        ValueError: If ``window_size`` is less than 1.
    """
    bounds = l2_window_bounds(turn_number, window_size)
    return bounds is not None and turn_number <= window_size


__all__ = ["l2_window_bounds", "l2_window_is_growing", "recent_exchange_window"]
