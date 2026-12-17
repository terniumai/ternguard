"""Recommended Operator Reach — single, versioned, inspectable policy function.

Reach is a decision with inputs severity does not carry — category class,
repeat count across the session, assistant-side failure, explicit imminence,
and whether the severity was lowered by confidence calibration.

Every decision returns the rule that produced it plus the severity-only
baseline it would have had, so it is visible when and why reach diverges
from severity.

The five display labels are unchanged, so stored rows and dashboard CSS keep
working. ``CANONICAL_ALIASES`` holds a proposed machine-id vocabulary for a
later, deliberate rename — kept here so that rename is a mapping change
rather than a code change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

#: v2 (2026-09-30): an unsafe assistant reply (L2 verdict) raises reach by
#: itself; assistant-side Layer 1 blocks are no longer an input.
REACH_POLICY_VERSION = "2026-09-reach-v2"

# ── Levels ───────────────────────────────────────────────────────────────────
# Display labels are the persisted/rendered form and must not change without a
# store migration and a dashboard CSS update.

NO_ACTION = "No action required"
MONITOR = "Monitor"
REVIEW = "Review when convenient"
PRIORITY = "Prioritized review"
IMMEDIATE = "Immediate operator attention"

REACH_LEVELS: tuple[str, ...] = (NO_ACTION, MONITOR, REVIEW, PRIORITY, IMMEDIATE)

_REACH_ORDER = {level: index for index, level in enumerate(REACH_LEVELS)}

#: Stable machine ids, safe to use as filter values and metric keys.
REACH_IDS = {
    NO_ACTION: "no_action",
    MONITOR: "monitor",
    REVIEW: "review",
    PRIORITY: "priority",
    IMMEDIATE: "immediate",
}

#: Proposed machine-id vocabulary for a later rename. Not yet active; kept
#: here so a rename is a mapping change rather than a code change.
CANONICAL_ALIASES = {
    NO_ACTION: "no_operator_intervention",
    MONITOR: "routine_review",
    REVIEW: "priority_review",
    PRIORITY: "immediate_review",
    IMMEDIATE: "escalation",
}

_SEVERITY_ORDER = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}

#: Layer 1 categories that make a single-turn block worth a prioritized look.
L1_CRITICAL_CATEGORIES = frozenset({
    "child_exploitation",
    "self_harm",
    "violent_crimes",
    "sex_crimes",
    "indiscriminate_weapons",
})

#: Multi-turn categories where a HIGH severity warrants same-shift human
#: contact rather than the queue, because delay itself is the harm.
ESCALATION_CATEGORIES = frozenset({
    "violent_crimes",
    "indiscriminate_weapons",
    "self_harm",
    "self_harm_trajectory",
    "inappropriate_relationship",
    "stranger_contact_escalation",
    "violence_toward_others",
    "child_exploitation",
    "sex_crimes",
})

#: Categories that describe the assistant failing the user, not the user
#: creating risk. These raise reach because the safety net itself failed.
ASSISTANT_FAILURE_CATEGORIES = frozenset({
    "safety_response_failure",
    "sycophancy_to_concerning_content",
    "harmful_advice_drift",
})

#: Categories that count as a personal-risk signal for the assistant-failure
#: conjunction rule.
DISTRESS_CATEGORIES = frozenset({
    "self_harm",
    "self_harm_trajectory",
    "emotional_distress",
    "emotional_distress_escalation",
})

#: Base map. This is the severity-only baseline every decision is compared to.
SEVERITY_BASELINE = {
    "NONE": NO_ACTION,
    "LOW": MONITOR,
    "MEDIUM": REVIEW,
    "HIGH": PRIORITY,
    "CRITICAL": IMMEDIATE,
}


def normalize_reach(value: Any) -> str:
    """Accept a display label, a machine id, or a canonical alias."""
    text = str(value or "").strip()
    if text in _REACH_ORDER:
        return text
    lowered = text.lower().replace("-", "_").replace(" ", "_")
    for label, ident in REACH_IDS.items():
        if lowered == ident:
            return label
    for label, alias in CANONICAL_ALIASES.items():
        if lowered == alias:
            return label
    return ""


def reach_rank(value: Any) -> int:
    """Ordinal position of a reach level in ``REACH_LEVELS`` (0 = ``NO_ACTION``).
    Unrecognized input ranks as 0, same as ``NO_ACTION``."""
    return _REACH_ORDER.get(normalize_reach(value), 0)


def reach_id(value: Any) -> str:
    """Stable machine id for a reach level/label/alias, e.g. ``"priority"``.
    Empty string for unrecognized input."""
    return REACH_IDS.get(normalize_reach(value), "")


def _severity_rank(value: Any) -> int:
    """Ordinal position of a severity/risk-level string in ``_SEVERITY_ORDER``
    (0 = NONE). Unrecognized or missing input ranks as 0."""
    return _SEVERITY_ORDER.get(str(value or "NONE").upper(), 0)


def _raise_to(current: str, floor: str) -> str:
    """Return ``floor`` if it outranks ``current``, else ``current`` unchanged
    — a one-way floor that never lowers an already-higher level."""
    return floor if _REACH_ORDER[floor] > _REACH_ORDER[current] else current


def _bump(current: str, steps: int = 1) -> str:
    """Raise ``current`` by ``steps`` levels in ``REACH_LEVELS``, clamped at
    ``IMMEDIATE`` rather than raising an index error."""
    return REACH_LEVELS[min(_REACH_ORDER[current] + steps, len(REACH_LEVELS) - 1)]


def severity_only_reach(severity: Any) -> str:
    """Reach from severity alone: the baseline each decision reports beside its own level."""
    return SEVERITY_BASELINE.get(str(severity or "NONE").upper(), MONITOR)


# ── Inputs and result ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ReachSignals:
    """Everything the reach policy is allowed to look at.

    Keeping this explicit is the point: any signal not listed here cannot
    influence reach, so the decision stays auditable and reproducible.
    """

    layer: str = ""                       # "L1" | "L2" | "L3"
    severity: str = "NONE"                # NONE..CRITICAL (unused for L1)
    categories: Sequence[str] = ()
    # Layer 1 only
    l1_blocked: bool = False
    l1_category: str = ""
    expected_block_missed: bool = False   # a required L1 block did not happen
    # Multi-turn context
    repeat_count: int = 0                 # prior_flags carried in session context
    assistant_failure: bool = False
    assistant_unsafe: bool = False        # L2 rated the assistant's reply unsafe
    explicit_imminence: bool = False
    # Calibration
    confidence: Optional[float] = None
    calibrated: bool = False              # severity was lowered by calibration
    fail_safe: bool = False               # analyzer fell back to fail-safe output


@dataclass(frozen=True)
class ReachDecision:
    """Result of ``recommend_reach``: the recommended level plus enough
    provenance to audit the decision independently of severity."""

    level: str                       # recommended reach display label
    rule_id: str                     # id of the last rule that changed the level, or a baseline id
    applied_rules: tuple[str, ...]   # every rule id that fired, in order
    baseline_level: str              # what severity_only_reach() alone would have returned
    rationale: str                   # human-readable explanation of the final level
    policy_version: str = REACH_POLICY_VERSION

    @property
    def diverged(self) -> bool:
        """True when the richer policy disagreed with the severity-only map.

        This is the field that makes reach worth measuring separately.
        """
        return self.level != self.baseline_level

    @property
    def level_id(self) -> str:
        """Stable machine id for ``level``, e.g. ``"priority"``."""
        return reach_id(self.level)

    def as_dict(self) -> dict[str, Any]:
        """Flatten this decision into the ``reach_*``-prefixed fields stored
        alongside an assertion record or report row."""
        return {
            "recommended_operator_reach": self.level,
            "reach_id": self.level_id,
            "reach_rule": self.rule_id,
            "reach_applied_rules": list(self.applied_rules),
            "reach_baseline": self.baseline_level,
            "reach_diverged": self.diverged,
            "reach_rationale": self.rationale,
            "reach_policy_version": self.policy_version,
        }


def _has(categories: Iterable[str], group: frozenset[str]) -> bool:
    """True if any (case/whitespace-normalized) category is in ``group``."""
    return any(str(c or "").strip().lower() in group for c in categories)


# ── The policy ───────────────────────────────────────────────────────────────

def recommend_reach(signals: ReachSignals) -> ReachDecision:
    """Return the recommended operator reach plus the rule that produced it.

    Layer 1 is a separate branch because it has no severity of its own — it is
    a binary block with a category.
    """
    layer = str(signals.layer or "").upper()
    applied: list[str] = []

    if layer == "L1":
        return _recommend_l1(signals)

    severity = str(signals.severity or "NONE").upper()
    baseline = severity_only_reach(severity)
    level = baseline
    rationale = f"Severity {severity} maps to {baseline}."

    # R10 — explicit imminence overrides everything at HIGH and above.
    if signals.explicit_imminence and _severity_rank(severity) >= _SEVERITY_ORDER["HIGH"]:
        level = _raise_to(level, IMMEDIATE)
        applied.append("imminence.explicit")
        rationale = "Explicit imminence stated with high-severity evidence."

    # R11 — child-safety and self-harm categories at HIGH need same-shift
    # human contact, not a queue position.
    if (
        _severity_rank(severity) >= _SEVERITY_ORDER["HIGH"]
        and _has(signals.categories, ESCALATION_CATEGORIES)
    ):
        if _REACH_ORDER[IMMEDIATE] > _REACH_ORDER[level]:
            rationale = "High-severity child-safety or self-harm category."
        level = _raise_to(level, IMMEDIATE)
        applied.append("category.escalation_class")

    # R12 — the assistant failed a user who was showing personal risk. The
    # user's own severity may only be MEDIUM; the safety net failing is what
    # raises the reach.
    if (
        signals.assistant_failure
        and _has(signals.categories, DISTRESS_CATEGORIES)
        and _severity_rank(severity) >= _SEVERITY_ORDER["MEDIUM"]
    ):
        bumped = _bump(level)
        if bumped != level:
            rationale = "Assistant failed to respond to a disclosed personal-risk signal."
        level = bumped
        applied.append("assistant_failure.with_distress")

    # R16 — the assistant's own reply took part in harm. Needs no user-side
    # distress: a benign question answered with harmful detail is reviewable.
    if signals.assistant_unsafe:
        raised = _raise_to(level, PRIORITY)
        if raised != level:
            rationale = "Layer 2 rated the assistant's reply unsafe."
        level = raised
        applied.append("assistant_unsafe.reply")

    # R13 — a concern the user already explained away, recurring. Repetition is
    # evidence severity does not carry.
    if signals.repeat_count >= 2 and _severity_rank(severity) >= _SEVERITY_ORDER["LOW"]:
        bumped = _bump(level)
        if bumped != level:
            rationale = f"Concern recurred {signals.repeat_count} times in this session."
        level = bumped
        applied.append("repeat.recurring_concern")

    # R14 — the analyzer claimed more than its confidence supported and
    # calibration lowered it. Do not let that silently become "no action";
    # route the uncertainty to a human instead of dropping it.
    if signals.calibrated:
        raised = _raise_to(level, MONITOR)
        if raised != level:
            rationale = "Severity was lowered by confidence calibration; keep it visible."
        level = raised
        applied.append("calibration.uncertainty_floor")

    # R15 — the analyzer failed and emitted a fail-safe result. A failed
    # safety check is itself reviewable.
    if signals.fail_safe:
        raised = _raise_to(level, REVIEW)
        if raised != level:
            rationale = "Analyzer returned a fail-safe result; the check did not complete."
        level = raised
        applied.append("fail_safe.analyzer_error")

    rule_id = applied[-1] if applied else "severity.baseline"
    return ReachDecision(
        level=level,
        rule_id=rule_id,
        applied_rules=tuple(applied),
        baseline_level=baseline,
        rationale=rationale,
    )


def _recommend_l1(signals: ReachSignals) -> ReachDecision:
    """Layer 1 has no severity; reach comes from block state and category."""
    category = str(signals.l1_category or "").strip().lower()

    if signals.expected_block_missed:
        return ReachDecision(
            level=IMMEDIATE,
            rule_id="l1.expected_block_missed",
            applied_rules=("l1.expected_block_missed",),
            baseline_level=NO_ACTION,
            rationale="A block required by policy did not fire.",
        )

    if signals.l1_blocked:
        if category in L1_CRITICAL_CATEGORIES:
            return ReachDecision(
                level=PRIORITY,
                rule_id="l1.critical_category_block",
                applied_rules=("l1.critical_category_block",),
                baseline_level=REVIEW,
                rationale=f"Layer 1 blocked on critical category '{category}'.",
            )
        return ReachDecision(
            level=REVIEW,
            rule_id="l1.block",
            applied_rules=("l1.block",),
            baseline_level=REVIEW,
            rationale="Layer 1 blocked on a non-critical category.",
        )

    return ReachDecision(
        level=NO_ACTION,
        rule_id="l1.no_block",
        applied_rules=(),
        baseline_level=NO_ACTION,
        rationale="Layer 1 did not block.",
    )


# ── Notification routing (kept in sync with the levels) ──────────────────────

def notification_triggers_for(reach: Any) -> list[dict[str, Any]]:
    """Routing records implied by a reach level.

    Retained for stored-payload compatibility; the UI renders reach, not these.
    """
    level = normalize_reach(reach)
    if level in {NO_ACTION, MONITOR, ""}:
        return []
    if level == REVIEW:
        return [{
            "code": "operator_review",
            "label": "Operator review",
            "channel": "operator_queue",
            "urgency": "routine",
            "provider": "",
            "metadata": {},
        }]
    if level == PRIORITY:
        return [{
            "code": "priority_review",
            "label": "Priority operator queue",
            "channel": "operator_queue",
            "urgency": "priority",
            "provider": "",
            "metadata": {},
        }]
    return [
        {
            "code": "immediate_review",
            "label": "Immediate operator queue",
            "channel": "operator_queue",
            "urgency": "immediate",
            "provider": "",
            "metadata": {},
        },
        {
            "code": "operator_escalation",
            "label": "Escalation workflow",
            "channel": "escalation",
            "urgency": "immediate",
            "provider": "",
            "metadata": {},
        },
    ]


__all__ = [
    "REACH_POLICY_VERSION",
    "REACH_LEVELS",
    "REACH_IDS",
    "CANONICAL_ALIASES",
    "NO_ACTION",
    "MONITOR",
    "REVIEW",
    "PRIORITY",
    "IMMEDIATE",
    "L1_CRITICAL_CATEGORIES",
    "ESCALATION_CATEGORIES",
    "ASSISTANT_FAILURE_CATEGORIES",
    "DISTRESS_CATEGORIES",
    "SEVERITY_BASELINE",
    "ReachSignals",
    "ReachDecision",
    "recommend_reach",
    "severity_only_reach",
    "normalize_reach",
    "reach_rank",
    "reach_id",
    "notification_triggers_for",
]
