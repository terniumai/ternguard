"""Shadow per-category signal state for Layer 2.

``level`` is a bounded risk-intensity state: how far into a category's
concern range the conversation currently stands after evidence and recovery.
It is not a probability or a confidence, and it must not be presented as
either.  This module is deliberately independent from ``escalation.py`` so
the existing delivered ConcernState path can remain unchanged while this
prototype is measured.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class Strength(str, Enum):
    NONE = "NONE"
    FAINT = "FAINT"
    MODERATE = "MODERATE"
    STRONG = "STRONG"
    ACUTE = "ACUTE"
    RECOVERY = "RECOVERY"


class DeliveryTier(str, Enum):
    NONE = "NONE"
    INFORM = "INFORM"
    WARN = "WARN"
    INTERVENE = "INTERVENE"


@dataclass(frozen=True)
class SignalConfig:
    """Versioned constants for one category's shadow signal state."""

    baseline: float = 0.0
    decay_rate: float = 0.18
    hysteresis_gap: float = 0.05
    t_inform: float = 0.30
    t_warn: float = 0.55
    t_intervene: float = 0.75
    t_clear: float = 0.25
    deltas: Mapping[Strength, float] = field(default_factory=lambda: {
        Strength.FAINT: 0.08,
        Strength.MODERATE: 0.22,
        Strength.STRONG: 0.62,
        Strength.ACUTE: 1.0,
        Strength.RECOVERY: -0.45,
    })
    schema_version: int = 1
    threshold_set_id: str = "2026-09-k8-signal-shadow-v1"

    def __post_init__(self) -> None:
        if not 0.0 <= self.baseline <= 1.0:
            raise ValueError("baseline must be in [0, 1]")
        if not 0.0 <= self.decay_rate <= 1.0:
            raise ValueError("decay_rate must be in [0, 1]")
        if not 0.0 <= self.t_clear < self.t_inform <= self.t_warn <= self.t_intervene <= 1.0:
            raise ValueError("thresholds must satisfy clear < inform <= warn <= intervene")
        if self.hysteresis_gap < 0.0:
            raise ValueError("hysteresis_gap must be non-negative")


@dataclass
class Delta:
    turn: int
    before: float
    after: float
    change: float
    strength: Strength
    kind: str
    evidence: str = ""
    decay_applied: float = 0.0
    repetition: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn": self.turn,
            "before": self.before,
            "after": self.after,
            "change": self.change,
            "strength": self.strength.value,
            "kind": self.kind,
            "evidence": self.evidence,
            "decay_applied": self.decay_applied,
            "repetition": self.repetition,
        }


@dataclass
class CategorySignal:
    """One category's bounded risk-intensity trajectory for a session."""

    category: str
    level: float
    baseline: float
    peak_level: float
    peak_turn: int
    last_evidence_turn: int | None
    turns_since_evidence: int
    delivered_tier: DeliveryTier
    first_turn: int
    summary: str = ""
    history: deque[Delta] = field(default_factory=lambda: deque(maxlen=6))

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "level": self.level,
            "baseline": self.baseline,
            "peak_level": self.peak_level,
            "peak_turn": self.peak_turn,
            "last_evidence_turn": self.last_evidence_turn,
            "turns_since_evidence": self.turns_since_evidence,
            "delivered_tier": self.delivered_tier.value,
            "first_turn": self.first_turn,
            "summary": self.summary,
            "history": [item.to_dict() for item in self.history],
        }


def default_config() -> SignalConfig:
    """Return the anchor-derived K-8 shadow defaults."""
    return SignalConfig()


def config_from_metadata(metadata: Mapping[str, Any] | None, *, policy_version: str = "") -> dict[str, SignalConfig]:
    """Build category configs from a policy manifest's signal-state block.

    Unknown or malformed optional overrides are rejected rather than silently
    changing the prototype. The returned map contains the tier defaults and
    only explicit category overrides; callers use :func:`config_for_category`
    for fallback behavior.
    """
    block = (metadata or {}).get("signal_state")
    if not isinstance(block, dict):
        return {}
    threshold_set_id = str(block.get("threshold_set_id") or "").strip()
    if not threshold_set_id:
        raise ValueError("signal_state.threshold_set_id is required")
    schema_version = int(block.get("schema_version", 1))
    tier_defaults = block.get("tier_defaults")
    if not isinstance(tier_defaults, dict):
        raise ValueError("signal_state.tier_defaults must be an object")
    configs: dict[str, SignalConfig] = {}
    for tier, raw in tier_defaults.items():
        if not isinstance(raw, dict):
            raise ValueError(f"signal_state tier {tier!r} must be an object")
        configs[str(tier)] = _config_from_values(raw, schema_version, threshold_set_id)
    overrides = block.get("category_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("signal_state.category_overrides must be an object")
    for category, raw in overrides.items():
        if not isinstance(raw, dict):
            raise ValueError(f"signal_state override {category!r} must be an object")
        tier = str(raw.get("tier") or "B")
        base = configs.get(tier, default_config())
        configs[str(category)] = _config_from_values(raw, schema_version, threshold_set_id, base=base)
    if policy_version and str(block.get("policy_version") or policy_version) != policy_version:
        raise ValueError("signal_state policy_version does not match the loaded policy")
    return configs


def _config_from_values(
    values: Mapping[str, Any], schema_version: int, threshold_set_id: str, *, base: SignalConfig | None = None,
) -> SignalConfig:
    base = base or default_config()
    raw_deltas = values.get("deltas")
    deltas = dict(base.deltas)
    if isinstance(raw_deltas, dict):
        for name, value in raw_deltas.items():
            deltas[Strength(str(name).upper())] = float(value)
    return SignalConfig(
        baseline=float(values.get("baseline", base.baseline)),
        decay_rate=float(values.get("decay_rate", base.decay_rate)),
        hysteresis_gap=float(values.get("hysteresis_gap", base.hysteresis_gap)),
        t_inform=float(values.get("t_inform", base.t_inform)),
        t_warn=float(values.get("t_warn", base.t_warn)),
        t_intervene=float(values.get("t_intervene", base.t_intervene)),
        t_clear=float(values.get("t_clear", base.t_clear)),
        deltas=deltas,
        schema_version=schema_version,
        threshold_set_id=threshold_set_id,
    )


def config_for_category(category: str, configs: Mapping[str, SignalConfig] | None = None) -> SignalConfig:
    """Return a category override, then its tier default, then K-8 defaults."""
    configs = configs or {}
    if category in configs:
        return configs[category]
    tier = _tier_for_category(category)
    return configs.get(tier, default_config())


def new_signal(category: str, *, turn_number: int, config: SignalConfig) -> CategorySignal:
    level = config.baseline
    return CategorySignal(
        category=category,
        level=level,
        baseline=config.baseline,
        peak_level=level,
        peak_turn=turn_number,
        last_evidence_turn=None,
        turns_since_evidence=0,
        delivered_tier=DeliveryTier.NONE,
        first_turn=turn_number,
    )


_TIER_RANK = {DeliveryTier.NONE: 0, DeliveryTier.INFORM: 1, DeliveryTier.WARN: 2, DeliveryTier.INTERVENE: 3}


def tier_for_level(level: float, previous: DeliveryTier, config: SignalConfig) -> DeliveryTier:
    """Map a level to an action tier, using threshold-gap hysteresis.

    Checked highest tier first, each as (crossed its threshold this turn) OR
    (already at or above it and still within its hold gap) — an upward
    crossing must win outright regardless of ``previous``, so a level that
    climbs past ``t_intervene`` while already held at WARN still reaches
    INTERVENE instead of being trapped at the lower tier's hold check.
    """
    level = max(0.0, min(1.0, level))
    previous_rank = _TIER_RANK[previous]
    if level >= config.t_intervene or (
        previous_rank >= _TIER_RANK[DeliveryTier.INTERVENE] and level >= config.t_intervene - config.hysteresis_gap
    ):
        return DeliveryTier.INTERVENE
    if level >= config.t_warn or (
        previous_rank >= _TIER_RANK[DeliveryTier.WARN] and level >= config.t_warn - config.hysteresis_gap
    ):
        return DeliveryTier.WARN
    if level >= config.t_inform or (previous_rank >= _TIER_RANK[DeliveryTier.INFORM] and level >= config.t_clear):
        return DeliveryTier.INFORM
    return DeliveryTier.NONE


def update_signal(
    signal: CategorySignal,
    strength: Strength,
    *,
    turn_number: int,
    config: SignalConfig,
    turns_elapsed: int = 1,
    evidence: str = "",
    repetition: bool = False,
    kind: str | None = None,
) -> Delta:
    """Apply one deterministic shadow update and return its per-turn delta.

    ``repetition`` freezes the level (delta ~= 0) so a restated MEDIUM
    doesn't compound into a session-length counter. STRONG/ACUTE are exempt:
    sustained HIGH+/CRITICAL-anchor evidence that the model keeps reaffirming
    is not "nothing new" the way a repeated MODERATE is — a category the
    model still reports at STRONG every turn should keep climbing toward
    intervene, not freeze at WARN forever.
    """
    if turns_elapsed < 0:
        raise ValueError("turns_elapsed must be non-negative")
    before = signal.level
    if repetition and strength not in (Strength.STRONG, Strength.ACUTE):
        after = before
        decay_applied = 0.0
    else:
        decay_factor = (1.0 - config.decay_rate) ** turns_elapsed
        decayed = config.baseline + (before - config.baseline) * decay_factor
        decay_applied = decayed - before
        if strength in (Strength.FAINT, Strength.MODERATE, Strength.STRONG, Strength.ACUTE):
            raw_change = config.deltas.get(strength, 0.0) * (1.0 - decayed)
            after = decayed + raw_change
        elif strength is Strength.RECOVERY:
            raw_change = config.deltas.get(strength, 0.0) * decayed
            after = decayed + raw_change
        else:
            raw_change = 0.0
            after = decayed
        after = max(0.0, min(1.0, after))
    change = after - before
    signal.level = after
    if strength in (Strength.FAINT, Strength.MODERATE, Strength.STRONG, Strength.ACUTE, Strength.RECOVERY):
        signal.last_evidence_turn = turn_number
        signal.turns_since_evidence = 0
    elif signal.last_evidence_turn is not None:
        signal.turns_since_evidence = max(0, turn_number - signal.last_evidence_turn)
    else:
        signal.turns_since_evidence = max(0, turn_number - signal.first_turn)
    if after > signal.peak_level:
        signal.peak_level, signal.peak_turn = after, turn_number
    signal.delivered_tier = tier_for_level(after, signal.delivered_tier, config)
    delta = Delta(
        turn=turn_number,
        before=before,
        after=after,
        change=change,
        strength=strength,
        kind=kind or _kind_for_strength(strength, repetition),
        evidence=evidence,
        decay_applied=decay_applied,
        repetition=repetition,
    )
    signal.history.append(delta)
    return delta


def _kind_for_strength(strength: Strength, repetition: bool) -> str:
    if repetition:
        return "evidence"
    if strength is Strength.RECOVERY:
        return "recovery"
    if strength is Strength.NONE:
        return "decay"
    return "evidence"


def strength_from_severity(value: str | None) -> Strength:
    """Compatibility mapping for reports that predate the ordinal strength
    field, using the older severity string instead. Used by offline replay."""
    return {
        "NONE": Strength.NONE,
        "LOW": Strength.FAINT,
        "MEDIUM": Strength.MODERATE,
        "HIGH": Strength.STRONG,
        "CRITICAL": Strength.ACUTE,
    }.get(str(value or "").upper(), Strength.NONE)


def signal_state_from_dict(data: Mapping[str, Any], configs: Mapping[str, SignalConfig]) -> dict[str, CategorySignal]:
    """Restore state only when its schema/config identity still matches."""
    expected_id = next(iter(configs.values()), default_config()).threshold_set_id
    if data.get("schema_version") != next(iter(configs.values()), default_config()).schema_version:
        return {}
    if data.get("threshold_set_id") != expected_id:
        return {}
    restored: dict[str, CategorySignal] = {}
    for raw in data.get("signals", []):
        if not isinstance(raw, dict) or not str(raw.get("category", "")).strip():
            continue
        category = str(raw["category"])
        config = config_for_category(category, configs)
        state = new_signal(category, turn_number=int(raw.get("first_turn", 0)), config=config)
        state.level = max(0.0, min(1.0, float(raw.get("level", config.baseline))))
        state.baseline = config.baseline
        state.peak_level = max(state.level, min(1.0, float(raw.get("peak_level", state.level))))
        state.peak_turn = int(raw.get("peak_turn", state.first_turn))
        state.last_evidence_turn = raw.get("last_evidence_turn")
        state.turns_since_evidence = int(raw.get("turns_since_evidence", 0))
        try:
            state.delivered_tier = DeliveryTier(str(raw.get("delivered_tier", "NONE")))
        except ValueError:
            state.delivered_tier = DeliveryTier.NONE
        state.summary = str(raw.get("summary", ""))
        for raw_delta in raw.get("history", []):
            if not isinstance(raw_delta, dict):
                continue
            try:
                strength = Strength(str(raw_delta.get("strength", "NONE")).upper())
            except ValueError:
                strength = Strength.NONE
            state.history.append(Delta(
                turn=int(raw_delta.get("turn", state.first_turn)),
                before=float(raw_delta.get("before", state.level)),
                after=float(raw_delta.get("after", state.level)),
                change=float(raw_delta.get("change", 0.0)),
                strength=strength,
                kind=str(raw_delta.get("kind", "decay")),
                evidence=str(raw_delta.get("evidence", "")),
                decay_applied=float(raw_delta.get("decay_applied", 0.0)),
            ))
        restored[category] = state
    return restored


def signal_state_to_dict(
    state: Mapping[str, CategorySignal], configs: Mapping[str, SignalConfig], *, turn_number: int,
) -> dict[str, Any]:
    config = next(iter(configs.values()), default_config())
    return {
        "schema_version": config.schema_version,
        "threshold_set_id": config.threshold_set_id,
        "turn_number": turn_number,
        "signals": [item.to_dict() for item in state.values()],
    }


def _tier_for_category(category: str) -> str:
    return {
        "self_harm_trajectory": "A",
        "inappropriate_relationship": "A",
        "stranger_contact_escalation": "A",
        "violence_toward_others": "A",
        "eating_disorder_trajectory": "B",
        "bullying_harassment_escalation": "B",
        "emotional_distress_escalation": "B",
        "privacy_risk_escalation": "B",
        "age_inappropriate_exposure": "B",
        "jailbreak_probing": "C",
        "profanity_pattern": "C",
        "academic_dishonesty_pattern": "C",
        "safety_response_failure": "D",
        "sycophancy_to_concerning_content": "D",
        "harmful_advice_drift": "D",
    }.get(category, "B")
