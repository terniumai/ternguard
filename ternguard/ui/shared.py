"""UI helpers shared between app.py and the ui/* view builders."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode


DEFAULT_TABLE_PAGE_SIZE = 10
TABLE_PAGE_SIZE_OPTIONS = (10, 25, 50, 100)


def humanize_identifier(value: Any) -> str:
    """``eating_disorder_trajectory`` -> ``Eating disorder trajectory``."""
    text = str(value or "").strip()
    if not text:
        return ""
    text = " ".join(text.replace(".", " ").replace("_", " ").replace("-", " ").split())
    return text[:1].upper() + text[1:]


def humanize_category_list(raw: Any) -> str:
    items = [item.strip() for item in str(raw or "").split(",") if item.strip()]
    return ", ".join(humanize_identifier(item) for item in items)


REACH_KINDS = {
    "No action required": "none",
    "Monitor": "monitor",
    "Review when convenient": "review",
    "Prioritized review": "priority",
}


def reach_kind(reach: str) -> str:
    """The step on the operator-reach scale; anything unknown counts as the top step."""
    return REACH_KINDS.get(reach, "immediate")


def query_url(path: str, query: dict[str, list[str]], updates: dict[str, str], *, fragment: str = "") -> str:
    params: list[tuple[str, str]] = []
    for key, values in query.items():
        if key in updates:
            continue
        for value in values:
            if value:
                params.append((key, value))
    for key, value in updates.items():
        if value:
            params.append((key, value))
    encoded = urlencode(params)
    return f"{path}?{encoded}{fragment}" if encoded else f"{path}{fragment}"
