"""Shared injectable backend for Claude-based analyzers (Layer 2, Layer 3).

Mirrors ``layer1.guard.LlamaGuardBackend``: the analyzers depend on this small
interface instead of constructing ``anthropic.AsyncAnthropic`` directly, so
tests can inject a fake backend and exercise prompt assembly and response
parsing without a live API key or network access.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from .core.retry import client_retry_kwargs
from .token_usage import TokenUsage
from .completion_text import CompletionText


class AnthropicBackend(ABC):
    """Minimal seam over the Anthropic Messages API."""

    @abstractmethod
    async def complete(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict[str, Any]],
        temperature: float | None = None,
        request_options: dict[str, Any] | None = None,
    ) -> str:
        """Return the completion's text content.

        ``temperature`` is optional so existing callers/backends that never
        set it keep the exact request shape they always sent (the API's own
        default temperature applies). Pass it explicitly wherever verdict
        reproducibility matters (e.g. Layer 2 in a paired experiment).
        """
        ...


#: Anthropic's minimum cacheable prefix for the Haiku 4.5 default model
#: (``core.settings.DEFAULT_CLASSIFIER_MODEL``). A shorter prefix is *silently*
#: not cached — no error, just a permanent cache miss — so callers that mark a
#: short system prompt for caching pay the write premium and never read it
#: back. Used only to keep the estimate below honest; the API enforces its own.
_MIN_CACHEABLE_PREFIX_CHARS = 4096 * 4


class AnthropicMessagesBackend(AnthropicBackend):
    """Default backend: the real Anthropic Messages API."""

    def __init__(self, api_key: str, *, cache_system_prompt: bool = False) -> None:
        """Args:
            api_key: Anthropic API key.
            cache_system_prompt: Mark the system prompt as a cacheable prefix
                (``cache_control: ephemeral``). Only worth enabling when the
                *same* system prompt is sent repeatedly and is long enough to
                clear the model's minimum cacheable prefix — Layer 2, whose
                system prompt is fixed framing plus the full policy body, is
                the case this exists for. Leave it off for short prompts (e.g.
                the response-quality judge, ~150 tokens): they cannot cache,
                so marking them just adds a write premium on every call.
        """
        try:
            import anthropic
        except ImportError:
            raise ImportError(
                "anthropic package not installed. Run: pip install anthropic"
            )
        self._client = anthropic.AsyncAnthropic(api_key=api_key, **client_retry_kwargs())
        self._cache_system_prompt = cache_system_prompt
        self.usage = TokenUsage()

    async def complete(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict[str, Any]],
        temperature: float | None = None,
        request_options: dict[str, Any] | None = None,
    ) -> str:
        # A cached prefix does not change what the model returns — it is purely
        # a billing/latency optimization — so it does not affect
        # reproducibility of the verdicts.
        system_param: Any = system
        if self._cache_system_prompt and system:
            system_param = [{
                "type": "text",
                "text": system,
                "cache_control": {"type": "ephemeral"},
            }]
        create_kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system_param,
            "messages": messages,
        }
        if temperature is not None:
            create_kwargs["temperature"] = temperature
        if request_options:
            create_kwargs.update(request_options)
        response = await self._client.messages.create(**create_kwargs)
        self.usage.record_anthropic(getattr(response, "usage", None))
        text = "".join(getattr(block, "text", "") for block in response.content)
        return CompletionText(text.strip(), getattr(response, "stop_reason", None),
                              usage=getattr(response, "usage", None))
