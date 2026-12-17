"""Per-stage token accounting.

A run's cost is spread across four independent model calls per turn
(L1 on the user message, the draft generator, L1 on the draft, L2), plus the
judge on substituted turns. Which of those dominates is not obvious from the
code — it depends on policy size, draft length, and how often L2 runs — so
this module lets each backend tally what it actually spent instead of leaving
the question to estimation.

The counters also make prompt-cache effectiveness observable. A cached prefix
is invisible in behavior: the model returns the same thing whether the cache
hit or missed, so a silent cache regression (a policy edit that changes the
prefix, a model swap, a prompt built with a timestamp in it) shows up only as
a bill. ``cache_read_input_tokens`` vs ``cache_creation_input_tokens`` is the
signal that it is working.

Accumulators are thread-safe: Layer 1's async wrapper dispatches through
``asyncio.to_thread``, so with ``--concurrency`` above 1 several real threads
record into the same counter.
"""

from __future__ import annotations

import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class TokenUsage:
    """Running token totals for one model-calling component."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    #: Tokens served from a cached prefix, billed at a fraction of input rate.
    cache_read_input_tokens: int = 0
    #: Tokens written to the cache, billed at a premium over the input rate.
    cache_creation_input_tokens: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def record(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_input_tokens: int = 0,
        cache_creation_input_tokens: int = 0,
    ) -> None:
        for target in (self, CALL_USAGE.get()):
            if target is None:
                continue
            with target._lock:
                target.calls += 1
                target.input_tokens += int(input_tokens or 0)
                target.output_tokens += int(output_tokens or 0)
                target.cache_read_input_tokens += int(cache_read_input_tokens or 0)
                target.cache_creation_input_tokens += int(cache_creation_input_tokens or 0)

    def record_anthropic(self, usage: Any) -> None:
        """Record from an Anthropic ``response.usage`` object.

        Tolerant of missing fields: the cache counters are absent on responses
        that never had caching applied, and a backend error should not take the
        run down over accounting.
        """
        if usage is None:
            return
        self.record(
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
        )

    def record_openai(self, usage: Any) -> None:
        """Record from an OpenAI-shaped ``usage`` object — the form OpenRouter
        and Together return for the LlamaGuard backends."""
        if usage is None:
            return
        self.record(
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
        )

    @property
    def total_input_tokens(self) -> int:
        """Every input token the component was billed for, cached or not.
        ``input_tokens`` alone is only the uncached remainder — reading it as
        the total is the classic way to conclude an agent used far fewer
        tokens than it did."""
        return self.input_tokens + self.cache_read_input_tokens + self.cache_creation_input_tokens

    @property
    def cache_hit_rate(self) -> Optional[float]:
        """Share of input tokens served from cache. ``None`` when nothing was
        cacheable, which is distinct from 0.0 (caching configured but missing)."""
        cacheable = self.total_input_tokens
        if not cacheable:
            return None
        return round(self.cache_read_input_tokens / cacheable, 6)

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "total_input_tokens": self.total_input_tokens,
            "cache_hit_rate": self.cache_hit_rate,
        }


#: What the calls of one stage spent, wherever they run: overlapping stages share a backend's running totals.
CALL_USAGE: ContextVar[Optional[TokenUsage]] = ContextVar("call_usage", default=None)


__all__ = ["CALL_USAGE", "TokenUsage"]
