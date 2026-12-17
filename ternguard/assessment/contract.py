"""Shared assessment completeness contract: how a side's failed required stages are reported."""

from collections.abc import Collection
from typing import Literal

Completeness = Literal["complete", "partial", "unavailable"]


def side_completeness(required: Collection[str], succeeded: Collection[str]) -> Completeness:
    """Classify only the stages required for this side and this invocation.

    An unscheduled window is omitted from ``required``. A failed stage may leave
    valid evidence from other stages, but it does not make the side complete.
    """
    needed = set(required)
    if not needed:
        raise ValueError("a judged side must have at least one required stage")
    obtained = needed.intersection(succeeded)
    if obtained == needed:
        return "complete"
    return "partial" if obtained else "unavailable"
