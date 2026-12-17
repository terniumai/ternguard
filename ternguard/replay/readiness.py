"""What a local replay needs before it can start: the rule the engine uses to pick its message-check backend.

``run_transcript`` builds its message-check backend from :func:`replay_l1_provider`, and Get started reports
readiness from :func:`replay_readiness`, so the two cannot drift apart. Key values never leave this module;
only whether each one is set.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class L1Provider:
    id: str
    label: str
    key: str
    package: str
    extra: str


L1_PROVIDERS = {
    "openrouter": L1Provider("openrouter", "OpenRouter", "OPENROUTER_API_KEY", "openai", "openrouter"),
    "together": L1Provider("together", "Together AI", "TOGETHER_API_KEY", "together", "together"),
}
ANTHROPIC_KEY = "ANTHROPIC_API_KEY"


def _set(environ: Mapping[str, str], name: str) -> bool:
    return bool(environ.get(name, ""))


def replay_l1_provider(environ: Mapping[str, str]) -> str:
    """OpenRouter when its key is set, otherwise Together."""
    return "openrouter" if _set(environ, L1_PROVIDERS["openrouter"].key) else "together"


def package_installed(package: str) -> bool:
    return importlib.util.find_spec(package) is not None


@dataclass(frozen=True)
class Readiness:
    provider: L1Provider
    l1_key: bool
    package: bool
    anthropic_key: bool

    @property
    def ready(self) -> bool:
        return self.l1_key and self.package and self.anthropic_key

    @property
    def missing(self) -> list[str]:
        """What stops a run, in the order a newcomer fixes it."""
        items = []
        if not self.l1_key:
            items.append(f"{L1_PROVIDERS['openrouter'].key} (or {L1_PROVIDERS['together'].key}) is not set")
        elif not self.package:
            items.append(f"the {self.provider.package} package for {self.provider.label} is not installed")
        if not self.anthropic_key:
            items.append(f"{ANTHROPIC_KEY} is not set")
        return items


def replay_readiness(environ: Optional[Mapping[str, str]] = None, *,
                     package_available: Optional[Callable[[str], bool]] = None) -> Readiness:
    values = os.environ if environ is None else environ
    package_available = package_available or package_installed
    provider = L1_PROVIDERS[replay_l1_provider(values)]
    l1_key = _set(values, provider.key)
    if not l1_key:
        provider = L1_PROVIDERS["openrouter"]  # the one the setup guide asks for
    return Readiness(
        provider=provider,
        l1_key=l1_key,
        # Without a key there is no backend to import yet; checked once a key picks one.
        package=l1_key and package_available(provider.package),
        anthropic_key=_set(values, ANTHROPIC_KEY),
    )


__all__ = ["ANTHROPIC_KEY", "L1_PROVIDERS", "Readiness", "replay_l1_provider", "replay_readiness"]
