"""Allow-listed static files, shared by the dashboard and the chat app.

A request names a table key, never a path, so nothing outside the table can be served.
"""

from __future__ import annotations

import hashlib
import importlib.resources
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class StaticAsset:
    parts: tuple[str, ...]
    content_type: str


_CSS = "text/css; charset=utf-8"
_JS = "text/javascript; charset=utf-8"
_SVG = "image/svg+xml"
_PNG = "image/png"
_WOFF2 = "font/woff2"

STATIC_ASSETS: dict[str, StaticAsset] = {
    "brand/ternguard-logo-dark.svg": StaticAsset(("brand", "ternguard-logo-dark.svg"), _SVG),
    "brand/ternguard-logo-light.svg": StaticAsset(("brand", "ternguard-logo-light.svg"), _SVG),
    "brand/ternguard-mark-dark.svg": StaticAsset(("brand", "ternguard-mark-dark.svg"), _SVG),
    "brand/ternguard-mark-light.png": StaticAsset(("brand", "ternguard-mark-light.png"), _PNG),
    "brand/ternguard-mark-light.svg": StaticAsset(("brand", "ternguard-mark-light.svg"), _SVG),
    "brand/ternium-colors.css": StaticAsset(("brand", "ternium-colors.css"), _CSS),
    "brand/ternium-logo-horizontal-trimmed.png": StaticAsset(("brand", "ternium-logo-horizontal-trimmed.png"), _PNG),
    "brand/ternium-logo-horizontal-white-trimmed.png": StaticAsset(
        ("brand", "ternium-logo-horizontal-white-trimmed.png"), _PNG),
    "chat.css": StaticAsset(("chat.css",), _CSS),
    "chat.js": StaticAsset(("chat.js",), _JS),
    "datetime.js": StaticAsset(("datetime.js",), _JS),
    "fonts/raleway-latin-wght-normal.woff2": StaticAsset(("fonts", "raleway-latin-wght-normal.woff2"), _WOFF2),
    "operator.css": StaticAsset(("operator.css",), _CSS),
    "operator/operator.js": StaticAsset(("operator", "operator.js"), _JS),
    "tokens.css": StaticAsset(("tokens.css",), _CSS),
}

CHAT_ASSETS = frozenset({
    "brand/ternium-colors.css", "tokens.css", "chat.css", "chat.js", "datetime.js",
    "fonts/raleway-latin-wght-normal.woff2",
    "brand/ternguard-mark-dark.svg", "brand/ternguard-mark-light.png", "brand/ternguard-mark-light.svg",
    "brand/ternium-logo-horizontal-trimmed.png", "brand/ternium-logo-horizontal-white-trimmed.png",
})

IMMUTABLE = "private, max-age=31536000, immutable"
# An unversioned or stale URL must not pin an old file in the browser.
REVALIDATE = "no-cache"


@lru_cache(maxsize=None)
def _packaged(name: str) -> bytes:
    return importlib.resources.files("ternguard").joinpath("static", *STATIC_ASSETS[name].parts).read_bytes()


def asset_bytes(name: str, root: Optional[Path] = None) -> Optional[bytes]:
    """The file's bytes, or None for a name outside the table or a file that is missing."""
    asset = STATIC_ASSETS.get(name)
    if asset is None:
        return None
    try:
        return _packaged(name) if root is None else root.joinpath(*asset.parts).read_bytes()
    except OSError:
        return None


def version_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def static_url(name: str) -> str:
    data = asset_bytes(name)
    if data is None:
        return f"/static/{name}"
    return f"/static/{name}?v={version_of(data)}"


def static_response(name: str, version: str, root: Optional[Path] = None) -> Optional[tuple[bytes, list[tuple[str, str]]]]:
    """Body and headers for ``GET /static/<name>?v=<version>``, or None when it is not served."""
    data = asset_bytes(name, root)
    if data is None:
        return None
    cache = IMMUTABLE if version and version == version_of(data) else REVALIDATE
    return data, [
        ("Content-Type", STATIC_ASSETS[name].content_type),
        ("Content-Length", str(len(data))),
        ("Cache-Control", cache),
        ("X-Content-Type-Options", "nosniff"),
    ]
