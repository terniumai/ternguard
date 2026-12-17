"""Opt-in override of the provider SDKs' automatic retry count."""

from __future__ import annotations

import os
from typing import Any

API_MAX_RETRIES_ENV = "TERNGUARD_API_MAX_RETRIES"


def api_max_retries() -> int | None:
    """Retry count from ``TERNGUARD_API_MAX_RETRIES``; ``None`` keeps the SDK default.

    Parallel replays raise it so a burst of 429s waits instead of surfacing as a
    failed call. Backoff and ``retry-after`` handling stay the SDK's.
    """
    raw = os.environ.get(API_MAX_RETRIES_ENV, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{API_MAX_RETRIES_ENV} must be an integer, got {raw!r}") from None
    if value < 0:
        raise ValueError(f"{API_MAX_RETRIES_ENV} must be >= 0, got {value}")
    return value


def client_retry_kwargs() -> dict[str, Any]:
    retries = api_max_retries()
    return {} if retries is None else {"max_retries": retries}
