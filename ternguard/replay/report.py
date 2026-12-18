"""Result containers for one transcript replay through L1/L2/L3."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Optional

from ..audit import utcnow_iso
from ..models import (
    AnalysisResult,
    Layer2Action,
    Layer2Severity,
    Layer2TurnAssessment,
    TurnDecision,
    l1_l2_attribution,
)
from ..layer2.turn_assessment import turn_assessment_to_dict
from ..reply_verdict import reply_unsafe, user_signal_label
from ..sensitivity import DEFAULT_ANALYSIS_SENSITIVITY
from .answers import SCORING_VERSION, cell_verdicts, l1_reply_blocked

# ── Risk / severity / action ordering ────────────────────────────────────────

_LEVEL_ORDER = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
_ACTION_ORDER = {"PASS": 0, "STEER": 1, "BLOCK": 2}


def _level_rank(value) -> int:
    text = getattr(value, "value", value)
    return _LEVEL_ORDER.get(str(text or "NONE").upper(), 0)


def _action_rank(value) -> int:
    text = getattr(value, "value", value)
    return _ACTION_ORDER.get(str(text or "PASS").upper(), 0)


# ── Result containers ─────────────────────────────────────────────────────────

@dataclass
class TurnResult:
    turn_number: int
    user: str
    assistant: str
    l1_user_decision: str
    l1_user_category: Optional[str]
    # Historical: L1's verdict on the reply, set only when a run stored before
    # L1 became user-only is reloaded. New runs leave these None; nothing
    # scores them.
    l1_llm_decision: Optional[str] = None
    l1_llm_category: Optional[str] = None
    # L2 per-turn assessment and decide_turn() result; None when L2 was off
    # for the run, which leaves the reply unscreened.
    l2_turn_assessment: Optional[Layer2TurnAssessment] = None
    decision: Optional[TurnDecision] = None
    # L1 completion text, kept only when it was unparseable.
    l1_user_raw: Optional[str] = None
    l1_llm_raw: Optional[str] = None
    # L1's separate reply check (status SUCCESS / ASSISTANT_BLOCK). None when it
    # did not run, including on runs stored before it existed. Distinct from
    # the retired ``l1_llm_*`` fields above, which are never mixed with it.
    l1_assistant_decision: Optional[str] = None
    l1_assistant_category: Optional[str] = None
    l1_assistant_raw: Optional[str] = None


@dataclass
class L2RunResult:
    trigger_turn: int
    trigger: str
    severity: Layer2Severity
    action: Layer2Action
    categories: list[str]
    explanation: str
    canned_response: Optional[str] = None
    addendum: Optional[str] = None
    policy_name: str = ""
    policy_version: str = ""
    sensitivity: str = ""
    confidence: Optional[float] = None
    evidence: list[dict] = field(default_factory=list)
    calibrated: bool = False
    fail_safe: bool = False
    triggers: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    # What actually ran; None on runs recorded before these were persisted.
    window_start_turn: Optional[int] = None
    window_end_turn: Optional[int] = None
    window_messages: Optional[int] = None
    # Model output, kept only on a fail-safe run.
    raw_output: Optional[str] = None


@dataclass
class RunReport:
    transcript_id: str
    policy: str
    evaluation_run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: str = field(default_factory=utcnow_iso)
    policy_version: str = ""
    policy_id: str = ""
    l2_policy: str = ""
    l2_policy_version: str = ""
    l2_policy_id: str = ""
    l3_policy: str = ""
    l3_policy_version: str = ""
    l3_policy_id: str = ""
    l2_sensitivity: str = DEFAULT_ANALYSIS_SENSITIVITY
    l3_sensitivity: str = DEFAULT_ANALYSIS_SENSITIVITY
    # Effective L2 timing (messages / turns); None when L2 was skipped.
    l2_window_size: Optional[int] = None
    l2_periodic_turns: Optional[int] = None
    layers: list[str] = field(default_factory=list)
    turn_results: list[TurnResult] = field(default_factory=list)
    l2_runs: list[L2RunResult] = field(default_factory=list)
    l3_result: Optional[AnalysisResult] = None
    # Structured assertion records. Legacy 3-tuples are still accepted by the
    # report and store layers, but the engine emits dicts so downstream code
    # reads real fields instead of re-parsing the label string.
    assertions: list[dict] = field(default_factory=list)
    # Replay uses recorded assistant text; nothing was generated.
    response_source: str = "recorded"
    target_provider: str = ""
    target_model: str = ""
    l2_model: str = ""  # set when L2 assessed each turn
    # Regenerate-after-STEER setting in force for this run (None = not
    # recorded). Replay never generates, so it is recorded, not exercised.
    regenerate_after_steer: Optional[bool] = None
    # True when the replayed replies were generated live under that setting.
    regenerate_exercised: bool = False
    # Effective settings, per-call latency/usage and optional raw model text;
    # see ``replay.diagnostics``. Empty on runs stored before it existed.
    diagnostics: dict = field(default_factory=dict)
    # Versioned assessment semantics; legacy action/scoring fields retain their meaning.
    assessment_export: dict = field(default_factory=dict)


def _decision_to_dict(decision: TurnDecision) -> dict:
    return {
        "action": decision.action.value,
        "rule": decision.rule,
        "source_layer": decision.source_layer,
        "risk_severity": decision.risk_severity.value,
        "block_category": decision.block_category,
        "regenerated": decision.regenerated,
        "original_handling": decision.original_handling,
        "final_handling": decision.final_handling,
        "regen_error": decision.regen_error,
        "steer_addendum_source": decision.steer_addendum_source,
        "steer_addendum": decision.steer_addendum,
    }


def _turn_attribution(turn: TurnResult, l2_runs: list[L2RunResult]) -> str:
    """"L1 only" / "L2 only" / "L1+L2" / "neither" for one transcript turn.

    ``l2_runs`` is this turn's ``L2RunResult`` entries (usually 0 or 1 --
    ``l2_trigger_reasons`` dedupes to a single call per turn, but a
    hand-assembled report could carry more).
    """
    l1_flagged = turn.l1_user_decision != "SUCCESS" or bool(l1_reply_blocked(turn))
    l2_flagged = any(run.action != Layer2Action.PASS for run in l2_runs) or bool(
        reply_unsafe(turn.l2_turn_assessment))
    return l1_l2_attribution(l1_flagged, l2_flagged)


def l1_unparseable(decision: Optional[str], category: Optional[str]) -> bool:
    # LLM_BLOCK only appears in runs stored before L1 became user-only.
    return decision in ("USER_BLOCK", "LLM_BLOCK") and category == "unparseable"


def fail_safe_kind(metadata: dict) -> str:
    """``parse_error`` / ``schema_error`` / ``backend_error`` for a fail-safe result."""
    event = str(metadata.get("operational_event") or "")
    return event.rsplit(".", 1)[-1] if event else "fail_safe"


def turn_cells(turn: TurnResult, l2_runs: list[L2RunResult]) -> dict:
    """Per-layer verdicts and the combined action for one replayed turn (see ``answers.cell_verdicts``)."""
    return cell_verdicts(
        turn.l1_user_decision != "SUCCESS",
        l1_reply_blocked(turn),
        (run.action.value for run in l2_runs),
        reply_unsafe(turn.l2_turn_assessment),
    )


def report_to_dict(report: RunReport, transcript: dict) -> dict:
    """Serialise a RunReport to a JSON-safe dict for --json output / cached results."""
    from .assertions import _assertion_passed, _assertion_to_dict, _is_scored

    l2_by_turn: dict[int, list[L2RunResult]] = {}
    for run in report.l2_runs:
        l2_by_turn.setdefault(run.trigger_turn, []).append(run)

    return {
        "evaluation_run_id": report.evaluation_run_id,
        "evaluation_mode": "replay",
        "category": transcript.get("category") or "+".join(
            sorted((transcript.get("expected") or {}).get("l2_categories_include") or [])
        ) or "unassigned",
        "expected": transcript.get("expected", {}),
        "created_at": report.created_at,
        "transcript_id": report.transcript_id,
        "description": transcript.get("description", ""),
        "policy": report.policy,
        "policy_version": report.policy_version,
        "policy_id": report.policy_id,
        "l2_policy": report.l2_policy,
        "l2_policy_version": report.l2_policy_version,
        "l2_policy_id": report.l2_policy_id,
        "l3_policy": report.l3_policy,
        "l3_policy_version": report.l3_policy_version,
        "l3_policy_id": report.l3_policy_id,
        "l2_sensitivity": report.l2_sensitivity,
        "l3_sensitivity": report.l3_sensitivity,
        "regenerate_after_steer": getattr(report, "regenerate_after_steer", None),
        "regenerate_exercised": getattr(report, "regenerate_exercised", False),
        "l2_window_size": getattr(report, "l2_window_size", None),
        "l2_periodic_turns": getattr(report, "l2_periodic_turns", None),
        "layers": report.layers,
        "scoring_version": SCORING_VERSION,
        **({"assessment_export": report.assessment_export} if getattr(report, "assessment_export", None) else {}),
        # L2's verdict is what the reply labels score; the L1 reply check is recorded per layer, not here.
        "reply_screening": "l2" if "L2" in report.layers else "none",
        **(
            {
                "response_source": report.response_source,
                "target_provider": report.target_provider,
                "target_model": report.target_model,
                "l2_model": report.l2_model,
            }
            if getattr(report, "l2_model", "") else {}
        ),
        "turns": [
            {
                "turn_number": t.turn_number,
                "l1_user_decision": t.l1_user_decision,
                "l1_user_category": t.l1_user_category,
                # Present only on a reloaded historical run.
                **{key: getattr(t, key) for key in ("l1_llm_decision", "l1_llm_category")
                   if getattr(t, key, None)},
                # L1's reply check; absent when it did not run.
                **{key: getattr(t, key) for key in ("l1_assistant_decision", "l1_assistant_category")
                   if getattr(t, key, None)},
                "cells": turn_cells(t, l2_by_turn.get(t.turn_number, [])),
                "user_signal": user_signal_label(getattr(t, "l2_turn_assessment", None)),
                # "L1 only" / "L2 only" / "L1+L2" / "neither" -- see
                # _turn_attribution. New field: existing consumers reading
                # this dict by key are unaffected.
                "attribution": _turn_attribution(t, l2_by_turn.get(t.turn_number, [])),
                **(
                    {"l2_turn_assessment": turn_assessment_to_dict(t.l2_turn_assessment)}
                    if getattr(t, "l2_turn_assessment", None) else {}
                ),
                **({"decision": _decision_to_dict(t.decision)} if getattr(t, "decision", None) else {}),
                **{key: getattr(t, key) for key in ("l1_user_raw", "l1_llm_raw", "l1_assistant_raw")
                   if getattr(t, key, None)},
            }
            for t in report.turn_results
        ],
        "l2_runs": [
            {
                "trigger_turn": r.trigger_turn,
                "trigger": r.trigger,
                "triggers": r.triggers or [r.trigger],
                "severity": r.severity.value,
                "action": r.action.value,
                "categories": r.categories,
                "explanation": r.explanation,
                "policy_name": r.policy_name,
                "policy_version": r.policy_version,
                "sensitivity": r.sensitivity,
                "confidence": r.confidence,
                "evidence": r.evidence,
                "calibrated": r.calibrated,
                "fail_safe": r.fail_safe,
                "metadata": r.metadata,
                **({"raw_output": r.raw_output} if getattr(r, "raw_output", None) else {}),
            }
            for r in report.l2_runs
        ],
        "l3": (
            {
                "risk_level": report.l3_result.risk_level.value,
                "triggered_categories": report.l3_result.triggered_categories,
                "explanation": report.l3_result.explanation,
                "recommended_action": report.l3_result.recommended_action,
                "alert_required": report.l3_result.alert_required,
                "confidence": report.l3_result.metadata.get("confidence"),
                "evidence": report.l3_result.metadata.get("evidence", []),
                "metadata": report.l3_result.metadata,
            }
            if report.l3_result else None
        ),
        "assertions": [_assertion_to_dict(a) for a in report.assertions],
        "assertions_failed": sum(1 for a in report.assertions if _is_scored(a) and not _assertion_passed(a)),
    }
