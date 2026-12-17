"""Dashboard links that carry a ``return`` target, and the check that keeps that target on this dashboard."""

from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import quote, unquote, urlencode, urlparse

SAFE_RETURN_EXACT_PATHS = {"/", "/runs", "/sessions"}
SAFE_RETURN_PATH_PATTERNS = (
    re.compile(r"^/runs/[^/]+$"),
    re.compile(r"^/sessions/[^/]+$"),
)


def safe_return_path_allowed(path: str) -> bool:
    if path in SAFE_RETURN_EXACT_PATHS:
        return True
    return any(pattern.match(path) for pattern in SAFE_RETURN_PATH_PATTERNS)


def safe_return(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    decoded = value
    for _ in range(2):
        decoded = unquote(decoded)
        if any(ord(char) < 32 or ord(char) == 127 for char in decoded) or "\\" in decoded:
            return None
    if value.startswith("//"):
        return None
    try:
        parsed = urlparse(value)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or not safe_return_path_allowed(parsed.path):
        return None
    return value


def run_detail_url(run_id: Any, return_url: str = "", fragment: str = "") -> str:
    url = f"/runs/{quote(str(run_id), safe='')}"
    if return_url:
        url = f"{url}?{urlencode({'return': return_url})}"
    return f"{url}{fragment}"

