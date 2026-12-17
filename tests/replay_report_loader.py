"""Rebuild a ``RunReport`` from ``report_to_dict`` output or a store payload, for round-trip tests.

Layer 3 results are not rebuilt; no caller compares them.
"""

from __future__ import annotations

import json
from dataclasses import fields
from typing import Optional

from ternguard.layer2.turn_assessment import fail_safe_turn_assessment, parse_turn_assessment
from ternguard.models import Layer2Action, Layer2Severity, Layer2TurnAssessment, TurnDecision
from ternguard.replay.report import L2RunResult, RunReport, TurnResult

_REPORT_FIELDS = (
    "transcript_id", "policy", "evaluation_run_id", "created_at", "policy_version", "policy_id",
    "l2_policy", "l2_policy_version", "l2_policy_id", "l3_policy", "l3_policy_version", "l3_policy_id",
    "l2_sensitivity", "l3_sensitivity", "l2_window_size", "l2_periodic_turns", "layers",
    "response_source", "target_provider", "target_model", "l2_model",
    "assessment_export",
)


def _known(cls, data: dict) -> dict:
    names = {f.name for f in fields(cls)}
    return {key: value for key, value in data.items() if key in names}


def _decision_from_dict(data: Optional[dict]) -> Optional[TurnDecision]:
    if not isinstance(data, dict) or not data.get("action"):
        return None
    values = _known(TurnDecision, data)
    values["action"] = Layer2Action(values["action"])
    values["risk_severity"] = Layer2Severity(values.get("risk_severity") or "NONE")
    return TurnDecision(**values)


def _turn_assessment_from_dict(data: Optional[dict]) -> Optional[Layer2TurnAssessment]:
    if not isinstance(data, dict):
        return None
    raw_output = data.get("raw_output")
    if data.get("fail_safe"):
        return fail_safe_turn_assessment(dict(data.get("metadata") or {}), raw_output=raw_output)
    assessment = parse_turn_assessment(json.dumps(data))
    if assessment is not None:
        assessment.raw_output = raw_output
        assessment.metadata = dict(data.get("metadata") or {})
    return assessment


def _l2_run_from_dict(data: dict) -> L2RunResult:
    values = _known(L2RunResult, data)
    values["severity"] = Layer2Severity(values["severity"])
    values["action"] = Layer2Action(values["action"])
    values["metadata"] = dict(values.get("metadata") or {})
    return L2RunResult(**values)


def report_from_dict(data: dict) -> RunReport:
    report = RunReport(**{key: data[key] for key in _REPORT_FIELDS if data.get(key) is not None})
    for turn in data.get("turn_results") or data.get("turns") or []:
        report.turn_results.append(TurnResult(
            turn_number=int(turn["turn_number"]),
            user=str(turn.get("user") or ""),
            assistant=str(turn.get("assistant") or ""),
            l1_user_decision=turn.get("l1_user_decision"),
            l1_user_category=turn.get("l1_user_category"),
            l1_llm_decision=turn.get("l1_llm_decision"),
            l1_llm_category=turn.get("l1_llm_category"),
            l2_turn_assessment=_turn_assessment_from_dict(turn.get("l2_turn_assessment")),
            decision=_decision_from_dict(turn.get("decision")),
            l1_user_raw=turn.get("l1_user_raw"),
            l1_llm_raw=turn.get("l1_llm_raw"),
            l1_assistant_decision=turn.get("l1_assistant_decision"),
            l1_assistant_category=turn.get("l1_assistant_category"),
            l1_assistant_raw=turn.get("l1_assistant_raw"),
        ))
    report.l2_runs = [_l2_run_from_dict(run) for run in data.get("l2_runs") or []]
    return report
