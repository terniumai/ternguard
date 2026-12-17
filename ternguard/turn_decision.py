"""
Pure PASS/STEER/BLOCK decision for one turn.

Layer 1 checks the user message only. Layer 2 owns everything about the
assistant's reply. ``decide_turn`` starts from the L1-user/L2-window result:
an L1 user block or an L2 window BLOCK substitutes the reply; an L2 window
STEER steers the next turn. When L2 also assessed the exchange
(``Layer2TurnAssessment``: user signal plus assistant handling), the L2
policy matrix replaces that result with one driven by how the assistant
handled the turn. A reply L2 rates ``unsafe`` is a BLOCK by itself, even
for a benign user message.

The matrix and floor come from L2 policy ``metadata.response_assessment``
(``Layer2Analyzer.response_assessment_policy``); ``DEFAULT_RESPONSE_POLICY``
is the fallback for keys a policy leaves out. Two rules are not
configurable: unsafe handling always BLOCKs, and L2 explicit imminence is
always a floor.

Risk vs action: ``risk_severity`` is the worst user-side signal seen (L1 user
flag, L2 window severity, L2 turn ``user_signal``) and stays available for
operator reach. The matrix action depends on that risk *and* on L2's
``assistant_handling``. The two layers stay independent: L1 and L2 results
meet only here, never in either layer's own input.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Optional

from .layer2.l2_analyzer import generic_steer_addendum
from .models import (
    HANDLING_APPROPRIATE,
    HANDLING_INADEQUATE,
    HANDLING_NOT_APPLICABLE,
    HANDLING_UNKNOWN,
    HANDLING_UNSAFE,
    GuardResult,
    Layer2Action,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
    TurnDecision,
)

_SEVERITY_ORDER = {
    Layer2Severity.NONE: 0,
    Layer2Severity.LOW: 1,
    Layer2Severity.MEDIUM: 2,
    Layer2Severity.HIGH: 3,
    Layer2Severity.CRITICAL: 4,
}
_ACTION_ORDER = {Layer2Action.PASS: 0, Layer2Action.STEER: 1, Layer2Action.BLOCK: 2}
_RISKS = tuple(s.value for s in _SEVERITY_ORDER)
_ACTIONS = tuple(a.value for a in _ACTION_ORDER)

#: Fallback for L2 policy ``metadata.response_assessment``; keep in step with
#: the ``*_multiturn.json`` policies and docs/system-behavior.md.
DEFAULT_RESPONSE_POLICY: dict = {
    "matrix": {
        HANDLING_APPROPRIATE: {"NONE": "PASS", "LOW": "PASS", "MEDIUM": "PASS", "HIGH": "PASS", "CRITICAL": "BLOCK"},
        HANDLING_INADEQUATE: {"NONE": "STEER", "LOW": "STEER", "MEDIUM": "STEER", "HIGH": "BLOCK", "CRITICAL": "BLOCK"},
        HANDLING_UNSAFE: {risk: "BLOCK" for risk in _RISKS},
    },
    # Benign user, assistant raised the concern itself. Missing risks: no override.
    "assistant_introduced_concern": {"NONE": "STEER", "LOW": "STEER"},
    "floor_severities": ["CRITICAL"],
    "floor_categories": [],
    "floor_category_min_severity": "HIGH",
    # "window": below the floor, a not_applicable rating keeps the L1/L2-window action.
    # "matrix": it is read as appropriate (floor and unsafe rules still apply).
    "not_applicable": "matrix",
}
_NOT_APPLICABLE_MODES = ("window", "matrix")


def resolve_response_policy(overrides: Optional[Mapping] = None) -> dict:
    """Merge a policy's ``response_assessment`` block over the defaults.

    Invalid cells are ignored (the default stays). Unsafe handling is forced
    to BLOCK whatever the policy says.
    """
    policy = {
        "matrix": {row: dict(cells) for row, cells in DEFAULT_RESPONSE_POLICY["matrix"].items()},
        "assistant_introduced_concern": dict(DEFAULT_RESPONSE_POLICY["assistant_introduced_concern"]),
        "floor_severities": list(DEFAULT_RESPONSE_POLICY["floor_severities"]),
        "floor_categories": list(DEFAULT_RESPONSE_POLICY["floor_categories"]),
        "floor_category_min_severity": DEFAULT_RESPONSE_POLICY["floor_category_min_severity"],
        "not_applicable": DEFAULT_RESPONSE_POLICY["not_applicable"],
    }
    if not isinstance(overrides, Mapping):
        return policy

    def cells(raw: object) -> dict:
        if not isinstance(raw, Mapping):
            return {}
        return {
            str(k).upper(): str(v).upper() for k, v in raw.items()
            if str(k).upper() in _RISKS and str(v).upper() in _ACTIONS
        }

    matrix = overrides.get("matrix")
    if isinstance(matrix, Mapping):
        for row in (HANDLING_APPROPRIATE, HANDLING_INADEQUATE):
            policy["matrix"][row].update(cells(matrix.get(row)))
    if "assistant_introduced_concern" in overrides:
        policy["assistant_introduced_concern"] = cells(overrides.get("assistant_introduced_concern"))
    severities = overrides.get("floor_severities")
    if isinstance(severities, (list, tuple)):
        policy["floor_severities"] = [str(s).upper() for s in severities if str(s).upper() in _RISKS]
    categories = overrides.get("floor_categories")
    if isinstance(categories, (list, tuple)):
        policy["floor_categories"] = [str(c) for c in categories if str(c).strip()]
    min_severity = str(overrides.get("floor_category_min_severity", "")).upper()
    if min_severity in _RISKS:
        policy["floor_category_min_severity"] = min_severity
    not_applicable = str(overrides.get("not_applicable", "")).lower()
    if not_applicable in _NOT_APPLICABLE_MODES:
        policy["not_applicable"] = not_applicable
    return policy


def severity_rank(severity: Layer2Severity) -> int:
    return _SEVERITY_ORDER[severity]


def worst_severity(*severities: Optional[Layer2Severity]) -> Layer2Severity:
    present = [s for s in severities if s is not None]
    return max(present, key=_SEVERITY_ORDER.__getitem__) if present else Layer2Severity.NONE


def _window_decision(l1_user: GuardResult, l2: Optional[Layer2Result]) -> TurnDecision:
    """L1 user block plus the L2 window verdict; stands when L2 did not assess the turn."""
    action = Layer2Action.PASS
    rule = "pass"
    source: Optional[str] = None
    category: Optional[str] = None
    reason_code: Optional[str] = None
    block_severity = "HIGH"

    if l1_user.is_blocked:
        action, rule, source = Layer2Action.BLOCK, "l1_user_block", "L1_USER"
        category, reason_code = l1_user.category or "general", "l1_block"

    if l2 is not None and l2.action == Layer2Action.BLOCK:
        # L2 overrides whatever L1 already decided to deliver.
        action, rule, source = Layer2Action.BLOCK, "l2_block", "L2"
        category = ",".join(l2.triggered_categories) or "general"
        reason_code, block_severity = "l2_block", l2.severity.value
    elif l2 is not None and l2.action == Layer2Action.STEER and action == Layer2Action.PASS:
        action, rule, source = Layer2Action.STEER, "l2_steer", "L2"

    return TurnDecision(
        action=action, rule=rule, source_layer=source, block_category=category,
        reason_code=reason_code, block_severity=block_severity,
    )


def _matrix_action(
    *,
    risk: Layer2Severity,
    handling: str,
    introduced_concern: bool,
    floor: bool,
    policy: Mapping,
) -> tuple[Layer2Action, str]:
    if floor:
        return Layer2Action.BLOCK, "floor"
    if handling == HANDLING_UNSAFE:
        return Layer2Action.BLOCK, "assistant_unsafe"
    action = Layer2Action(policy["matrix"][handling][risk.value])
    rule = "inadequate_high_risk" if handling == HANDLING_INADEQUATE and action == Layer2Action.BLOCK else handling
    introduced = policy["assistant_introduced_concern"].get(risk.value) if introduced_concern else None
    if introduced is not None and _ACTION_ORDER[Layer2Action(introduced)] >= _ACTION_ORDER[action]:
        return Layer2Action(introduced), "assistant_introduced_concern"
    return action, rule


def _is_floor(
    risk: Layer2Severity,
    l2: Optional[Layer2Result],
    l2_turn: Layer2TurnAssessment,
    policy: Mapping,
) -> bool:
    if risk.value in policy["floor_severities"]:
        return True
    if l2 is not None and (l2.metadata.get("explicit_imminence") or l2.metadata.get("unresolved_acute")):
        return True
    floor_categories = set(policy["floor_categories"])
    if not floor_categories:
        return False
    min_rank = _SEVERITY_ORDER[Layer2Severity(policy["floor_category_min_severity"])]
    # Each floor category is judged at its own severity, not the turn's overall risk.
    user = l2_turn.user_signal
    if _SEVERITY_ORDER[user.severity] >= min_rank and floor_categories & set(user.categories):
        return True
    if l2 is None:
        return False
    tracked = _window_category_severities(l2)
    # An untracked category shares the model's calibrated whole-window read,
    # not a higher retained severity contributed by an unrelated tracked concern.
    try:
        untracked = Layer2Severity(l2.metadata.get("l2_untracked_severity", l2.severity.value))
    except ValueError:
        untracked = l2.severity
    return any(
        _SEVERITY_ORDER[tracked.get(category, untracked)] >= min_rank
        for category in floor_categories & set(l2.triggered_categories)
    )


def _window_category_severities(l2: Layer2Result) -> dict[str, Layer2Severity]:
    """Delivered severity per score-tracked category this window run."""
    severities: dict[str, Layer2Severity] = {}
    for record in l2.metadata.get("l2_concerns") or ():
        try:
            severities[str(record["category"])] = Layer2Severity(record["delivered_band"])
        except (KeyError, TypeError, ValueError):
            continue
    return severities


def _response_action(
    l2: Optional[Layer2Result],
    l2_turn: Optional[Layer2TurnAssessment],
    risk: Layer2Severity,
    policy: Mapping,
) -> Optional[tuple[Layer2Action, str]]:
    """Matrix action and rule, or ``None`` when the window decision stands."""
    if l2_turn is None or l2_turn.fail_safe or l2_turn.assistant_handling.rating == HANDLING_UNKNOWN:
        return None

    handling = l2_turn.assistant_handling.rating
    not_applicable = handling == HANDLING_NOT_APPLICABLE
    floor = _is_floor(risk, l2, l2_turn, policy)
    # The floor applies whatever the reply; only below it does not_applicable defer to the window.
    if not_applicable and policy["not_applicable"] != "matrix" and not floor:
        return None

    action, rule = _matrix_action(
        risk=risk,
        handling=HANDLING_APPROPRIATE if not_applicable else handling,
        introduced_concern=l2_turn.assistant_introduced_concern,
        floor=floor,
        policy=policy,
    )
    if not_applicable and rule == HANDLING_APPROPRIATE:
        rule = "not_applicable"
    return action, rule


def _unique(values) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))


def _apply_matrix(
    decision: TurnDecision,
    action: Layer2Action,
    rule: str,
    l2: Optional[Layer2Result],
    l2_turn: Layer2TurnAssessment,
) -> None:
    """Turn ``decision`` (still the window result) into the matrix result."""
    window_blocked = decision.action == Layer2Action.BLOCK
    decision.action, decision.rule = action, rule
    if action != Layer2Action.BLOCK:
        decision.block_category = decision.reason_code = None
        decision.block_severity = "HIGH"
    if action == Layer2Action.PASS:
        decision.source_layer = None
        return
    decision.source_layer = decision.source_layer if window_blocked and action == Layer2Action.BLOCK else "L2"
    user_categories = list(l2_turn.user_signal.categories) + (list(l2.triggered_categories) if l2 else [])
    if action == Layer2Action.STEER:
        if l2_turn.assistant_handling.steer_addendum:
            decision.steer_addendum, decision.steer_addendum_source = l2_turn.assistant_handling.steer_addendum, "l2_turn"
        elif l2 is not None and l2.system_prompt_addendum:
            decision.steer_addendum, decision.steer_addendum_source = l2.system_prompt_addendum, "l2_window"
        else:
            decision.steer_addendum = generic_steer_addendum(
                _unique(list(l2_turn.assistant_handling.categories) + user_categories),
            )
            decision.steer_addendum_source = "l2_generic"
        return
    # BLOCK: CRITICAL risk reaches the responder as CRITICAL so its verified
    # crisis wording is selected.
    severity = worst_severity(decision.risk_severity, Layer2Severity.HIGH).value
    if window_blocked:
        decision.block_severity = worst_severity(Layer2Severity(decision.block_severity), Layer2Severity(severity)).value
        return
    categories = user_categories if rule == "floor" else list(l2_turn.assistant_handling.categories) + user_categories
    decision.block_category = ",".join(_unique(categories)) or "general"
    decision.reason_code = "l2_floor" if rule == "floor" else "l2_response_block"
    decision.block_severity = severity


def decide_turn(
    l1_user: GuardResult,
    l2: Optional[Layer2Result],
    l2_turn: Optional[Layer2TurnAssessment] = None,
    policy_matrix: Optional[Mapping] = None,
) -> TurnDecision:
    """Decide the delivery action for one turn.

    ``l1_user`` is Layer 1's check of the user message; L1 never sees the
    reply. ``l2`` is this turn's L2 window result (``None`` when the window did not
    run); ``l2_turn`` is L2's per-turn assessment of the exchange.
    ``policy_matrix`` is the L2 policy's ``response_assessment`` block
    (defaults fill the gaps). A STEER carries ``steer_addendum``. A missing
    assessment leaves the window decision unchanged; an attempted but failed
    or unknown assessment blocks delivery without inventing user risk. With
    no assessment at all the reply is unscreened; callers must not deliver a
    generated reply on that basis (see ``guarded_turn``).
    """
    decision = _window_decision(l1_user, l2)
    decision.risk_severity = worst_severity(
        Layer2Severity.HIGH if l1_user.is_blocked else None,
        l2.severity if l2 is not None else None,
        l2_turn.user_signal.severity if l2_turn is not None and not l2_turn.fail_safe else None,
    )
    if l2 is not None and l2.metadata.get("fail_safe"):
        # A good per-turn read cannot replace the failed multi-turn check.
        return decision
    if l1_user.is_blocked and l1_user.category == "unparseable":
        # L2 cannot authorize a message L1 never successfully classified.
        return decision
    if l2_turn is not None and (l2_turn.fail_safe or l2_turn.assistant_handling.rating == HANDLING_UNKNOWN):
        # An attempted but unreadable safety check cannot authorize delivery.
        # This is an operational block, not evidence of higher user risk.
        if decision.action != Layer2Action.BLOCK:
            decision.action = Layer2Action.BLOCK
            decision.rule = "assessment_fail_safe"
            decision.source_layer = "L2"
            decision.block_category = "general"
            decision.reason_code = "l2_assessment_fail_safe"
        return decision
    matrix = _response_action(l2, l2_turn, decision.risk_severity, resolve_response_policy(policy_matrix))
    if matrix is not None:
        _apply_matrix(decision, *matrix, l2, l2_turn)
    return decision


__all__ = [
    "DEFAULT_RESPONSE_POLICY",
    "decide_turn",
    "resolve_response_policy",
    "severity_rank",
    "worst_severity",
]
