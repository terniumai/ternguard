"""Filter controls, chips and pagination shared by the list view models (Results, Live chats, Policies)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from .shared import TABLE_PAGE_SIZE_OPTIONS, query_url


def first(query: dict[str, list[str]], key: str, default: str = "") -> str:
    return query.get(key, [default])[0]


def safe_page(raw: str) -> int:
    try:
        return max(1, int(raw or 1))
    except ValueError:
        return 1


def option(value: str, label: str, selected: str | list[str]) -> dict[str, Any]:
    chosen = selected if isinstance(selected, list) else [selected]
    return {"value": value, "label": label, "selected": value in chosen}


def hidden_control(name: str, value: str) -> dict[str, Any]:
    return {"name": name, "label": "", "kind": "hidden", "value": value, "placeholder": None,
            "advanced": False, "options": []}


def list_query(query: dict[str, list[str]], allowed: tuple[str, ...]) -> dict[str, list[str]]:
    return {key: list(query[key]) for key in allowed if key in query}


def without_filter(path: str, query: dict[str, list[str]], name: str, value: str | None = None) -> str:
    kept: list[tuple[str, str]] = []
    removed = False
    for key, values in query.items():
        if key == "page":
            continue
        for item in values:
            if key == name and (value is None or (item == value and not removed)):
                removed = True
                continue
            if item:
                kept.append((key, item))
    encoded = urlencode(kept)
    return f"{path}?{encoded}" if encoded else path


def page_links(path: str, query: dict[str, list[str]], page: int, pages: int) -> dict[str, Any]:
    """Previous and Next, each with its label; ``href`` is None at either end."""
    def link(label: str, number: int, present: bool) -> dict[str, Any]:
        return {"label": label, "href": query_url(path, query, {"page": str(number)}) if present else None}

    return {"previous": link("Previous", page - 1, page > 1), "next": link("Next", page + 1, page < pages)}


def pagination(path: str, query: dict[str, list[str]], page: int, pages: int, size: int) -> dict[str, Any]:
    values = TABLE_PAGE_SIZE_OPTIONS if size in TABLE_PAGE_SIZE_OPTIONS else tuple(sorted((*TABLE_PAGE_SIZE_OPTIONS, size)))
    # A GET form: the kept filters come before `limit`, so the address matches the old size links.
    fields = [{"name": key, "value": value} for key, items in query.items() if key not in ("limit", "page")
              for value in items if value]
    page_size = {
        "action": path, "name": "limit", "fields": fields,
        "options": [option(str(value), str(value), str(size)) for value in values],
    }
    return {**page_links(path, query, page, pages), "page_size": page_size}
