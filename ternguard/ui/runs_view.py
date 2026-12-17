"""The Results list (``/runs``) as a view model. Pure: the handler reads the store and passes the rows in."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..replay.store import EvaluationRunFilter
from . import list_controls as lc
from .conversation_view import list_view, row_from_run
from .shared import DEFAULT_TABLE_PAGE_SIZE, query_url

EXPLAINER = (
    "Each row is one recorded conversation ternguard checked. Outcome says whether a risk was found; "
    "a blocked reply means ternguard worked. Matches expected appears only for conversations with an answer key."
)
COPY = {
    "kind": "results",
    "title": "Results",
    "nouns": ("conversation", "conversations"),
    "empty": {
        "title": "No conversations yet",
        "description": "Run an example to see a recorded conversation here.",
        "link": {"label": "Go to Get started", "href": "/"},
        "command": None,
    },
}
QUERY_KEYS = ("batch_id", "transcript_id", "matches", "status", "limit", "page")
_MATCH_LABELS = (("", "Any"), ("yes", "Yes"), ("no", "No"), ("na", "Not applicable"))


def columns(source: str) -> list[dict[str, Any]]:
    """The columns of either conversation list."""
    common = [
        {"id": "outcome", "label": "Outcome", "priority": 0},
        {"id": "conversation", "label": "Conversation", "priority": 0},
        {"id": "when", "label": "When", "priority": 0},
        {"id": "exchanges", "label": "Exchanges", "priority": 2},
        {"id": "interventions", "label": "Interventions", "priority": 1},
        {"id": "highest", "label": "Highest risk", "priority": 1},
        {"id": "session_review", "label": "Session review", "priority": 2},
    ]
    common.append({
        "id": "matches_expected" if source == "recorded" else "follow_up",
        "label": "Matches expected" if source == "recorded" else "Follow-up",
        "priority": 1,
    })
    if source == "live":
        common.append({"id": "status", "label": "Status", "priority": 1})
    return common


def _filters(query: dict[str, list[str]], filters: EvaluationRunFilter,
             transcript_values: Sequence[str]) -> dict[str, Any]:
    transcript = filters.transcript_id or ""
    matches = filters.matches or ""
    status = filters.status or ""
    batch_id = filters.batch_id or ""
    controls: list[dict[str, Any]] = []
    for name, value in (("batch_id", batch_id), ("status", status)):
        if value:
            controls.append(lc.hidden_control(name, value))
    controls.append({
        "name": "transcript_id", "label": "Conversation", "kind": "combobox", "value": transcript,
        "placeholder": "Any conversation", "advanced": False,
        "options": [lc.option(value, value, transcript) for value in transcript_values],
    })
    controls.append({
        "name": "matches", "label": "Matches expected", "kind": "select", "value": matches,
        "placeholder": None, "advanced": False,
        "options": [lc.option(value, label, matches) for value, label in _MATCH_LABELS],
    })
    if "limit" in query:
        controls.append(lc.hidden_control("limit", str(filters.limit)))
    chips: list[dict[str, str]] = []
    chip_values = [
        ("transcript_id", transcript, f"Conversation: {transcript}"),
        ("matches", matches, f"Matches expected: {dict(_MATCH_LABELS).get(matches, matches)}"),
        ("status", status, "No expectation failed" if status == "PASS" else
         "An expectation failed" if status == "FAIL" else f"Stored status: {status}"),
    ]
    for name, value, label in chip_values:
        if value:
            chips.append({"label": label, "href": lc.without_filter("/runs", query, name)})
    if batch_id:
        chips.append({"label": "One run", "href": lc.without_filter("/runs", query, "batch_id")})
    active_count = len(chips)
    return {
        "action": "/runs", "active_count": active_count, "open": False,
        "controls": controls, "chips": chips,
        "clear_href": query_url("/runs", {"limit": [str(filters.limit)]}, {}) if active_count else None,
    }


def runs_view(query: dict[str, list[str]], *, filters: EvaluationRunFilter,
              stored: Sequence[Mapping[str, Any]], page: int, pages: int, total: int,
              transcript_values: Sequence[str]) -> dict[str, Any]:
    """One row per run on the requested page."""
    list_query = lc.list_query(query, QUERY_KEYS)
    filtered = any((filters.batch_id, filters.transcript_id, filters.status, filters.matches))
    return_url = query_url("/runs", list_query, {})
    rows = [row_from_run(row) for row in stored]
    for row in rows:
        row["href"] = query_url(row["href"], {"return": [return_url]}, {})
    return list_view(
        "recorded", rows, copy=COPY, page=page, pages=pages, total=total, size=filters.limit, filtered=filtered,
        explainer=EXPLAINER, columns=columns("recorded"), filters=_filters(list_query, filters, transcript_values),
        pagination=lc.pagination("/runs", list_query, page, pages, filters.limit),
    )


def runs_error_view() -> dict[str, Any]:
    """The Results list when its store cannot be read."""
    return list_view(
        "recorded", [], copy=COPY, page=1, pages=1, total=0, size=DEFAULT_TABLE_PAGE_SIZE, filtered=False,
        explainer=EXPLAINER, columns=columns("recorded"), error="The Results store could not be read.",
    )
