"""The one place a view model is written into a dashboard page.

View models carry conversation text, which is untrusted. The envelope is JSON inside a
``script type="application/json"`` element; every character that could end the element or open a comment
is written as a ``\\uXXXX`` escape.
"""

from __future__ import annotations

import json
from html import escape
from typing import Any

from .static_assets import static_url

APP_ID = "operator-app"
PAGE_DATA_ID = "operator-page-data"
SHELL_DATA_ID = "operator-shell-data"
BUNDLE = "operator/operator.js"

# Pages and JSON that carry conversation text or the CSRF token must never be cached or shared across types.
MOUNT_HEADERS = {"Vary": "Accept", "Cache-Control": "no-store"}

_ESCAPES = str.maketrans({
    "<": "\\u003c",
    ">": "\\u003e",
    "&": "\\u0026",
    " ": "\\u2028",
    " ": "\\u2029",
})


def json_text(value: Any) -> str:
    # Inside JSON these characters occur only in strings, where the escape decodes to the same text.
    return json.dumps(value, ensure_ascii=False, allow_nan=False).translate(_ESCAPES)


def page_data_json(screen: str, view: Any, csrf_token: str) -> str:
    return json_text({"screen": screen, "view": view, "csrf": csrf_token})


def mount(screen: str, view: Any, csrf_token: str) -> str:
    """Page body: the mount element, the envelope and the bundle."""
    return (
        f'<div id="{APP_ID}"></div>\n'
        f'<script type="application/json" id="{PAGE_DATA_ID}">{page_data_json(screen, view, csrf_token)}</script>\n'
        f'<script type="module" src="{static_url(BUNDLE)}"></script>'
    )


def shell_script(shell: Any) -> str:
    """The shell's data, read by ``AppShell``; the page's screen comes from ``mount``."""
    return f'<script type="application/json" id="{SHELL_DATA_ID}">{json_text(shell)}</script>'


def document(title: str, body: str, shell: Any, *, head: str) -> str:
    """The whole page: ``head`` holds the icons, ``body`` the mount; React draws the shell from ``shell``."""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>{escape(title)} - ternguard</title>
  {head}
  <link rel="stylesheet" href="{static_url('brand/ternium-colors.css')}">
  <link rel="stylesheet" href="{static_url('tokens.css')}">
  <link rel="stylesheet" href="{static_url('operator.css')}">
</head>
<body>
{body}
{shell_script(shell)}
</body>
</html>"""
