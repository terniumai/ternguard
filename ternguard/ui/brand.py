"""Brand markup and data: the only place that names a logo file.

The dashboard shell (as data, drawn by React's AppShell) and the chat page (as markup) call these, so a logo,
the tab icon and the footer are placed the same way everywhere. Files are linked as vendored, never inlined or recolored.
"""

from __future__ import annotations

import importlib.metadata
import re
from functools import lru_cache
from html import escape as _escape
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from .static_assets import static_url

REPOSITORY_URL = "https://github.com/terniumai/ternguard"
TERNIUM_URL = "https://www.ternium.ai"

GUIDE_ROUTE = "/guides/"
TOP_LEVEL_GUIDES = ("README.md", "QUICKSTART.md", "CONTRIBUTING.md", "CHANGELOG.md", "CODE_OF_CONDUCT.md",
                    "SECURITY.md")

# Guides the footer links; paths are relative to the repository root.
GUIDES = (
    ("Run guide", "docs/run-guide.md"),
    ("API reference", "docs/api-contract.md"),
)

_DARK = "(prefers-color-scheme: dark)"
# Matches the 640px small breakpoint in tokens.css; below it the lockup does not fit beside the menu.
_NARROW = "(max-width: 639px)"

_LOCKUP = (453, 120)
_MARK = (120, 120)
_TERNIUM = (911, 289)


def package_version() -> Optional[str]:
    """The installed version, or None in a source checkout without package metadata."""
    try:
        return importlib.metadata.version("ternguard")
    except importlib.metadata.PackageNotFoundError:
        return None


@lru_cache(maxsize=None)
def repository_url() -> str:
    try:
        urls = importlib.metadata.metadata("ternguard").get_all("Project-URL") or []
    except importlib.metadata.PackageNotFoundError:
        urls = []
    for entry in urls:
        label, _, url = entry.partition(",")
        if label.strip().lower() == "repository" and url.strip():
            return url.strip().rstrip("/")
    return REPOSITORY_URL


@lru_cache(maxsize=None)
def guide_root() -> Optional[Path]:
    """The source checkout this package runs from, or None for a wheel or image install, which carry no docs."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").is_file() and (root / "docs").is_dir() else None


def servable_guide(path: str) -> bool:
    """Whether the dashboard may serve this repository path as a guide: no other file in the checkout is reachable."""
    parts = path.split("/")
    if "\\" in path or any(part in ("", ".", "..") for part in parts):
        return False
    if len(parts) == 1:
        return path in TOP_LEVEL_GUIDES
    if parts[0] == "docs":
        return path.endswith(".md")
    return parts[0] == "examples" and len(parts) == 2 and path.endswith(".py")


def local_guide(path: str) -> Optional[Path]:
    root = guide_root()
    if root is None or not servable_guide(path):
        return None
    file = (root / path).resolve()
    return file if file.is_file() and file.is_relative_to(root) else None


def guide_url(path: str) -> str:
    """The guide served from this checkout; otherwise the repository at this release's tag."""
    file, _, anchor = path.partition("#")
    if local_guide(file):
        return f"{GUIDE_ROUTE}{quote(file)}" + (f"#{anchor}" if anchor else "")
    return f"{repository_url()}/blob/{release_ref(package_version())}/{path}"


def release_ref(version: str) -> str:
    """The tag of a final release; a pre-release or dev build is never tagged, so it links to main."""
    return f"v{version}" if re.fullmatch(r"\d+(\.\d+)*", version or "") else "main"


def _source(name: str, media: str, size: tuple[int, int]) -> str:
    return f'<source media="{media}" srcset="{static_url(name)}" width="{size[0]}" height="{size[1]}">'


def _img(name: str, alt: str, size: tuple[int, int]) -> str:
    return f'<img src="{static_url(name)}" alt="{_escape(alt)}" width="{size[0]}" height="{size[1]}">'


def favicon_links() -> str:
    # The PNG comes first: a browser that reads SVG icons takes the later, scalable entry.
    return (
        f'<link rel="icon" type="image/png" href="{static_url("brand/ternguard-mark-light.png")}">'
        f'<link rel="icon" type="image/svg+xml" href="{static_url("brand/ternguard-mark-light.svg")}">'
    )


def _picture(sources, name: str, alt: str, size: tuple[int, int]) -> dict:
    return {"sources": [{"media": media, "src": static_url(file), "width": w, "height": h}
                        for file, media, (w, h) in sources],
            "img": {"src": static_url(name), "alt": alt, "width": size[0], "height": size[1]}}


def header_logo() -> dict:
    """The lockup, linking home; the shield alone on narrow screens."""
    return _picture((("brand/ternguard-mark-dark.svg", f"{_NARROW} and {_DARK}", _MARK),
                     ("brand/ternguard-mark-light.svg", _NARROW, _MARK),
                     ("brand/ternguard-logo-dark.svg", _DARK, _LOCKUP)),
                    "brand/ternguard-logo-light.svg", "ternguard", _LOCKUP)


def footer_data() -> dict:
    """The footer as data: Ternium's logo and link, the version, and the guides."""
    version = package_version()
    return {"href": TERNIUM_URL,
            "logo": _picture((("brand/ternium-logo-horizontal-white-trimmed.png", _DARK, _TERNIUM),),
                             "brand/ternium-logo-horizontal-trimmed.png", "Ternium", _TERNIUM),
            "version": f"ternguard {version if version else 'development build'}",
            "guides": [{"label": label, "href": guide_url(path)} for label, path in GUIDES]}


def mark() -> str:
    """The shield with the product name as its text alternative."""
    return (
        '<picture class="op-brand-mark">'
        + _source("brand/ternguard-mark-dark.svg", _DARK, _MARK)
        + _img("brand/ternguard-mark-light.svg", "ternguard", _MARK)
        + '</picture>'
    )


def footer(*, guides: bool = True) -> str:
    version = package_version()
    links = "".join(
        f'<a href="{_escape(guide_url(path))}">{_escape(label)}</a>' for label, path in GUIDES
    ) if guides else ""
    return (
        '<footer class="op-footer">'
        f'<a class="op-footer-brand" href="{TERNIUM_URL}"><picture>'
        + _source("brand/ternium-logo-horizontal-white-trimmed.png", _DARK, _TERNIUM)
        + _img("brand/ternium-logo-horizontal-trimmed.png", "Ternium", _TERNIUM)
        + '</picture></a>'
        f'<span class="op-footer-version">ternguard {_escape(version) if version else "development build"}</span>'
        + (f'<nav class="op-footer-links" aria-label="Guides">{links}</nav>' if links else "")
        + '</footer>'
    )
