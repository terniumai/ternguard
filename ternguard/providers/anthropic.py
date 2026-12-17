"""Anthropic Messages adapter for target response generation."""

from __future__ import annotations

from typing import Any

from ..anthropic_backend import AnthropicBackend, AnthropicMessagesBackend


class AnthropicChatBackend:
    def __init__(self, backend: AnthropicBackend) -> None:
        self.backend = backend

    @classmethod
    def from_api_key(cls, api_key: str) -> "AnthropicChatBackend":
        return cls(AnthropicMessagesBackend(api_key))

    @property
    def usage(self):
        return getattr(self.backend, "usage", None)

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
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": messages,
            "temperature": temperature,
        }
        if request_options:
            kwargs["request_options"] = request_options
        return await self.backend.complete(**kwargs)


__all__ = ["AnthropicChatBackend"]
