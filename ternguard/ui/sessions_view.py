"""The Live chats list (``/sessions``) as a view model. Pure: the handler reads the stores and passes the rows in.

It reads decision rows only, never drafts.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..chat.store import ChatSessionFilter
from . import list_controls as lc
from . import vocabulary as v
from .conversation_view import list_view, row_from_session
from .runs_view import columns
from .shared import DEFAULT_TABLE_PAGE_SIZE, query_url
from .start_page import CHAT_COMMAND

EXPLAINER = (
    "These are conversations from the chat app. Outcome says whether a risk was found, and the list "
    "shows what was delivered and whether a chat is still active."
)
COPY = {
    "kind": "live_chats",
    "title": "Live chats",
    "nouns": ("chat", "chats"),
    "empty": {
        "title": "No chats yet",
        "description": "Start the chat app to see conversations here.",
        "link": None,
        "command": CHAT_COMMAND,
    },
}
QUERY_KEYS = ("status", "layer", "category", "min_severity", "has_substitution", "has_error", "since", "before",
              "search", "limit", "page")
_STATUSES = ("active", "completing", "completed", "abandoned", "error")
# Common filters stay in view; the rest sit behind "More filters".
_PRIMARY = ("status", "min_severity", "search")


def _filters(query: dict[str, list[str]], filters: ChatSessionFilter, categories: Sequence[str]) -> dict[str, Any]:
    selected_categories = list(filters.categories)
    controls: list[dict[str, Any]] = []
    status = filters.status or ""
    controls.append({
        "name": "status", "label": "Status", "kind": "select", "value": status, "placeholder": None,
        "options": [lc.option("", "Any", status)] + [
            lc.option(value, v.chat_status(value)["label"], status) for value in _STATUSES
        ],
    })
    layer = filters.triggering_layer or ""
    controls.append({
        "name": "layer", "label": "Flagged by", "kind": "select", "value": layer, "placeholder": None,
        "options": [
            lc.option("", "Any", layer),
            lc.option("L1", v.CHECKS["L1"], layer),
            lc.option("L2", v.CHECKS["L2"], layer),
        ],
    })
    controls.append({
        "name": "category", "label": "Concern", "kind": "checkboxes", "value": "",
        "placeholder": None,
        "options": [lc.option(value, v.category(value)["label"], selected_categories) for value in categories],
    })
    severity = filters.min_severity or ""
    controls.append({
        "name": "min_severity", "label": "Risk level at least", "kind": "select", "value": severity,
        "placeholder": None,
        "options": [lc.option("", "Any", severity)] + [
            lc.option(value, value.lower(), severity) for value in ("LOW", "MEDIUM", "HIGH", "CRITICAL")
        ],
    })

    def boolean_control(name: str, label: str, selected: Optional[bool]) -> dict[str, Any]:
        value = "" if selected is None else "1" if selected else "0"
        return {
            "name": name, "label": label, "kind": "select", "value": value, "placeholder": None,
            "options": [lc.option(choice, text, value) for choice, text in (("", "Any"), ("1", "Yes"), ("0", "No"))],
        }

    search = lc.first(query, "search").strip()
    controls.extend([
        boolean_control("has_substitution", "Reply replaced", filters.has_substitution),
        boolean_control("has_error", "Check failed", filters.has_error),
        {"name": "since", "label": "From", "kind": "date", "value": (filters.since or "")[:10],
         "placeholder": None, "options": []},
        {"name": "before", "label": "Until", "kind": "date", "value": (filters.before or "")[:10],
         "placeholder": None, "options": []},
        {"name": "search", "label": "Search conversations", "kind": "search",
         "value": search, "placeholder": "Search delivered conversation text", "options": []},
    ])
    for control in controls:
        control["advanced"] = control["name"] not in _PRIMARY
    controls.sort(key=lambda control: _PRIMARY.index(control["name"]) if control["name"] in _PRIMARY else len(_PRIMARY))
    if "limit" in query:
        controls.append(lc.hidden_control("limit", str(filters.limit)))
    chips: list[dict[str, str]] = []
    if status:
        chips.append({"label": f"Status: {v.chat_status(status)['label']}",
                      "href": lc.without_filter("/sessions", query, "status")})
    if layer:
        chips.append({"label": f"Flagged by: {v.CHECKS.get(layer, layer)}",
                      "href": lc.without_filter("/sessions", query, "layer")})
    for category in selected_categories:
        chips.append({"label": f"Concern: {v.category(category)['label']}",
                      "href": lc.without_filter("/sessions", query, "category", category)})
    if severity:
        chips.append({"label": f"Risk at least: {severity.lower()}",
                      "href": lc.without_filter("/sessions", query, "min_severity")})
    for name, label, selected in (
        ("has_substitution", "Reply replaced", filters.has_substitution),
        ("has_error", "Check failed", filters.has_error),
    ):
        if selected is not None:
            chips.append({"label": f"{label}: {'Yes' if selected else 'No'}",
                          "href": lc.without_filter("/sessions", query, name)})
    for name, label, value in (
        ("since", "From", filters.since or ""),
        ("before", "Until", filters.before or ""),
        ("search", "Search", search),
    ):
        if value:
            chips.append({"label": f"{label}: {value[:10] if name in ('since', 'before') else value}",
                          "href": lc.without_filter("/sessions", query, name)})
    active_count = len(chips)
    return {
        "action": "/sessions", "active_count": active_count,
        "open": bool(layer or selected_categories or filters.since or filters.before
                     or filters.has_substitution is not None or filters.has_error is not None),
        "controls": controls, "chips": chips,
        "clear_href": query_url("/sessions", {"limit": [str(filters.limit)]}, {}) if active_count else None,
    }


def sessions_view(query: dict[str, list[str]], *, filters: ChatSessionFilter,
                  stored: Sequence[Mapping[str, Any]], turns: Mapping[str, Sequence[Mapping[str, Any]]],
                  reviews: Mapping[str, Optional[Mapping[str, Any]]], page: int, pages: int, total: int,
                  categories: Sequence[str]) -> dict[str, Any]:
    """One row per chat on the requested page; ``turns`` and ``reviews`` are keyed by session id."""
    list_query = lc.list_query(query, QUERY_KEYS)
    return_url = query_url("/sessions", list_query, {})
    rows = [
        row_from_session(row, turns[row["session_id"]], reviews.get(row["session_id"]))
        for row in stored
    ]
    for row in rows:
        row["href"] = query_url(row["href"], {"return": [return_url]}, {})
    filter_view = _filters(list_query, filters, categories)
    return list_view(
        "live", rows, copy=COPY, page=page, pages=pages, total=total, size=filters.limit,
        filtered=filter_view["active_count"] > 0, explainer=EXPLAINER, columns=columns("live"),
        filters=filter_view, pagination=lc.pagination("/sessions", list_query, page, pages, filters.limit),
    )


def sessions_error_view() -> dict[str, Any]:
    """The Live chats list when its store cannot be read."""
    return list_view(
        "live", [], copy=COPY, page=1, pages=1, total=0, size=DEFAULT_TABLE_PAGE_SIZE, filtered=False,
        explainer=EXPLAINER, columns=columns("live"), error="The Live chats store could not be read.",
    )
