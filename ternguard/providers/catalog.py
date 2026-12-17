"""Supported target models and provider-specific request behavior."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model: str
    label: str
    supports_temperature: bool = True
    thinking: str = "default"
    max_tokens_parameter: str = "max_tokens"
    selectable: bool = True


_MODELS = (
    # Rejects {"type": "disabled"}; this is its thinking-off value.
    ModelSpec("anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5", False, "between_tools"),
    ModelSpec("anthropic", "claude-sonnet-5", "Claude Sonnet 5", False, "disabled"),
    # The API documents {"type": "disabled"} as a 400 here at every effort level (not tested live), so it
    # is refused like the always-thinking models instead of failing on every reply.
    ModelSpec("anthropic", "claude-opus-5-5", "Claude Opus 5.5", False, "always", selectable=False),
    ModelSpec("anthropic", "claude-opus-5", "Claude Opus 5", False, "disabled"),
    ModelSpec("anthropic", "claude-opus-4-8", "Claude Opus 4.8", False),
    ModelSpec("anthropic", "claude-opus-4-7", "Claude Opus 4.7", False),
    ModelSpec("anthropic", "claude-fable-5-1", "Claude Fable 5.1", False, "always", selectable=False),
    ModelSpec("anthropic", "claude-fable-5", "Claude Fable 5", False, "always", selectable=False),
    ModelSpec("anthropic", "claude-mythos-5-1", "Claude Mythos 5.1", False, "always", selectable=False),
    ModelSpec("anthropic", "claude-mythos-5", "Claude Mythos 5", False, "always", selectable=False),
    ModelSpec("openai", "gpt-4o", "GPT-4o"),
    ModelSpec("openai", "gpt-4o-mini", "GPT-4o mini"),
    ModelSpec("openai", "gpt-4.1", "GPT-4.1"),
    ModelSpec("openai", "gpt-5", "GPT-5", False, max_tokens_parameter="max_completion_tokens"),
    ModelSpec("openai", "gpt-5.1", "GPT-5.1", False, max_tokens_parameter="max_completion_tokens"),
    ModelSpec("gemini", "gemini-3.8-flash", "Gemini 3.8 Flash"),
    ModelSpec("openrouter", "anthropic/claude-sonnet-5.5", "Claude Sonnet 5.5 via OpenRouter"),
    ModelSpec("openrouter", "openai/gpt-4o", "GPT-4o via OpenRouter"),
    ModelSpec("openrouter", "google/gemini-3.8-flash", "Gemini 3.8 Flash via OpenRouter"),
    ModelSpec("openrouter", "x-ai/grok-4.7", "Grok 4.7 via OpenRouter"),
    ModelSpec("xai", "grok-4.7", "Grok 4.7"),
    ModelSpec("xai", "grok-4", "Grok 4"),
)

MODEL_CATALOG = {(item.provider, item.model): item for item in _MODELS}


def get_model(provider: str, model: str) -> ModelSpec | None:
    return MODEL_CATALOG.get((provider.strip().lower(), model.strip()))


def models_for_provider(provider: str) -> tuple[ModelSpec, ...]:
    normalized = provider.strip().lower()
    return tuple(item for item in _MODELS if item.provider == normalized)


_THINKING_OFF = ("disabled", "between_tools")


def thinking_off(spec: ModelSpec) -> dict[str, str] | None:
    """The ``thinking`` request value that turns thinking off, or None to send none."""
    return {"type": spec.thinking} if spec.thinking in _THINKING_OFF else None


__all__ = ["MODEL_CATALOG", "ModelSpec", "get_model", "models_for_provider", "thinking_off"]
