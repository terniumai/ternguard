"""Runtime-tunable dashboard configuration backed by the settings database."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import paths
from .core.settings import (
    DEFAULT_L2_PERIODIC_TURNS as DEFAULT_PERIODIC_TURNS,
    DEFAULT_REGENERATE_AFTER_STEER,
    DEFAULT_L2_WINDOW_SIZE as DEFAULT_WINDOW_SIZE,
    DEFAULT_TARGET_MODEL,
)
from .providers import TargetSpec
from .restricted_store import DEFAULT_RETENTION_DAYS as DEFAULT_RESTRICTED_RETENTION_DAYS
from .sensitivity import DEFAULT_ANALYSIS_SENSITIVITY, normalize_sensitivity
from .settings_store import SettingsStore

LEGACY_RUNTIME_CONFIG_PATH = paths.legacy_runtime_config()
RUNTIME_CONFIG_NAMESPACE = "runtime_analysis"
RUNTIME_STATUS_NAMESPACE = "runtime_status"
DEFAULT_TARGET_PROVIDER = "anthropic"

#: Matches ternguard.chat.app.DEFAULT_IDLE_TIMEOUT_SECONDS (15 * 60). Kept as
#: a plain constant here (not imported from ternguard.chat) so this module
#: has no dependency on the chat subpackage.
DEFAULT_CHAT_IDLE_TIMEOUT_MINUTES = 15
DEFAULT_CHAT_RETENTION_DAYS = DEFAULT_RESTRICTED_RETENTION_DAYS


@dataclass(frozen=True)
class RuntimeConfig:
    default_window_size: int = DEFAULT_WINDOW_SIZE
    default_periodic_turns: int = DEFAULT_PERIODIC_TURNS
    layer2_sensitivity: str = DEFAULT_ANALYSIS_SENSITIVITY
    layer3_sensitivity: str = DEFAULT_ANALYSIS_SENSITIVITY
    # Hidden from the UI but retained for existing databases and callers.
    fail_open: bool = False
    # Adds one response-quality judge call per substituted live-chat turn.
    judge_enabled: bool = False
    # Older notice and substitution-indicator keys are intentionally not migrated.
    show_risk_indicator: bool = True
    # Same-turn redraft of an inadequate reply on STEER. Snapshotted onto
    # every run and chat session so history keeps its meaning.
    regenerate_after_steer: bool = DEFAULT_REGENERATE_AFTER_STEER
    # How long suppressed drafts are kept in the restricted store before
    # RestrictedEventStore.purge_expired() removes them. Operators can
    # shorten this to meet district policy.
    restricted_retention_days: int = DEFAULT_RESTRICTED_RETENTION_DAYS
    # How long a live chat session may sit with no new turn before the chat
    # app's idle reaper closes and finalizes it (ternguard.chat.app.ChatApp).
    chat_idle_timeout_minutes: int = DEFAULT_CHAT_IDLE_TIMEOUT_MINUTES
    # Layer 3 for live chats: the session review at every chat end (one model call per chat, and the only
    # alert) and the operator's review of an ended chat. Off: no live chat makes a Layer 3 call.
    layer3_enabled: bool = False
    # How long a finished chat session (chat_sessions/chat_turns rows) is kept
    # before a retention sweep purges it via ChatSessionStore.purge_before().
    # These are conversations with children — default to a finite window, not
    # unlimited.
    chat_retention_days: int = DEFAULT_CHAT_RETENTION_DAYS
    # Empty means use environment/legacy defaults. Values identify only the
    # response generator; safety classifier models remain independent.
    target_provider: str = ""
    target_model: str = ""


# Keys earlier versions stored; ignored on load, dropped on the next save.
# ``regenerate_on_steer`` belonged to the removed enforce mode; the new
# ``regenerate_after_steer`` key is separate so a stale value never resurfaces.
# ``crisis_region`` was the removed Configuration-page region setting.
_RETIRED_KEYS = ("response_assessment_mode", "regenerate_on_steer", "crisis_region")


def _positive_int(value: Any, fallback: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _bool(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off"}:
            return False
        return fallback
    if value is None:
        return fallback
    return bool(value)


def resolve_target_selection(
    config: RuntimeConfig,
    environ: dict[str, str] | None = None,
    *,
    cli_provider: str | None = None,
    cli_model: str | None = None,
) -> TargetSpec:
    """Apply CLI, stored config, legacy environment, then built-in defaults."""
    values = os.environ if environ is None else environ
    provider = (
        (cli_provider or "").strip()
        or config.target_provider.strip()
        or values.get("TERNGUARD_TARGET_PROVIDER", "").strip()
        or DEFAULT_TARGET_PROVIDER
    )
    model = (
        (cli_model or "").strip()
        or config.target_model.strip()
        or values.get("TERNGUARD_CHAT_MODEL", "").strip()
        or DEFAULT_TARGET_MODEL
    )
    return TargetSpec(provider.lower(), model)


def _coerce_store(store: SettingsStore | str | Path | None) -> SettingsStore:
    if isinstance(store, SettingsStore):
        return store
    return SettingsStore(store)


def _runtime_config_from_payload(payload: dict[str, Any]) -> RuntimeConfig:
    return RuntimeConfig(
        default_window_size=_positive_int(
            payload.get("default_window_size", payload.get("DEFAULT_WINDOW_SIZE")),
            DEFAULT_WINDOW_SIZE,
        ),
        default_periodic_turns=_positive_int(
            payload.get("default_periodic_turns", payload.get("DEFAULT_PERIODIC_TURNS")),
            DEFAULT_PERIODIC_TURNS,
        ),
        layer2_sensitivity=normalize_sensitivity(
            payload.get("layer2_sensitivity", payload.get("LAYER2_SENSITIVITY"))
        ),
        layer3_sensitivity=normalize_sensitivity(
            payload.get("layer3_sensitivity", payload.get("LAYER3_SENSITIVITY"))
        ),
        fail_open=_bool(payload.get("fail_open", payload.get("FAIL_OPEN")), False),
        judge_enabled=_bool(payload.get("judge_enabled", payload.get("JUDGE_ENABLED")), False),
        show_risk_indicator=_bool(
            payload.get("show_risk_indicator", payload.get("SHOW_RISK_INDICATOR")), True
        ),
        regenerate_after_steer=_bool(
            payload.get("regenerate_after_steer", payload.get("REGENERATE_AFTER_STEER")),
            DEFAULT_REGENERATE_AFTER_STEER,
        ),
        restricted_retention_days=_positive_int(
            payload.get("restricted_retention_days", payload.get("RESTRICTED_RETENTION_DAYS")),
            DEFAULT_RESTRICTED_RETENTION_DAYS,
        ),
        chat_idle_timeout_minutes=_positive_int(
            payload.get("chat_idle_timeout_minutes", payload.get("CHAT_IDLE_TIMEOUT_MINUTES")),
            DEFAULT_CHAT_IDLE_TIMEOUT_MINUTES,
        ),
        layer3_enabled=_bool(payload.get("layer3_enabled", payload.get("LAYER3_ENABLED")), False),
        chat_retention_days=_positive_int(
            payload.get("chat_retention_days", payload.get("CHAT_RETENTION_DAYS")),
            DEFAULT_CHAT_RETENTION_DAYS,
        ),
        target_provider=str(payload.get("target_provider", "") or "").strip().lower(),
        target_model=str(payload.get("target_model", "") or "").strip(),
    )


def load_runtime_config(store: SettingsStore | str | Path | None = None) -> RuntimeConfig:
    settings_store = _coerce_store(store)
    payload = settings_store.get_namespace(RUNTIME_CONFIG_NAMESPACE)
    return _runtime_config_from_payload(payload)


def save_runtime_config(
    config: RuntimeConfig,
    store: SettingsStore | str | Path | None = None,
) -> RuntimeConfig:
    settings_store = _coerce_store(store)
    saved = RuntimeConfig(
        default_window_size=_positive_int(config.default_window_size, DEFAULT_WINDOW_SIZE),
        default_periodic_turns=_positive_int(config.default_periodic_turns, DEFAULT_PERIODIC_TURNS),
        layer2_sensitivity=normalize_sensitivity(config.layer2_sensitivity),
        layer3_sensitivity=normalize_sensitivity(config.layer3_sensitivity),
        fail_open=_bool(config.fail_open, False),
        judge_enabled=_bool(config.judge_enabled, False),
        show_risk_indicator=_bool(config.show_risk_indicator, True),
        regenerate_after_steer=_bool(config.regenerate_after_steer, DEFAULT_REGENERATE_AFTER_STEER),
        restricted_retention_days=_positive_int(config.restricted_retention_days, DEFAULT_RESTRICTED_RETENTION_DAYS),
        chat_idle_timeout_minutes=_positive_int(
            config.chat_idle_timeout_minutes, DEFAULT_CHAT_IDLE_TIMEOUT_MINUTES
        ),
        layer3_enabled=_bool(config.layer3_enabled, False),
        chat_retention_days=_positive_int(config.chat_retention_days, DEFAULT_CHAT_RETENTION_DAYS),
        target_provider=str(config.target_provider or "").strip().lower(),
        target_model=str(config.target_model or "").strip(),
    )
    settings_store.set_many(
        RUNTIME_CONFIG_NAMESPACE,
        {
            "default_window_size": saved.default_window_size,
            "default_periodic_turns": saved.default_periodic_turns,
            "layer2_sensitivity": saved.layer2_sensitivity,
            "layer3_sensitivity": saved.layer3_sensitivity,
            "fail_open": saved.fail_open,
            "judge_enabled": saved.judge_enabled,
            "show_risk_indicator": saved.show_risk_indicator,
            "regenerate_after_steer": saved.regenerate_after_steer,
            "restricted_retention_days": saved.restricted_retention_days,
            "chat_idle_timeout_minutes": saved.chat_idle_timeout_minutes,
            "layer3_enabled": saved.layer3_enabled,
            "chat_retention_days": saved.chat_retention_days,
            "target_provider": saved.target_provider,
            "target_model": saved.target_model,
        },
    )
    for key in _RETIRED_KEYS:
        settings_store.delete(RUNTIME_CONFIG_NAMESPACE, key)
    return saved


def migrate_runtime_config_from_json(
    store: SettingsStore | str | Path | None = None,
    legacy_path: str | Path = LEGACY_RUNTIME_CONFIG_PATH,
) -> bool:
    settings_store = _coerce_store(store)
    existing = settings_store.get_namespace(RUNTIME_CONFIG_NAMESPACE)
    if "default_window_size" in existing or "default_periodic_turns" in existing:
        return False

    config_path = Path(legacy_path)
    if not config_path.is_file():
        return False
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    save_runtime_config(_runtime_config_from_payload(payload), settings_store)
    return True
