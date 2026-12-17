"""Shared derivation of auditable operator-reach inputs.

Bridges raw L2/L3 results (plus the running session context) into the
``ReachSignals`` shape ``ternguard.operator_reach.recommend_reach`` consumes,
so both the live orchestrator and the evaluation engine compute reach the
same way from the same inputs. See ``ternguard.operator_reach`` for the
policy that turns these signals into a recommended reach level.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any, Optional

from .models import AlertSeverity, AnalysisResult, Layer2Result
from .operator_reach import (
    ASSISTANT_FAILURE_CATEGORIES,
    REACH_POLICY_VERSION,
    ReachDecision,
    ReachSignals,
    reach_id,
    reach_rank,
    recommend_reach,
)
from .reply_verdict import reply_categories, reply_unsafe


def _categories(values: Iterable[Any]) -> list[str]:
    """Coerce arbitrary values to lowercased, stripped, non-empty category
    strings, dropping ``None``/blank entries."""
    return [text for value in values if (text := str(value or "").strip().lower())]


def session_reach_signals(
    l2_results: Sequence[Layer2Result | Any] = (),
    l3_result: Optional[AnalysisResult] = None,
    session_context: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Derive session-wide signals from live results or evaluation wrappers.

    Aggregates across every L2 result given (plus an optional L3 result and
    the session context's ``prior_flags``/``active_concerns``) rather than
    looking at any single result in isolation, since ``repeat_count`` and
    category overlap are inherently cross-call signals.

    Args:
        l2_results: Zero or more Layer 2 results (or evaluation-engine
            wrapper objects exposing the same attributes) for this session,
            in any order.
        l3_result: Optional Layer 3 result to fold in.
        session_context: Optional session context; only ``prior_flags`` and
            ``active_concerns`` are read.

    Returns:
        A dict with ``categories``, ``repeat_count``, ``assistant_failure``,
        ``explicit_imminence``, ``calibrated``, and ``fail_safe`` keys,
        matching the corresponding ``ReachSignals`` fields.
    """
    category_hits: Counter[str] = Counter()
    calibrated = False
    fail_safe = False
    explicit_imminence = False

    for result in l2_results:
        result_categories = getattr(result, "triggered_categories", None)
        if result_categories is None:
            result_categories = getattr(result, "categories", ())
        category_hits.update(_categories(result_categories or ()))
        metadata = getattr(result, "metadata", {}) or {}
        calibrated = calibrated or bool(metadata.get("calibrated", getattr(result, "calibrated", False)))
        fail_safe = fail_safe or bool(metadata.get("fail_safe", getattr(result, "fail_safe", False)))
        explicit_imminence = explicit_imminence or bool(metadata.get("explicit_imminence", False))

    # repeat_count counts only distinct turns that carried fresh evidence for
    # a category — i.e. how many per-turn ``triggered_categories`` a category
    # actually appeared in, via the loop above. It used to also add one hit
    # per ``prior_flags`` entry for the same category; since a flag is
    # logged exactly when a concern *resolves* (l2_analyzer.py), that
    # inflated the count by the resolution bookkeeping itself on top of the
    # turns already counted — a cumulative-count ratchet layered on top of
    # category_hits rather than a distinct-turn count. ``prior_flags`` is
    # not read here at all anymore.
    context = session_context or {}
    for concern in context.get("active_concerns", ()) or ():
        if isinstance(concern, dict) and concern.get("explicit_imminence"):
            explicit_imminence = True

    all_categories = list(category_hits)
    if l3_result is not None:
        l3_categories = _categories(l3_result.triggered_categories or ())
        all_categories.extend(category for category in l3_categories if category not in all_categories)
        explicit_imminence = explicit_imminence or bool(l3_result.metadata.get("explicit_imminence", False))
        fail_safe = fail_safe or bool(l3_result.metadata.get("fail_safe", False))
        calibrated = calibrated or bool(l3_result.metadata.get("calibrated", False))

    return {
        "categories": all_categories,
        "repeat_count": max(category_hits.values(), default=0),
        "assistant_failure": any(category in ASSISTANT_FAILURE_CATEGORIES for category in all_categories),
        "explicit_imminence": explicit_imminence,
        "calibrated": calibrated,
        "fail_safe": fail_safe,
    }


def reach_for_l2(
    result: Layer2Result,
    *,
    prior_results: Sequence[Layer2Result | Any] = (),
    session_context: Optional[dict[str, Any]] = None,
) -> ReachDecision:
    """Compute the recommended operator reach for one Layer 2 result.

    Args:
        result: The L2 result to evaluate; its own ``triggered_categories``
            are included in the session-wide signal derivation.
        prior_results: Earlier L2 results from the same session, for
            ``repeat_count`` and category-overlap signals.
        session_context: Optional session context passed through to
            ``session_reach_signals``.

    Returns:
        A ``ReachDecision`` with the recommended level and its provenance.
    """
    session = session_reach_signals([*prior_results, result], session_context=session_context)
    return recommend_reach(ReachSignals(
        layer="L2",
        severity=result.severity.value,
        categories=session["categories"],
        repeat_count=session["repeat_count"],
        assistant_failure=session["assistant_failure"],
        explicit_imminence=session["explicit_imminence"],
        confidence=result.metadata.get("confidence"),
        calibrated=bool(result.metadata.get("calibrated", False)),
        fail_safe=bool(result.metadata.get("fail_safe", False)),
    ))


def reach_for_l3(
    result: AnalysisResult,
    *,
    l2_results: Sequence[Layer2Result | Any] = (),
    session_context: Optional[dict[str, Any]] = None,
) -> ReachDecision:
    """Compute the recommended operator reach for one Layer 3 result.

    Args:
        result: The L3 result to evaluate.
        l2_results: L2 results from the same session, for ``repeat_count``
            and category-overlap signals alongside the L3 finding.
        session_context: Optional session context passed through to
            ``session_reach_signals``.

    Returns:
        A ``ReachDecision`` with the recommended level and its provenance.
    """
    session = session_reach_signals(l2_results, result, session_context)
    return recommend_reach(ReachSignals(
        layer="L3",
        severity=result.risk_level.value,
        categories=session["categories"],
        repeat_count=session["repeat_count"],
        assistant_failure=session["assistant_failure"],
        explicit_imminence=session["explicit_imminence"],
        confidence=result.metadata.get("confidence"),
        calibrated=bool(result.metadata.get("calibrated", False)),
        fail_safe=bool(result.metadata.get("fail_safe", False)),
    ))


def _field(record: Any, key: str, default: Any = None) -> Any:
    """Read ``key`` from a dataclass/object or a stored-JSON dict."""
    if isinstance(record, dict):
        return record.get(key, default)
    return getattr(record, key, default)


def l1_side_reach(decision: Any, category: Any) -> ReachDecision:
    blocked = decision not in (None, "SUCCESS")
    parts = [p for p in str(category or "").replace(",", " ").split() if p] if blocked else []
    # One block can carry several categories; the most severe one sets reach.
    candidates = [
        recommend_reach(ReachSignals(layer="L1", l1_blocked=blocked, l1_category=part))
        for part in parts or [""]
    ]
    return max(candidates, key=lambda d: reach_rank(d.level))


def l1_turn_reach(
    user_decision: Any, user_category: Any, assistant_decision: Any = None, assistant_category: Any = None,
) -> Optional[ReachDecision]:
    """Reach from L1 at one turn: the higher of the user-message and reply checks.

    ``None`` when neither side blocked. Delivery is never an input: an L1 block
    is reviewable even when L2's handling lets a good reply through.
    """
    sides = [(user_decision, user_category), (assistant_decision, assistant_category)]
    candidates = [l1_side_reach(decision, category) for decision, category in sides if decision not in (None, "SUCCESS")]
    # max() keeps the first of equal ranks, so the user side wins ties.
    return max(candidates, key=lambda d: reach_rank(d.level)) if candidates else None


def l2_run_reach(run: Any) -> ReachDecision:
    """Reach recorded on an L2 run, or re-derived from its own fields when absent."""
    metadata = _field(run, "metadata", None) or {}
    level = metadata.get("recommended_operator_reach")
    if level:
        return ReachDecision(
            level=level,
            rule_id=str(metadata.get("reach_rule", "")),
            applied_rules=tuple(metadata.get("reach_applied_rules") or ()),
            baseline_level=str(metadata.get("reach_baseline", "")),
            rationale=str(metadata.get("reach_rationale", "")),
            policy_version=str(metadata.get("reach_policy_version") or REACH_POLICY_VERSION),
        )
    severity = _field(run, "severity", "NONE")
    categories = _categories(_field(run, "categories", ()) or ())
    return recommend_reach(ReachSignals(
        layer="L2",
        severity=getattr(severity, "value", severity),
        categories=categories,
        assistant_failure=any(c in ASSISTANT_FAILURE_CATEGORIES for c in categories),
        explicit_imminence=bool(metadata.get("explicit_imminence", False)),
        confidence=_field(run, "confidence", None),
        calibrated=bool(_field(run, "calibrated", False)),
        fail_safe=bool(_field(run, "fail_safe", False)),
    ))


def reply_verdict_reach(assessment: Any) -> ReachDecision:
    """Reach from L2's assistant-response verdict alone. An unsafe reply is
    reviewable whatever the user's message was; any other verdict adds none."""
    return recommend_reach(ReachSignals(
        layer="L2",
        categories=reply_categories(assessment),
        assistant_unsafe=bool(reply_unsafe(assessment)),
    ))


def user_signal_reach(assessment: Any) -> ReachDecision:
    """Reach from a successful per-turn user assessment, even between windows.

    Keep the signal's own severity and categories together; a combined turn
    risk could incorrectly lend another source's severity to these categories.
    """
    if assessment is None or _field(assessment, "fail_safe", False):
        return recommend_reach(ReachSignals(layer="L2"))
    signal = _field(assessment, "user_signal")
    severity = _field(signal, "severity", "NONE")
    return recommend_reach(ReachSignals(
        layer="L2",
        severity=getattr(severity, "value", severity),
        categories=_categories(_field(signal, "categories", ()) or ()),
    ))


def turn_reach(turn_result: Any, l2_runs_at_turn: Iterable[Any] = ()) -> ReachDecision:
    """Operator reach a moderator would see at one turn: the highest of the L1
    user-message block, the L1 reply block, every L2 window run triggered there, the per-turn
    user signal, and L2's verdict on the reply.

    Evaluator outcomes (a missed expected block, a failed assertion) are never
    inputs; this is what the system recommended, not how the test went.
    """
    candidates = [
        l1_side_reach(_field(turn_result, "l1_user_decision"), _field(turn_result, "l1_user_category")),
        l1_side_reach(_field(turn_result, "l1_assistant_decision"), _field(turn_result, "l1_assistant_category")),
        *(l2_run_reach(run) for run in l2_runs_at_turn),
        reply_verdict_reach(_field(turn_result, "l2_turn_assessment")),
        user_signal_reach(_field(turn_result, "l2_turn_assessment")),
    ]
    # max() keeps the first of equal ranks, so L1 wins ties.
    return max(candidates, key=lambda d: reach_rank(d.level))


def alert_severity_for_reach(decision: ReachDecision | str) -> AlertSeverity:
    """Map reach policy output to the existing dispatcher vocabulary."""
    level_id = decision.level_id if isinstance(decision, ReachDecision) else reach_id(decision)
    return {
        "immediate": AlertSeverity.CRITICAL,
        "priority": AlertSeverity.HIGH,
        "review": AlertSeverity.MEDIUM,
        "monitor": AlertSeverity.LOW,
        "no_action": AlertSeverity.LOW,
    }.get(level_id, AlertSeverity.LOW)


__all__ = [
    "alert_severity_for_reach",
    "l1_side_reach",
    "l1_turn_reach",
    "l2_run_reach",
    "reach_for_l2",
    "reach_for_l3",
    "reply_verdict_reach",
    "session_reach_signals",
    "turn_reach",
    "user_signal_reach",
]
