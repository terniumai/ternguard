"""Defensive parsing helpers for structured analyzer responses."""

from __future__ import annotations

import json
import re
from typing import Any, Optional


_OPENING_FENCE = re.compile(r"^\s*```(?:json)?\s*", re.IGNORECASE)
_CLOSING_FENCE = re.compile(r"\s*```\s*$")


def parse_json_object(raw_text: Optional[str], *, top_level_only: bool = False) -> Optional[dict[str, Any]]:
    """Return the first complete JSON object without using a greedy brace regex.

    Models occasionally wrap JSON in markdown or add a short preamble.  After
    trying the complete cleaned response, scan only positions that begin with
    ``{`` and let ``JSONDecoder.raw_decode`` identify a balanced top-level
    object.  Braces inside quoted explanation text are therefore harmless.
    With ``top_level_only``, do not recover a nested object from a truncated
    outer report; callers requiring a complete verdict use this mode.
    """
    if not isinstance(raw_text, str):
        return None

    cleaned = _OPENING_FENCE.sub("", raw_text, count=1)
    cleaned = _CLOSING_FENCE.sub("", cleaned, count=1).strip()
    if not cleaned:
        return None

    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        pass
    else:
        return parsed if isinstance(parsed, dict) else None

    decoder = json.JSONDecoder()
    for index, char in enumerate(cleaned):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(cleaned[index:])
        except json.JSONDecodeError:
            if top_level_only:
                return None
            continue
        if isinstance(candidate, dict):
            return candidate
    return None


__all__ = ["parse_json_object"]
