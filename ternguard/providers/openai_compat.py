"""OpenAI-compatible Chat Completions target backend."""

from __future__ import annotations

from typing import Any

from ..token_usage import TokenUsage


class OpenAICompatibleBackend:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        client: Any = None,
        usage: TokenUsage | None = None,
    ) -> None:
        if client is None:
            try:
                from openai import AsyncOpenAI
            except ImportError:
                raise ImportError("openai package not installed. Run: pip install 'ternguard[openrouter]'")
            client_kwargs: dict[str, Any] = {"api_key": api_key}
            if base_url:
                client_kwargs["base_url"] = base_url
            client = AsyncOpenAI(**client_kwargs)
        self.client = client
        self.usage = usage or TokenUsage()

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
        options = dict(request_options or {})
        max_tokens_parameter = options.pop("max_tokens_parameter", "max_tokens")
        payload: dict[str, Any] = {
            "model": model,
            max_tokens_parameter: max_tokens,
            "messages": ([{"role": "system", "content": system}] if system else []) + messages,
            **options,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        response = await self.client.chat.completions.create(**payload)
        self.usage.record_openai(getattr(response, "usage", None))
        content = response.choices[0].message.content
        return (content or "").strip()


__all__ = ["OpenAICompatibleBackend"]
