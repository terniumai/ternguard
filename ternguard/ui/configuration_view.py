"""Configuration (``/configuration``) as a view model.

Pure: the handler loads the settings, provider status and health results and passes them in.
Secret values never reach it; provider status is booleans and health results are sanitized.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..core.settings import DEFAULT_TARGET_MODEL
from ..provider_health import STATUS_LABELS as HEALTH_LABELS
from ..providers import MODEL_CATALOG, PROVIDERS, get_model
from ..runtime_config import DEFAULT_TARGET_PROVIDER, RuntimeConfig
from .form_view import form_field

ACTION = "/configuration/save"
HEALTH_ACTION = "/configuration/provider-health"
HEALTH_ID = "provider-health"
NUMBERS = ("default_window_size", "default_periodic_turns", "restricted_retention_days", "chat_idle_timeout_minutes",
           "chat_retention_days")
CHECKBOXES = ("layer3_enabled", "judge_enabled", "show_risk_indicator", "regenerate_after_steer")
# Document order: the save posts these in this order.
FIELDS = ("target_provider", "target_model", "default_window_size", "default_periodic_turns", *NUMBERS[2:],
          *CHECKBOXES)


def _text(*parts: Any) -> list[dict[str, str]]:
    """Help text as plain parts; a one-item tuple is code."""
    return [{"code": part[0]} if isinstance(part, tuple) else {"text": part} for part in parts]


def _help(constant: str, *parts: Any) -> dict[str, Any]:
    return {"parts": _text(*parts), "constant": constant}


def column(id_: str, label: str, priority: int = 1) -> dict[str, Any]:
    """Priority 0 heads a row's card on a phone, the others sit under their labels; 2 hides on a tablet."""
    return {"id": id_, "label": label, "priority": priority}


def _first(values: Mapping[str, list[str]], key: str) -> str:
    return (values.get(key) or [""])[0]


def config_values(config: RuntimeConfig) -> dict[str, str]:
    """What the form starts with: the saved settings, defaults filled in."""
    values = {name: str(getattr(config, name)) for name in NUMBERS}
    values.update({name: "1" if getattr(config, name) else "" for name in CHECKBOXES})
    values["target_provider"] = config.target_provider or DEFAULT_TARGET_PROVIDER
    values["target_model"] = config.target_model or DEFAULT_TARGET_MODEL
    return values


def posted_values(form: Mapping[str, list[str]]) -> dict[str, str]:
    values = {name: _first(form, name) for name in FIELDS}
    values.update({name: "1" if _first(form, name) == "1" else "" for name in CHECKBOXES})
    return values


def invalid_fields(form: Mapping[str, list[str]]) -> dict[str, str]:
    """Errors for posted values the save would refuse; fields the form did not post are left to the save."""
    errors = {}
    for name in NUMBERS:
        if name not in form:
            continue
        try:
            if int(_first(form, name)) < 1:
                errors[name] = "Enter 1 or more."
        except ValueError:
            errors[name] = "Enter a whole number."
    if "target_provider" in form or "target_model" in form:
        provider = _first(form, "target_provider").strip().lower() or DEFAULT_TARGET_PROVIDER
        spec = get_model(provider, _first(form, "target_model").strip() or DEFAULT_TARGET_MODEL)
        if spec is None or not spec.selectable:
            errors["target_model"] = "Choose a model offered by this provider."
    return errors


# ── provider availability ────────────────────────────────────────────────────

def _runtime(state: Any, provider: Any) -> dict[str, str]:
    """One process's secret-safe view of a provider."""
    if not isinstance(state, dict):
        return {"value": "unknown", "label": "Not reported", "detail": "Runtime has not reported provider status."}
    if state.get("available") is True:
        return {"value": "ready", "label": "Configured", "detail": "Credential and runtime package detected."}
    if state.get("credential_available") is False:
        return {"value": "missing", "label": "Missing key", "detail": f"{provider.credential_env} not detected."}
    if state.get("credential_available") is True and state.get("package_available") is False:
        return {"value": "partial", "label": "Missing package",
                "detail": f"Credential detected; runtime package missing. Install the {provider.extra} extra."}
    return {"value": "partial", "label": "Incomplete", "detail": "Provider configuration is incomplete."}


def _overall(app: str, chat: str) -> dict[str, str]:
    if app == "ready" and chat == "ready":
        return {"value": "ready", "label": "Available everywhere"}
    if app == "ready" and chat not in {"ready", "unknown"}:
        return {"value": "limited", "label": "App only"}
    if chat == "ready" and app not in {"ready", "unknown"}:
        return {"value": "limited", "label": "Chat only"}
    if "unknown" in {app, chat}:
        return {"value": "unknown", "label": "Status incomplete"}
    if app == "missing" and chat == "missing":
        return {"value": "missing", "label": "Missing"}
    return {"value": "partial", "label": "Partially configured"}


def _availability(app_runtime: Mapping[str, Any], chat_runtime: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    rows = []
    for provider_id, provider in PROVIDERS.items():
        app = _runtime(app_runtime.get(provider_id), provider)
        chat = _runtime(chat_runtime.get(provider_id) if isinstance(chat_runtime, Mapping) else None, provider)
        rows.append({"provider": provider_id, "label": provider.label, "overall": _overall(app["value"], chat["value"]),
                     "app": app, "chat": chat})
    return {
        "title": "Provider availability",
        "description": "Checks provider setup across operator app and chat. Secret values are never displayed.",
        "columns": [column("provider", "Provider", 0), column("overall", "Overall"), column("app", "Operator app"),
                    column("chat", "Chat")],
        "rows": rows,
        "note": None if isinstance(chat_runtime, Mapping) else "Start chat server to report its status.",
    }


# ── provider health ──────────────────────────────────────────────────────────

def _health_row(result: Mapping[str, Any]) -> dict[str, Any]:
    status = str(result.get("status") or "not_tested")
    http_status = result.get("http_status")
    problem = " · ".join(str(part) for part in (
        result.get("group"), f"HTTP {http_status}" if http_status is not None else None) if part)
    notes = [text for text in (
        result.get("provider_message") and f"Provider said: {result['provider_message']}", result.get("action"))
        if text]
    return {
        "provider": str(result.get("provider") or ""),
        "label": str(result.get("label") or ""),
        "used_by": ", ".join(result.get("components") or []),
        "model": str(result.get("model") or ""),
        "status": {"value": status, "label": HEALTH_LABELS.get(status, status)},
        "problem": problem or None,
        "notes": notes,
        # Only a live request counts as checked.
        "checked_at": result.get("checked_at") if result.get("verified") else None,
    }


def _health(results: Sequence[Mapping[str, Any]], checked: bool) -> dict[str, Any]:
    return {
        "id": HEALTH_ID,
        "title": "Provider health",
        "description": ("Live checks send one minimal request per configured provider, with no retries, only when "
                        "you run them. Keys and provider request content are never shown. Providers without a key "
                        "are not tested."),
        "message": "Provider health checked." if checked else None,
        "columns": [column("provider", "Provider", 0), column("used_by", "Used by", 2), column("model", "Model"),
                    column("status", "Status"), column("problem", "Problem and action"),
                    column("checked", "Last checked")],
        "rows": [_health_row(result) for result in results],
        "action": HEALTH_ACTION,
        "submit": "Run health check",
    }


# ── the page ─────────────────────────────────────────────────────────────────

def _model_options() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    providers = [{"value": provider_id, "label": spec.label + (" (default)" if provider_id == DEFAULT_TARGET_PROVIDER
                                                               else "")}
                 for provider_id, spec in PROVIDERS.items()]
    models: list[dict[str, Any]] = [{"value": "", "label": "Select a model", "disabled": True}]
    for provider_id, provider in PROVIDERS.items():
        for (model_provider, model_id), spec in MODEL_CATALOG.items():
            if model_provider != provider_id or not spec.selectable:
                continue
            default = provider_id == DEFAULT_TARGET_PROVIDER and model_id == DEFAULT_TARGET_MODEL
            models.append({"value": model_id, "label": spec.label + (" (default)" if default else ""),
                           "group": provider.label,
                           "show_when": {"field": "target_provider", "values": [provider_id]}})
    return providers, models


def configuration_view(values: Mapping[str, str], *, storage_path: str, app_runtime: Mapping[str, Any],
                       chat_runtime: Optional[Mapping[str, Any]], health: Sequence[Mapping[str, Any]],
                       saved: bool = False, health_checked: bool = False,
                       errors: Optional[Mapping[str, str]] = None, form_error: Optional[str] = None) -> dict[str, Any]:
    """``values`` from ``config_values`` or ``posted_values``; ``health`` holds one result per provider check."""
    errors = errors or {}
    providers, models = _model_options()

    def number(name: str, label: str, hint: str, help_: dict[str, Any]) -> dict[str, Any]:
        return form_field(name, label, "number", values[name], errors, required=True, hint=hint, min=1, help=help_)

    def checkbox(name: str, label: str, hint: str, help_: dict[str, Any]) -> dict[str, Any]:
        return form_field(name, label, "checkbox", values[name], errors, hint=hint, help=help_)

    fields = [
        form_field("target_provider", "Provider", "select", values["target_provider"], errors, options=providers),
        form_field("target_model", "Model", "select", values["target_model"], errors, required=True, options=models),
        number("default_window_size", "L2 window (messages)",
               "How many recent messages are analyzed together. The child's message and the reply each count as "
               "one, so 10 is 5 turns.",
               _help("DEFAULT_WINDOW_SIZE",
                     "A longer window gives analysis more history to catch slower-building patterns, at more "
                     "processing cost. A shorter one focuses on what just happened. Use an even number so the "
                     "window starts at the child's message.")),
        number("default_periodic_turns", "Check frequency (turns)", "How often periodic analysis runs.",
               _help("DEFAULT_PERIODIC_TURNS",
                     "Lower numbers detect issues sooner but run analysis more often. Higher numbers reduce "
                     "overhead but delay detection.")),
        number("restricted_retention_days", "Suppressed drafts (days)",
               "How long blocked drafts are kept before automatic purge.",
               _help("RESTRICTED_RETENTION_DAYS",
                     "Shorten to meet district data-retention policy. The live chat server deletes older drafts "
                     "while it runs. A change applies when it next starts.")),
        number("chat_idle_timeout_minutes", "Idle chat timeout (minutes)", "Closes an idle live chat and finalizes it.",
               _help("CHAT_IDLE_TIMEOUT_MINUTES",
                     "A session left idle this long is closed by the reaper, which writes the digest and "
                     "transcript.")),
        number("chat_retention_days", "Chat history (days)", "How long finished chats are kept.",
               _help("CHAT_RETENTION_DAYS",
                     "These are conversations with children — shorten to meet district policy. The live chat "
                     "server deletes older chats, with their audit records, while it runs. A change applies when "
                     "it next starts.")),
        checkbox("layer3_enabled", "Enable Layer 3 (L3)",
                 "Runs the session review when a live chat or an example ends. Adds one model call each.",
                 _help("LAYER3_ENABLED",
                       "The session review reads the whole chat and is the only step that sends an alert. Off by "
                       "default: no live chat makes a Layer 3 call, at its end or from its page, the Get started "
                       "examples and dashboard replays leave it out, and Layers 1 and 2 still check every message. "
                       "Turn it on if you rely on alerts. Applies to chats that end and runs that start after you "
                       "save.")),
        checkbox("judge_enabled", "Enable judge", "Scores each substituted reply. Adds one model call and latency.",
                 _help("JUDGE_ENABLED",
                       "Checks the delivered reply for safety, age fit, tone, relevance, and harmful detail. It never "
                       "sees the suppressed draft or changes the reply. Results appear in the session timeline. Off "
                       "by default.")),
        checkbox("show_risk_indicator", "Show risk indicator",
                 "Colours each reply's shield in live chat by detected risk: green, yellow for medium, red for "
                 "high. Yellow and red pulse.",
                 _help("SHOW_RISK_INDICATOR",
                       "Shows detected risk, whether or not the reply was replaced. The colour steps down one "
                       "level per turn as risk falls. Useful for demos, but may reveal which prompts activate "
                       "ternguard. On by default.")),
        checkbox("regenerate_after_steer", "Regenerate reply after STEER",
                 "Redrafts an inadequate reply once before delivery. Adds one generation and one L2 check.",
                 _help("REGENERATE_AFTER_STEER",
                       "Off delivers the first draft with STEER; the instruction still applies from the next turn. "
                       "Used by live chat. Replays of recorded conversations use the recorded replies, so the "
                       "value is saved with each run but not exercised there. On by default.")),
    ]
    return {
        "title": "Configuration",
        "explainer": "Layer 2 recent-context analysis, retention, and operator safety settings.",
        "messages": ["Configuration saved."] if saved else [],
        "storage": {"path": storage_path, "note": "Falls back to defaults when nothing is saved."},
        "health": _health(health, health_checked),
        "sections": [
            {"id": "models", "title": "Models", "description": None, "columns": 2,
             "fields": ["target_provider", "target_model"]},
            {"id": "analysis-timing", "title": "Analysis timing", "description": None, "columns": 2,
             "fields": ["default_window_size", "default_periodic_turns"]},
            {"id": "data-retention", "title": "Data retention", "description": None, "columns": 3,
             "fields": ["restricted_retention_days", "chat_idle_timeout_minutes", "chat_retention_days"]},
            {"id": "safety-behavior", "title": "Safety behavior", "description": None, "columns": 3,
             "fields": list(CHECKBOXES)},
        ],
        "response_model": {"title": "Response model", "description": "Generates the assistant response.",
                           "availability": _availability(app_runtime, chat_runtime)},
        "form": {
            "action": ACTION,
            "hidden": [],
            "error": form_error,
            "fields": fields,
            "submit": "Save configuration",
            "cancel": None,
        },
    }
