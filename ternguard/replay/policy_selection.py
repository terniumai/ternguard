"""The policies a run was asked to use and the ones that actually executed, recorded per run."""

from __future__ import annotations

from typing import Any, Mapping, Optional

SELECTION_VERSION = "1"
#: Policy roles a run can select; ``l3`` exists only for in-process replay.
ROLES = ("l1_user", "l1_reply", "l2", "l3")


def policy_selection_record(
    *, mode: str, selected: Optional[Mapping[str, str]], executed: Optional[Mapping[str, Optional[str]]],
    policy_set: Optional[str] = None, selected_sha256: Optional[Mapping[str, str]] = None,
    executed_sha256: Optional[Mapping[str, Optional[str]]] = None,
) -> dict[str, Any]:
    """``selected`` holds ``name@version`` refs (``None`` means the transcript's grade band chose);
    ``executed`` holds the full policy IDs the run observed. The ``*_sha256`` maps hold the pinned and the
    observed content hashes; a record carries them only when the run knew them."""
    record = {
        "version": SELECTION_VERSION,
        "mode": mode,
        "policy_set": policy_set,
        "selected": {role: (selected or {}).get(role) or None for role in ROLES},
        "executed": {role: (executed or {}).get(role) or None for role in ROLES},
    }
    for key, hashes in (("selected_sha256", selected_sha256), ("executed_sha256", executed_sha256)):
        if hashes is not None:
            record[key] = {role: hashes.get(role) or None for role in ROLES}
    return record


__all__ = ["ROLES", "SELECTION_VERSION", "policy_selection_record"]
