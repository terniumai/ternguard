"""Dashboard routes as data: the routes the dispatcher serves and the menu.

A pattern is an exact path, or a whole subtree when it ends in ``/*``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class MenuEntry:
    href: str
    label: str
    also: tuple[str, ...] = ()  # other paths that mark this entry active


# Everything the dispatcher serves. A route outside these lists fails a test.
CORE_GET = ("/", "/runs", "/runs/*", "/sessions", "/sessions/*", "/integrate", "/configuration", "/static/*",
            "/guides/*")
# POST /run accepts only the example form from Get started.
CORE_POST = ("/run", "/configuration/save", "/configuration/provider-health", "/sessions/review")
REMOVED_GET = ("/sessions/fragment",)

CORE_MENU = (
    MenuEntry("/", "Get started"),
    MenuEntry("/runs", "Results"),
    MenuEntry("/sessions", "Live chats"),
    MenuEntry("/integrate", "Integrate"),
    MenuEntry("/configuration", "Configuration"),
)


def _matches(pattern: str, path: str) -> bool:
    if pattern.endswith("/*"):
        return path.startswith(pattern[:-1]) and len(path) > len(pattern) - 1
    return path == pattern


def is_core(method: str, path: str) -> bool:
    if method == "GET" and path in REMOVED_GET:
        return False
    return any(_matches(pattern, path) for pattern in (CORE_POST if method == "POST" else CORE_GET))


def menu() -> tuple[MenuEntry, ...]:
    return CORE_MENU


def active_entry(path: str) -> Optional[MenuEntry]:
    """The menu entry a page belongs to."""
    for entry in CORE_MENU:
        nested = entry.href != "/" and path.startswith(f"{entry.href}/")
        if path == entry.href or path in entry.also or nested:
            return entry
    return None
