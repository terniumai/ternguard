"""Assertion results as view models: the rows of a run's Test detail. Pure: the handler passes the rows in."""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional, Sequence

from .links import run_detail_url
from .shared import humanize_identifier, reach_kind

COLUMNS = ("turn", "result", "assertion", "expected", "actual", "layer", "reach", "severity", "detail", "category")
_LABELS = {
    "turn": "Turn", "result": "Result", "assertion": "Assertion", "expected": "Expected", "actual": "Actual",
    "layer": "Layer", "reach": "Operator reach", "severity": "Severity", "detail": "Evidence",
    "category": "Category",
}
# 0 heads a phone card; 2 drops out on a tablet.
_PRIORITY = {"turn": 0, "result": 0, "assertion": 0, "severity": 2, "category": 2}

_NEXT_STEPS = {
    "No action required": "No operator follow-up is recommended unless other evidence appears.",
    "Monitor": "Watch future turns for escalation before contacting or intervening.",
    "Review when convenient": "Review transcript context during normal queue handling.",
    "Prioritized review": "Move this item ahead of routine review and confirm policy response.",
    "Immediate operator attention": "Review now and use escalation workflow if user safety or compliance risk is active.",
}


def operator_reach(row: Mapping[str, Any]) -> str:
    reach = str(row.get("recommended_operator_reach") or "")
    if reach:
        return reach
    try:
        metadata = json.loads(row.get("metadata_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        metadata = {}
    return str(metadata.get("recommended_operator_reach") or "No action required")


def _detail(row: Mapping[str, Any], reach: str, evidence_href: Optional[str], policy: str) -> dict[str, Any]:
    """The "More" text of a row: what was detected, why, and what the operator does next."""
    label = str(row.get("label") or "Assertion")
    status = str(row.get("status") or "N/A")
    layer = str(row.get("layer") or "Evaluator")
    severity = str(row.get("severity") or "N/A")
    category = str(row.get("category") or "N/A")
    detail = str(row.get("detail") or "No evaluator detail recorded.")
    return {
        "preview": detail,
        "detected": f"{layer} assertion '{label}' {status.lower()}.",
        "why": f"Evaluator compared observed result with expected behavior for {layer}. "
               f"Severity {severity}; category {humanize_identifier(category)}.",
        "next_step": _NEXT_STEPS.get(reach, "Review this assertion and decide whether operator follow-up is needed."),
        "category": category,
        "policy": policy or "N/A",
        "run": str(row.get("run_id") or "N/A"),
        "evidence_href": evidence_href,
    }


def assertion_row(row: Mapping[str, Any], *, return_url: str = "") -> dict[str, Any]:
    turn = row.get("turn_number")
    has_turn = turn not in (None, "")
    fragment = f"#turn-{turn}" if has_turn else ""
    run_url = run_detail_url(row["run_id"], return_url, fragment)
    reach = operator_reach(row)
    policy = f'{row.get("policy_name") or ""}@{row.get("policy_version") or ""}'.strip("@")
    return {
        "id": str(row["id"]),
        "anchor": f"assertion-{row['id']}",
        "href": run_url,
        "status": str(row.get("status") or "N/A"),
        # Jumps to the turn on the run's own page.
        "turn": {"label": f"T{turn}", "href": fragment} if has_turn else None,
        "label": str(row.get("label") or ""),
        "type": str(row.get("assertion_type") or ""),
        "expected": str(row.get("expected") or "—"),
        "actual": str(row.get("actual") or "—"),
        "layer": str(row.get("layer") or ""),
        "severity": str(row.get("severity") or "N/A"),
        "reach": {"value": reach_kind(reach), "label": reach},
        "categories": [part.strip() for part in str(row.get("category") or "").split(",") if part.strip()],
        "detail": _detail(row, reach, run_url if has_turn else None, policy),
    }


def columns() -> list[dict[str, Any]]:
    return [{"id": column, "label": _LABELS[column], "priority": _PRIORITY.get(column, 1)} for column in COLUMNS]


def assertion_table(rows: Sequence[Mapping[str, Any]], *, return_url: str = "") -> dict[str, Any]:
    """``return_url`` is the return target every row's links carry."""
    return {"columns": columns(), "rows": [assertion_row(row, return_url=return_url) for row in rows]}
