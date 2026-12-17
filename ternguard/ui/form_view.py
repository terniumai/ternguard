"""The field model forms share: each field carries its value and error, so a refused save shows the input again."""

from __future__ import annotations

from typing import Any, Mapping, Optional


def form_field(name: str, label: str, kind: str, value: str, errors: Mapping[str, str], *, required: bool = False,
               hint: Optional[str] = None, options: Optional[list[dict[str, Any]]] = None,
               show_when: Optional[dict[str, Any]] = None, **extra: Any) -> dict[str, Any]:
    """``kind`` is select, text, textarea, number or checkbox; a checkbox's value is "1" when checked, else ""."""
    return {"name": name, "label": label, "kind": kind, "value": value, "options": options or [],
            "hint": hint, "error": errors.get(name), "required": required, "show_when": show_when, **extra}
