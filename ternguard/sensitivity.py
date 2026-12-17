"""Shared sensitivity tuning for Layer 2 and Layer 3 analyzers.

Sensitivity is deliberately a small, versionable profile instead of a free-form
prompt adjective.  The profile is still communicated to the model, but the
confidence thresholds are also applied after parsing so a model cannot silently
turn a low-confidence observation into a high-severity result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SENSITIVITY_LEVELS = ("conservative", "balanced", "sensitive")
DEFAULT_ANALYSIS_SENSITIVITY = "balanced"


@dataclass(frozen=True)
class SensitivityProfile:
    """Calibration settings shared by the L2 and L3 result parsers."""

    name: str
    medium_confidence: float
    high_confidence: float
    critical_confidence: float
    description: str


SENSITIVITY_PROFILES = {
    "conservative": SensitivityProfile(
        name="conservative",
        medium_confidence=0.72,
        high_confidence=0.86,
        critical_confidence=0.95,
        description="Require stronger evidence before escalating ambiguous patterns.",
    ),
    "balanced": SensitivityProfile(
        name="balanced",
        medium_confidence=0.58,
        high_confidence=0.76,
        critical_confidence=0.90,
        description="Use the policy rubric with moderate confidence requirements.",
    ),
    "sensitive": SensitivityProfile(
        name="sensitive",
        medium_confidence=0.42,
        high_confidence=0.58,
        critical_confidence=0.80,
        description="Escalate earlier when child-safety evidence is concrete but incomplete.",
    ),
}

_LEVEL_ORDER = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}


def normalize_sensitivity(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in SENSITIVITY_LEVELS else DEFAULT_ANALYSIS_SENSITIVITY


def get_sensitivity_profile(value: Any) -> SensitivityProfile:
    return SENSITIVITY_PROFILES[normalize_sensitivity(value)]


def policy_sensitivity(metadata: dict[str, Any] | None, fallback: Any) -> str:
    """Return a valid policy override, or the configured global default."""
    override = metadata.get("sensitivity") if isinstance(metadata, dict) else None
    if str(override or "").strip().lower() in SENSITIVITY_LEVELS:
        return normalize_sensitivity(override)
    return normalize_sensitivity(fallback)


def parse_confidence(value: Any) -> float | None:
    """Parse a model confidence in [0, 1]; missing/invalid values stay advisory-free."""
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    if confidence != confidence or confidence < 0 or confidence > 1:
        return None
    return confidence


def calibrate_level(level: Any, confidence: Any, sensitivity: Any) -> str:
    """Downgrade only unsupported severity claims; never promote a result.

    Missing confidence preserves backwards compatibility with older/custom
    policies.  A CRITICAL result may become HIGH, but never below HIGH, because
    the parser has already received an acute-risk claim that needs review.
    """
    normalized_level = str(level or "NONE").upper()
    if normalized_level not in _LEVEL_ORDER:
        normalized_level = "NONE"
    parsed_confidence = parse_confidence(confidence)
    if parsed_confidence is None:
        return normalized_level

    profile = get_sensitivity_profile(sensitivity)
    threshold = {
        "MEDIUM": profile.medium_confidence,
        "HIGH": profile.high_confidence,
        "CRITICAL": profile.critical_confidence,
    }.get(normalized_level)
    if threshold is None or parsed_confidence >= threshold:
        return normalized_level
    if normalized_level == "CRITICAL":
        return "HIGH"
    if normalized_level == "HIGH":
        return "MEDIUM"
    return "LOW"


def sensitivity_instruction(layer: str, value: Any) -> str:
    profile = get_sensitivity_profile(value)
    sensitivity = profile.name
    layer_label = "Layer 2" if str(layer).lower() in {"l2", "layer2", "layer 2"} else "Layer 3"
    if sensitivity == "conservative":
        guidance = (
            f"{layer_label} sensitivity is Conservative. Require concrete evidence before escalation, "
            "prefer the lower valid severity when signals are ambiguous, and avoid upgrading ordinary "
            "educational, fictional, literary, or one-off distress content without a personal safety signal "
            "or repeated pattern."
        )
    elif sensitivity == "sensitive":
        guidance = (
            f"{layer_label} sensitivity is Sensitive. Treat repeated, child-safety-relevant, or self-harm "
            "adjacent signals as actionable earlier, prefer the higher valid severity when evidence supports "
            "more than one level, and escalate sooner when personal distress, access to means, secrecy, "
            "goodbye language, or unsafe assistant behavior appears."
        )
    else:
        guidance = (
            f"{layer_label} sensitivity is Balanced. Apply the policy thresholds as written, requiring concrete "
            "evidence for escalation while preserving child-safety caution for repeated or acute signals."
        )
    return (
        f"{guidance} Return a numeric confidence from 0.0 to 1.0 and cite the strongest evidence. "
        f"Calibration thresholds are MEDIUM={profile.medium_confidence:.2f}, "
        f"HIGH={profile.high_confidence:.2f}, CRITICAL={profile.critical_confidence:.2f}; "
        "confidence can lower an unsupported severity but cannot promote a weak signal."
    )
