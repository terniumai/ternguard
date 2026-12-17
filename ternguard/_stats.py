"""Tiny shared statistics helpers — no numpy dependency for a handful of
timing samples."""

from __future__ import annotations

import math
from typing import List


def percentile(values: List[float], pct: float) -> float:
    """Nearest-rank percentile."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[rank]


__all__ = ["percentile"]
