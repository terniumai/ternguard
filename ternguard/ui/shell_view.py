"""The dashboard shell as data: logo, menu and footer, drawn around every screen by React's ``AppShell``."""

from __future__ import annotations

from typing import Any

from .. import app_features
from . import brand


def shell_view(active_path: str) -> dict[str, Any]:
    entry = app_features.active_entry(active_path)
    return {
        "home": "/",
        "logo": brand.header_logo(),
        "menu": [{"href": item.href, "label": item.label, "current": entry is not None and entry.href == item.href}
                 for item in app_features.menu()],
        "footer": brand.footer_data(),
    }
