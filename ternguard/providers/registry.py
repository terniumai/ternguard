"""Provider registry and secret-safe target availability resolution."""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple, Protocol

from .catalog import ModelSpec, get_model


class ChatBackend(Protocol):
    async def complete(
        self,
        *,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict[str, Any]],
        temperature: float | None = None,
        request_options: dict[str, Any] | None = None,
    ) -> str: ...


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    credential_env: str
    package: str
    extra: str
    base_url: str | None = None


PROVIDERS = {
    "anthropic": ProviderSpec("anthropic", "Anthropic", "ANTHROPIC_API_KEY", "anthropic", "anthropic"),
    "openai": ProviderSpec("openai", "OpenAI", "OPENAI_API_KEY", "openai", "openrouter"),
    "gemini": ProviderSpec(
        "gemini", "Google Gemini", "GEMINI_API_KEY", "openai", "openrouter",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
    ),
    "openrouter": ProviderSpec(
        "openrouter", "OpenRouter", "OPENROUTER_API_KEY", "openai", "openrouter",
        "https://openrouter.ai/api/v1",
    ),
    "xai": ProviderSpec(
        "xai", "xAI", "XAI_API_KEY", "openai", "openrouter", "https://api.x.ai/v1",
    ),
}


class TargetSpec(NamedTuple):
    provider: str
    model: str


@dataclass(frozen=True)
class TargetStatus:
    state: str
    provider: str
    model: str
    requires: str | None = None

    @property
    def available(self) -> bool:
        return self.state == "available"

    @property
    def status(self) -> str:
        return self.state

    @property
    def env_var(self) -> str | None:
        return self.requires if self.state == "missing_credential" else None

    @property
    def extra(self) -> str | None:
        return self.requires if self.state == "missing_package" else None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": self.state,
            "provider": self.provider,
            "model": self.model,
            "available": self.available,
        }
        if self.requires:
            payload["requires"] = self.requires
        return payload


PackageAvailable = Callable[[str], bool]


def _package_available(package: str) -> bool:
    return importlib.util.find_spec(package) is not None


def resolve_target(
    target: TargetSpec,
    environ: Mapping[str, str] | None = None,
    *,
    package_available: PackageAvailable = _package_available,
) -> TargetStatus:
    """Resolve one exact provider/model pair. Never selects another pair."""
    provider_id = target.provider.strip().lower()
    model_id = target.model.strip()
    provider = PROVIDERS.get(provider_id)
    model = get_model(provider_id, model_id)
    if provider is None or model is None or not model.selectable:
        return TargetStatus("unknown_model", provider_id, model_id)
    values = os.environ if environ is None else environ
    if not values.get(provider.credential_env, "").strip():
        return TargetStatus("missing_credential", provider_id, model_id, provider.credential_env)
    if not package_available(provider.package):
        return TargetStatus("missing_package", provider_id, model_id, provider.extra)
    return TargetStatus("available", provider_id, model_id)


def provider_runtime_status(
    environ: Mapping[str, str] | None = None,
    *,
    package_available: PackageAvailable = _package_available,
) -> dict[str, dict[str, bool]]:
    """Return process-local availability booleans. Credential values never enter result."""
    values = os.environ if environ is None else environ
    result: dict[str, dict[str, bool]] = {}
    for provider_id, provider in PROVIDERS.items():
        credential_available = bool(values.get(provider.credential_env, "").strip())
        package_is_available = package_available(provider.package)
        result[provider_id] = {
            "credential_available": credential_available,
            "package_available": package_is_available,
            "available": credential_available and package_is_available,
        }
    return result


def model_spec(target: TargetSpec) -> ModelSpec:
    found = get_model(target.provider, target.model)
    if found is None or not found.selectable:
        raise ValueError(f"unknown target model: {target.provider}/{target.model}")
    return found


def build_backend(target: TargetSpec, environ: Mapping[str, str] | None = None, *, usage: Any = None):
    """Build backend for an already-resolved target."""
    values = os.environ if environ is None else environ
    provider = PROVIDERS[target.provider]
    api_key = values[provider.credential_env]
    if target.provider == "anthropic":
        from .anthropic import AnthropicChatBackend

        backend = AnthropicChatBackend.from_api_key(api_key)
        if usage is not None:
            backend.backend.usage = usage
        return backend
    from .openai_compat import OpenAICompatibleBackend

    return OpenAICompatibleBackend(api_key=api_key, base_url=provider.base_url, usage=usage)


__all__ = [
    "PROVIDERS", "ChatBackend", "ProviderSpec", "TargetSpec", "TargetStatus", "build_backend",
    "model_spec", "provider_runtime_status", "resolve_target",
]
