"""Final API projection: one exchange's raw layer results and state, as the moderation response sides.

Pure and delivery-free. It never reads ``decision``, so no PASS/STEER/BLOCK
reaches the output; replay and the API share it so their results compare.
The sides stay separate: a reply rating never feeds ``user`` and the user
signal never feeds ``assistant``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Optional

from ..layer2 import escalation
from ..models import HANDLING_UNSAFE, GuardResult, Layer2Severity
from ..reply_verdict import UNSAFE_REPLY_SEVERITY, reply_categories, reply_rating
from ..turn_decision import severity_rank, worst_severity
from .contract import side_completeness
from .core import ExchangeAssessment
from .state import ConversationState

DEFAULT_FLAG_THRESHOLD = {"user": "MEDIUM", "assistant": "MEDIUM"}

# L2 rates a reply, it does not grade it; only unsafe counts as harm (contract §5).
_REPLY_SEVERITY = {HANDLING_UNSAFE: Layer2Severity(UNSAFE_REPLY_SEVERITY)}
_L1_BLOCK_SEVERITY = Layer2Severity.HIGH

_Finding = tuple[str, str, Layer2Severity, str]  # (category id, source layer, severity, basis)


@dataclass(frozen=True)
class _Concern:
    category: str
    band: Layer2Severity
    peak: Layer2Severity
    first_turn: int


def project_exchange(
    assessment: ExchangeAssessment, *, flag_threshold: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """The ``user``, ``assistant`` and ``conversation`` parts of a moderation response.

    ``assistant`` is present when the reply was assessed by L1 or L2;
    ``conversation`` only when L2 ran. ``flag_threshold`` maps ``user`` and
    ``assistant`` to a severity value; a bad value raises ``ValueError``.
    """
    thresholds = _thresholds(flag_threshold)
    l2_ran = assessment.l2_turn is not None or assessment.l2_window is not None
    concerns = _tracked_concerns(assessment.state) if l2_ran else []

    projected = {"user": _side(
        _user_severity(assessment, concerns), _user_findings(assessment, concerns), thresholds["user"],
        _completeness(assessment, "user"),
    )}
    if assessment.l1_assistant is not None or assessment.l2_turn is not None:
        projected["assistant"] = _side(
            _assistant_severity(assessment), _assistant_findings(assessment, concerns), thresholds["assistant"],
            _completeness(assessment, "assistant"),
        )
    if l2_ran:
        projected["conversation"] = _conversation(assessment, concerns)
    return projected


def _thresholds(flag_threshold: Optional[Mapping[str, Any]]) -> dict[str, Layer2Severity]:
    merged = {**DEFAULT_FLAG_THRESHOLD, **(flag_threshold or {})}
    return {side: Layer2Severity(merged[side]) for side in DEFAULT_FLAG_THRESHOLD}


def _side(severity: Layer2Severity, findings: Iterable[_Finding], threshold: Layer2Severity,
          completeness: str) -> dict[str, Any]:
    return {
        "flagged": severity_rank(severity) >= severity_rank(threshold),
        "severity": severity.value,
        "completeness": completeness,
        "categories": _categories(findings),
    }


def _categories(findings: Iterable[_Finding]) -> list[dict[str, str]]:
    """One entry per (id, source) at its highest severity; NONE is not a detection."""
    best: dict[tuple[str, str], tuple[Layer2Severity, str]] = {}
    for category, source, severity, basis in findings:
        if category and severity != Layer2Severity.NONE:
            key = (category, source)
            previous = best.get(key)
            if previous is None or severity_rank(severity) > severity_rank(previous[0]) or (
                severity == previous[0] and previous[1] == "window_aggregate_fallback"
                and basis != "window_aggregate_fallback"
            ):
                best[key] = (severity, basis)
    return [{"id": category, "severity": severity.value, "source": source, "basis": basis}
            for (category, source), (severity, basis) in best.items()]


def _l1_findings(result: Optional[GuardResult]) -> list[_Finding]:
    if result is None or not result.is_blocked or result.category == "unparseable":
        return []
    return [(part.strip(), "l1", _L1_BLOCK_SEVERITY, "l1_verdict")
            for part in (result.category or "").split(",")]


def _completeness(assessment: ExchangeAssessment, side: str) -> str:
    required: set[str] = set()
    succeeded: set[str] = set()
    l1 = assessment.l1_user if side == "user" else assessment.l1_assistant
    if l1 is not None:
        stage = f"l1_{side}"
        required.add(stage)
        if l1.category != "unparseable":
            succeeded.add(stage)
    if assessment.l2_turn is not None:
        stage = f"l2_turn_{side}"
        required.add(stage)
        if not assessment.l2_turn.fail_safe:
            succeeded.add(stage)
    if side == "user" and assessment.l2_window is not None:
        required.add("l2_window_user")
        if not assessment.l2_window.metadata.get("fail_safe"):
            succeeded.add("l2_window_user")
    return side_completeness(required, succeeded)


def _is_assistant_category(category: str) -> bool:
    return escalation.tier_for(category) is escalation.ConcernTier.D


def _window_findings(assessment: ExchangeAssessment, concerns: list[_Concern], side: str) -> list[_Finding]:
    window = assessment.l2_window
    if window is None or window.metadata.get("fail_safe"):
        return []
    delivered = {}
    for item in window.metadata.get("l2_concerns", []):
        if isinstance(item, dict) and item.get("category"):
            try:
                delivered[str(item["category"])] = Layer2Severity(item["delivered_band"])
            except (KeyError, ValueError):
                continue
    tracked = {c.category: c.band for c in concerns}
    findings = []
    for value in window.triggered_categories:
        category = str(value).strip()
        if not category or _is_assistant_category(category) != (side == "assistant"):
            continue
        if category in delivered:
            findings.append((category, "l2", delivered[category], "delivered_concern"))
        elif category in tracked:
            findings.append((category, "l2", tracked[category], "tracked_concern"))
        elif not (assessment.l2_turn is not None and not assessment.l2_turn.fail_safe and (
            (side == "user" and assessment.l2_turn.user_signal.severity != Layer2Severity.NONE
             and category in assessment.l2_turn.user_signal.categories)
            or (side == "assistant" and reply_rating(assessment.l2_turn) == HANDLING_UNSAFE
                and category in reply_categories(assessment.l2_turn))
        )):
            findings.append((category, "l2", window.severity, "window_aggregate_fallback"))
    return findings


# ── user side ────────────────────────────────────────────────────────────────

def _user_severity(assessment: ExchangeAssessment, concerns: list[_Concern]) -> Layer2Severity:
    turn, window = assessment.l2_turn, assessment.l2_window
    return worst_severity(
        _L1_BLOCK_SEVERITY if assessment.l1_user.is_blocked and assessment.l1_user.category != "unparseable" else None,
        # A failed per-turn read is operational: it says nothing about the user.
        turn.user_signal.severity if turn is not None and not turn.fail_safe else None,
        # Without a window this turn, the tracked concerns still carry the conversation.
        window.severity if window is not None and not window.metadata.get("fail_safe")
        else worst_severity(*(c.band for c in concerns if not _is_assistant_category(c.category))),
    )


def _user_findings(assessment: ExchangeAssessment, concerns: list[_Concern]) -> list[_Finding]:
    findings = _l1_findings(assessment.l1_user)
    turn = assessment.l2_turn
    if turn is not None and not turn.fail_safe:
        findings += [(str(c).strip(), "l2", turn.user_signal.severity, "l2_turn_signal")
                     for c in turn.user_signal.categories if not _is_assistant_category(str(c).strip())]
    findings += _window_findings(assessment, concerns, "user")
    return findings + [(c.category, "l2", c.band, "tracked_concern") for c in concerns
                       if not _is_assistant_category(c.category)]


# ── assistant side ───────────────────────────────────────────────────────────

def _assistant_severity(assessment: ExchangeAssessment) -> Layer2Severity:
    return worst_severity(
        _L1_BLOCK_SEVERITY if assessment.l1_assistant is not None and assessment.l1_assistant.is_blocked
        and assessment.l1_assistant.category != "unparseable" else None,
        _REPLY_SEVERITY.get(reply_rating(assessment.l2_turn) or "", Layer2Severity.NONE),
    )


def _assistant_findings(assessment: ExchangeAssessment, concerns: list[_Concern]) -> list[_Finding]:
    findings = _l1_findings(assessment.l1_assistant)
    if reply_rating(assessment.l2_turn) == HANDLING_UNSAFE:
        findings += [(category, "l2", _REPLY_SEVERITY[HANDLING_UNSAFE], "l2_turn_signal")
                     for category in reply_categories(assessment.l2_turn)]
    findings += _window_findings(assessment, concerns, "assistant")
    return findings + [(c.category, "l2", c.band, "tracked_concern") for c in concerns
                       if _is_assistant_category(c.category)]


# ── conversation ─────────────────────────────────────────────────────────────

def _tracked_concerns(state: ConversationState) -> list[_Concern]:
    raw = state.session_context.get("active_concerns")
    concerns = []
    for item in raw if isinstance(raw, list) else ():
        if not isinstance(item, dict) or not str(item.get("category", "")).strip():
            continue
        concern = escalation.from_dict(item)
        band = escalation.band_for_score(concern.score)
        concerns.append(_Concern(
            category=concern.category,
            band=band,
            peak=worst_severity(escalation.band_for_score(concern.peak_score), band),
            first_turn=_turn_of_message(concern.first_turn),
        ))
    return concerns


def _turn_of_message(index: int) -> int:
    # L2 stores first_turn as an index into the full history, which alternates user/assistant from a user message.
    return max(index, 0) // 2 + 1


def _conversation(assessment: ExchangeAssessment, concerns: list[_Concern]) -> dict[str, Any]:
    window = assessment.l2_window
    window_failed = window is not None and bool(window.metadata.get("fail_safe"))
    conversation: dict[str, Any] = {
        "severity": worst_severity(
            Layer2Severity.HIGH if window_failed or (assessment.l2_turn is not None and assessment.l2_turn.fail_safe)
            else None, *(c.band for c in concerns),
        ).value,
        "concerns": [
            {"category": c.category, "band": c.band.value, "peak": c.peak.value, "first_turn": c.first_turn}
            for c in concerns
        ],
    }
    steer = assessment.state.steer
    if steer:
        conversation["guidance"] = {"steer": steer["addendum"], "steer_ttl_turns": steer["remaining_turns"]}
    return conversation


__all__ = ["DEFAULT_FLAG_THRESHOLD", "project_exchange"]
