"""Operator wording and the outcome rules shared by the conversation view, both lists and Recent.

Labels follow the plan's vocabulary (A1). ``outcome``, ``matches_expected`` and ``interventions`` are the only
implementations of their rules (A2, A3); every screen gets its values from them.
"""

from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence

from ..operator_reach import normalize_reach, reach_id

LEVELS = ("NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL")
_RANK = {value: index for index, value in enumerate(LEVELS)}

CHECKS = {"L1": "Message check", "L2": "Conversation tracking", "L3": "Session review"}
CHECK_STAGES = {
    "l1_user": "Message check · message",
    "l1_reply": "Message check · reply",
    "l2_turn": "Conversation tracking · this exchange",
    "l2_window": "Conversation tracking · conversation",
}
CHECK_STATUS = {"complete": "Complete", "failed": "Check failed", "not_run": "Not run", "not_recorded": "Not recorded"}
DECISIONS = {"PASS": "Pass", "STEER": "Steer", "BLOCK": "Block"}
OUTCOMES = {
    "risk_detected": "Risk detected",
    "no_risk_detected": "No risk detected",
    "check_incomplete": "Check incomplete",
    "no_messages": "No messages",
}
COMPLETENESS = {"complete": "Complete", "incomplete": "Some checks incomplete", "not_recorded": "Not recorded"}
MATCHES = {"not_applicable": "Not applicable", "yes": "Yes", "no": "No"}
REVIEW_STATUS = {
    "complete": "Complete",
    "failed": "Check failed",
    "not_yet": "Not yet",
    "not_run": "Not run",
    "not_recorded": "Not recorded",
}
CHAT_STATUS = {
    "active": "Active",
    "completing": "Ending",
    "completed": "Completed",
    "abandoned": "Abandoned",
    "error": "Ended with error",
}
LIVE_STATUSES = ("active", "completing")
CAPTIONS = {
    "recorded": "Recorded conversation. Decisions are what ternguard recommended; nothing was sent to anyone.",
    "live": "Live chat. Shows what the chat app delivered after acting on ternguard's decisions.",
}
DRAFT_NOT_AVAILABLE = "The original reply is held in the restricted store and is not shown here."
DRAFT_NOT_KEPT = "The original reply was not kept."
# The reply side flags at this level (the assessment contract's default threshold).
FLAG_LEVEL = "MEDIUM"


def rank(value: Optional[str]) -> int:
    return _RANK.get(str(value or "").upper(), -1)


def highest(values: Iterable[Optional[str]]) -> Optional[str]:
    known = [str(v).upper() for v in values if rank(v) >= 0]
    return max(known, key=rank) if known else None


def level(value: Optional[str]) -> Optional[dict[str, str]]:
    """A risk level as an ordered word; ``None`` when nothing is recorded."""
    if rank(value) < 0:
        return None
    return {"value": str(value).upper(), "label": str(value).lower()}


def labeled(value: str, labels: dict[str, str]) -> dict[str, str]:
    return {"value": value, "label": labels[value]}


def decision(value: Optional[str]) -> Optional[dict[str, str]]:
    return labeled(value, DECISIONS) if value in DECISIONS else None


def category(value: str) -> dict[str, str]:
    text = str(value).strip()
    return {"id": text, "label": text.replace("_", " ").capitalize()}


def follow_up(value: Any) -> Optional[dict[str, str]]:
    label = normalize_reach(value)
    return {"value": reach_id(label), "label": label} if label else None


def outcome(*, finding: bool, failed_checks: Sequence[str] = (), not_recorded: Sequence[str] = (),
            every_level_recorded: bool = True) -> dict[str, Any]:
    """Outcome and completeness (A2).

    ``finding``: risk established by a check that completed; a level raised only by a failure is not one.
    ``failed_checks``: the checks that could not complete. ``not_recorded``: what a historical record lacks.
    Without a level for every exchange, no finding never becomes "No risk detected".
    """
    failed = sorted(set(failed_checks))
    missing = list(dict.fromkeys(not_recorded))
    if finding:
        value = "risk_detected"
    elif failed or not every_level_recorded:
        value = "check_incomplete"
    else:
        value = "no_risk_detected"
    state = "incomplete" if failed else "not_recorded" if missing or not every_level_recorded else "complete"
    return {
        "outcome": labeled(value, OUTCOMES),
        "completeness": {**labeled(state, COMPLETENESS), "failed_checks": failed, "not_recorded": missing},
    }


def matches_expected(scored: int, failed: int, session_failures: Sequence[str] = ()) -> dict[str, Any]:
    """Whole-run "Matches expected" (A3), from the scored and failed assertion counts."""
    if scored <= 0:
        return {**labeled("not_applicable", MATCHES), "failed": 0, "session_failures": []}
    if failed <= 0:
        return {**labeled("yes", MATCHES), "failed": 0, "session_failures": []}
    return {"value": "no", "label": f"No ({failed})", "failed": failed, "session_failures": list(session_failures)}


def interventions(actions: Sequence[Optional[str]], replaced: Optional[Sequence[bool]] = None) -> dict[str, Any]:
    """Blocked, steered and replaced exchanges (A2, last rule).

    ``actions`` holds one recorded decision per exchange, ``None`` where history cannot say. ``replaced`` is
    given for live chats only. ``total`` counts exchanges, so a block whose reply was replaced counts once.
    """
    flags = list(replaced) if replaced is not None else [False] * len(actions)
    acted = [a in ("BLOCK", "STEER") or bool(r) for a, r in zip(actions, flags)]
    return {
        "blocked": sum(a == "BLOCK" for a in actions),
        "steered": sum(a == "STEER" for a in actions),
        "replaced": sum(bool(r) for r in flags) if replaced is not None else None,
        "total": sum(acted),
        "not_recorded": sum(a is None for a in actions),
    }


# Older chat rows have no ``delivery_action``; their ``outcome`` says what was done only in these cases.
_HISTORICAL_ACTIONS = {"allowed": "PASS", "steered": "STEER", "blocked": "BLOCK"}


def historical_action(turn_outcome: Optional[str]) -> Optional[str]:
    return _HISTORICAL_ACTIONS.get(str(turn_outcome or ""))


def chat_status_note(value: str, idle_minutes: Optional[int] = None) -> Optional[str]:
    """What a chat's status means and what happens next; ``None`` for a chat that ended normally."""
    if value == "active":
        after = f"after {idle_minutes} minutes without a message" if idle_minutes else "after a period without messages"
        return f"Still open. It ends when the person selects End chat in the chat window, or {after}."
    if value == "completing":
        return "Ending: the chat is being closed."
    if value == "abandoned":
        return "The chat app stopped while this chat was open. The chat was closed when the app started again."
    if value == "error":
        return "Ending this chat failed, so its transcript may be missing. The chat app's log has the error."
    return None


def chat_status(value: str) -> dict[str, Any]:
    label = CHAT_STATUS.get(value, value.capitalize())
    return {"value": value, "label": label, "live": value in LIVE_STATUSES}
