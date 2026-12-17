"""ternguard's own secrets for a local moderation API, generated only where left blank."""

from __future__ import annotations

import secrets
from typing import Mapping


def _first_key(environ: Mapping[str, str], name: str) -> str:
    return next((key.strip() for key in environ.get(name, "").split(",") if key.strip()), "")


def missing_api_keys(environ: Mapping[str, str]) -> dict[str, str]:
    """New values for the blank local keys; the client key is one the server lets read diagnostics."""
    generated: dict[str, str] = {}
    if not environ.get("TERNGUARD_STATE_KEY", "").strip():
        generated["TERNGUARD_STATE_KEY"] = secrets.token_urlsafe(32)
    if not _first_key(environ, "TERNGUARD_API_KEYS"):
        key = secrets.token_urlsafe(24)
        generated["TERNGUARD_API_KEYS"] = key
        if not _first_key(environ, "TERNGUARD_DIAGNOSTIC_API_KEYS"):
            generated["TERNGUARD_DIAGNOSTIC_API_KEYS"] = key
    if not environ.get("TERNGUARD_API_KEY", "").strip():
        merged = {**environ, **generated}
        client = _first_key(merged, "TERNGUARD_DIAGNOSTIC_API_KEYS") or _first_key(merged, "TERNGUARD_API_KEYS")
        if client:
            generated["TERNGUARD_API_KEY"] = client
    return generated


def local_key_updates(saved: Mapping[str, str], environ: Mapping[str, str]) -> dict[str, str]:
    """Fill local defaults without copying an operator's environment credentials to disk."""
    generated = missing_api_keys({**saved, **environ})
    if _first_key(environ, "TERNGUARD_API_KEYS") or _first_key(environ, "TERNGUARD_DIAGNOSTIC_API_KEYS"):
        generated.pop("TERNGUARD_API_KEY", None)
    return generated


__all__ = ["local_key_updates", "missing_api_keys"]
