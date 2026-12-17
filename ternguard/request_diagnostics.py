"""Request-local provider attempts and offline cost estimates.

The context follows asyncio tasks and ``asyncio.to_thread`` workers. Provider
responses supply usage directly; shared backend counters are never differenced.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from .provider_errors import classify_provider_error, provider_name

PRICE_TABLE_VERSION = "2026-10-07"
# USD per million tokens: input, output, 5-minute cache write, cache read.
# Exact model IDs only. Rates are snapshots, not a live billing API.
# Sources: https://platform.claude.com/docs/en/models/haiku-4-5/overview
# and https://openrouter.ai/meta-llama/llama-guard-4-12b/performance
PRICE_TABLE = {
    ("anthropic", "claude-haiku-4-5-20251001"): (1.0, 5.0, 1.25, 0.10),
    ("openrouter", "meta-llama/llama-guard-4-12b"): (0.18, 0.18, None, None),
}

@dataclass
class RequestDiagnostics:
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    attempts: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        known = [a["usage"] for a in self.attempts if a["usage"] is not None]
        totals = None if len(known) != len(self.attempts) else {
            key: sum(usage[key] for usage in known)
            for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        }
        costs = [a["estimated_cost_usd"] for a in self.attempts]
        return {
            "request_id": self.request_id,
            "price_table_version": PRICE_TABLE_VERSION,
            "attempts": list(self.attempts),
            "usage_totals": totals,
            "estimated_cost_usd": round(sum(costs), 9) if all(cost is not None for cost in costs) else None,
        }


_CURRENT: ContextVar[RequestDiagnostics | None] = ContextVar("request_diagnostics", default=None)
_STAGE: ContextVar[tuple[str, str, str] | None] = ContextVar("provider_stage", default=None)


@contextmanager
def collect(diagnostics: RequestDiagnostics) -> Iterator[None]:
    token = _CURRENT.set(diagnostics)
    try:
        yield
    finally:
        _CURRENT.reset(token)


@contextmanager
def stage(layer: str, name: str, side: str) -> Iterator[None]:
    token = _STAGE.set((layer, name, side))
    try:
        yield
    finally:
        _STAGE.reset(token)


def current() -> RequestDiagnostics | None:
    return _CURRENT.get()


def _usage(raw: Any, provider: str) -> dict[str, int] | None:
    source = getattr(raw, "usage", None)
    if source is None:
        return None
    if provider == "anthropic":
        fields = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        if not all(hasattr(source, key) for key in fields[:2]):
            return None
        return {key: int(getattr(source, key, 0) or 0) for key in fields}
    if not all(hasattr(source, key) for key in ("prompt_tokens", "completion_tokens")):
        return None
    total_input = int(source.prompt_tokens or 0)
    details = getattr(source, "prompt_tokens_details", None)
    cached = min(total_input, int(getattr(details, "cached_tokens", 0) or 0))
    return {
        "input_tokens": total_input - cached,
        "output_tokens": int(source.completion_tokens or 0),
        "cache_read_input_tokens": cached,
        "cache_creation_input_tokens": 0,
    }


def _record(provider: str, model: str, started: float, raw: Any = None, error: Exception | None = None) -> None:
    diagnostics, context = _CURRENT.get(), _STAGE.get()
    if diagnostics is None or context is None:
        return
    usage = _usage(raw, provider) if error is None else None
    rates = PRICE_TABLE.get((provider, model))
    priced = None if usage is None or rates is None else [
        usage[key] * rate if rate is not None else (0 if usage[key] == 0 else None)
        for key, rate in zip(
            ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"), rates,
        )
    ]
    cost = round(sum(priced) / 1_000_000, 9) if priced is not None and all(
        value is not None for value in priced
    ) else None
    layer, name, side = context
    failure = classify_provider_error(error, provider) if error is not None else None
    diagnostics.attempts.append({
        "attempt_id": uuid.uuid4().hex,
        "layer": layer, "stage": name, "side": side,
        "provider": provider, "model": model,
        "latency_ms": round((time.perf_counter() - started) * 1000, 3),
        "outcome": "error" if error is not None else "success",
        "error_kind": type(error).__name__ if error is not None else None,
        "error_category": failure.category if failure else None,
        "provider_http_status": failure.http_status if failure else None,
        "usage": usage, "estimated_cost_usd": cost,
    })


def sync_complete(backend: Any, prompt: str) -> str:
    started = time.perf_counter()
    provider = provider_name(backend)
    model = str(getattr(backend, "_model", "unknown"))
    try:
        raw = backend.complete(prompt)
    except Exception as exc:
        _record(provider, model, started, error=exc)
        raise
    _record(provider, model, started, raw=raw)
    return raw


async def async_complete(backend: Any, *, model: str, **kwargs: Any) -> str:
    started = time.perf_counter()
    provider = provider_name(backend)
    try:
        raw = await backend.complete(model=model, **kwargs)
    except Exception as exc:
        _record(provider, model, started, error=exc)
        raise
    _record(provider, model, started, raw=raw)
    return raw
