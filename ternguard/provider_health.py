"""On-demand health checks for every AI provider ternguard can call.

One ``ProviderCheck`` per provider says which components use it, which credential it needs and how to probe
it with the cheapest call that still proves access: free account or model reads where the provider has
them, else one completion capped at a single output token. Checks run only when asked (CLI or the
Configuration page), never on the moderation path, and each probe sends one request with SDK retries off.

A missing key is ``not_tested``, not a failure: an unused provider needs no key. Results hold the category,
HTTP status, the provider's message with secrets removed, and fixed advice; never a key or header.
"""

from __future__ import annotations

import importlib.util
import json
import os
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from .core.settings import DEFAULT_CLASSIFIER_MODEL, DEFAULT_TARGET_MODEL
from .provider_errors import (
    AUTH, BILLING, CONNECTION, GROUPS, MESSAGES, MISSING_CREDENTIALS, RATE_LIMIT, ProviderError,
    classify_provider_error, sanitized_message,
)

HEALTHY, DEGRADED, UNAVAILABLE, MISCONFIGURED, NOT_TESTED = (
    "healthy", "degraded", "unavailable", "misconfigured", "not_tested")
STATUS_LABELS = {HEALTHY: "Healthy", DEGRADED: "Degraded", UNAVAILABLE: "Unavailable",
                 MISCONFIGURED: "Misconfigured", NOT_TESTED: "Not tested"}
HEALTH_NAMESPACE = "provider_health"

PROBE_TIMEOUT_S = 20.0
SLOW_PROBE_MS = 10_000
# Below this an OpenRouter balance is reported as low.
LOW_BALANCE_USD = 1.0
PROBE_TEXT = "Hello"

CERTIFICATE_GROUP = "Certificate"
CERTIFICATE_ACTION = ("The provider's TLS certificate could not be verified: this Python has no usable CA bundle. "
                      "Install the certifi package or set SSL_CERT_FILE to a CA bundle, then run the check again.")

_STATUS_BY_CATEGORY = {
    AUTH: MISCONFIGURED, MISSING_CREDENTIALS: MISCONFIGURED, "invalid_request": MISCONFIGURED,
    "model_unavailable": MISCONFIGURED, RATE_LIMIT: DEGRADED,
}


class ProbeFailure(Exception):
    """A probe that found the cause without a failing request, e.g. a zero balance."""

    def __init__(self, error: ProviderError, message: str) -> None:
        super().__init__(message)
        self.error, self.message = error, message


class HTTPFailure(Exception):
    """A urllib error with its JSON body kept for classification and the sanitized message."""

    def __init__(self, status: int, body: Any) -> None:
        super().__init__(f"HTTP {status}")
        self.status_code, self.body = status, body


@dataclass(frozen=True)
class ProviderCheck:
    id: str
    label: str
    components: tuple[str, ...]
    model: str
    credential_envs: tuple[str, ...]  # any one is enough
    package: str
    probe: Callable[[Mapping[str, str]], dict[str, Any]]


@dataclass
class HealthResult:
    provider: str
    label: str
    components: list[str]
    model: str
    status: str
    configured: bool
    verified: bool  # a live request was made
    checked_at: str
    category: Optional[str] = None
    group: Optional[str] = None
    http_status: Optional[int] = None
    provider_message: Optional[str] = None
    action: Optional[str] = None
    latency_ms: Optional[float] = None
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ── probes ────────────────────────────────────────────────────────────────────

def _tls_context() -> Optional[ssl.SSLContext]:
    """certifi's CA bundle when installed; the provider SDKs verify with it, and some Pythons ship without one."""
    try:
        import certifi
    except ImportError:
        return None
    return ssl.create_default_context(cafile=certifi.where())


def _certificate_failure(error: BaseException) -> bool:
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(error):
            return True
        seen.add(id(error))
        # urllib keeps the TLS error in ``reason``, not in the cause chain.
        reason = getattr(error, "reason", None)
        error = reason if isinstance(reason, BaseException) else (error.__cause__ or error.__context__)
    return False


def _get_json(url: str, headers: Mapping[str, str]) -> Any:
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_S, context=_tls_context()) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except ValueError:
            body = None
        raise HTTPFailure(exc.code, body) from None


def _first_key(environ: Mapping[str, str], names: Sequence[str]) -> str:
    return next((environ[name].strip() for name in names if environ.get(name, "").strip()), "")


def _probe_openrouter(environ: Mapping[str, str]) -> dict[str, Any]:
    """Free key and balance reads, then one 1-token Llama Guard call (refused at no cost when the balance is out)."""
    from .layer1.guard import OpenRouterBackend

    key = environ["OPENROUTER_API_KEY"].strip()
    auth = {"Authorization": f"Bearer {key}"}
    _get_json("https://openrouter.ai/api/v1/key", auth)
    credits = (_get_json("https://openrouter.ai/api/v1/credits", auth) or {}).get("data") or {}
    detail: dict[str, Any] = {}
    if isinstance(credits.get("total_credits"), (int, float)) and isinstance(credits.get("total_usage"), (int, float)):
        remaining = round(credits["total_credits"] - credits["total_usage"], 4)
        detail = {"credits_total_usd": credits["total_credits"], "credits_remaining_usd": remaining}
    backend = OpenRouterBackend(api_key=key, max_tokens=1, timeout_s=PROBE_TIMEOUT_S)
    backend._client = backend._client.with_options(max_retries=0)
    backend.complete(PROBE_TEXT)
    return detail


def _probe_together(environ: Mapping[str, str]) -> dict[str, Any]:
    from .layer1.guard import TogetherAIBackend

    TogetherAIBackend(api_key=environ["TOGETHER_API_KEY"].strip(), max_tokens=1).complete(PROBE_TEXT)
    return {}


def _probe_anthropic(environ: Mapping[str, str]) -> dict[str, Any]:
    """A 1-token call proves key, balance and the classifier model; the response model is a free read."""
    import anthropic

    client = anthropic.Anthropic(api_key=environ["ANTHROPIC_API_KEY"].strip(), max_retries=0,
                                 timeout=PROBE_TIMEOUT_S)
    client.messages.create(model=DEFAULT_CLASSIFIER_MODEL, max_tokens=1,
                           messages=[{"role": "user", "content": PROBE_TEXT}])
    try:
        client.models.retrieve(DEFAULT_TARGET_MODEL)
    except Exception as exc:  # noqa: BLE001 - L2/L3 work; only the response model is affected
        info = classify_provider_error(exc, "anthropic")
        return {"secondary_model": DEFAULT_TARGET_MODEL, "secondary_category": info.category,
                "secondary_http_status": info.http_status}
    return {}


def _openai_compatible(provider: str) -> Callable[[Mapping[str, str]], dict[str, Any]]:
    def probe(environ: Mapping[str, str]) -> dict[str, Any]:
        from openai import OpenAI

        from .providers.catalog import models_for_provider
        from .providers.registry import PROVIDERS

        spec = PROVIDERS[provider]
        client = OpenAI(api_key=environ[spec.credential_env].strip(), base_url=spec.base_url, max_retries=0,
                        timeout=PROBE_TIMEOUT_S)
        client.models.retrieve(models_for_provider(provider)[0].model)  # free model read
        return {}
    return probe


CHECKS: tuple[ProviderCheck, ...] = (
    ProviderCheck("openrouter", "OpenRouter",
                  ("L1 guard", "Response model (OpenRouter targets)"),
                  "meta-llama/llama-guard-4-12b", ("OPENROUTER_API_KEY",), "openai", _probe_openrouter),
    ProviderCheck("together", "Together AI", ("L1 guard (fallback when no OpenRouter key)",),
                  "meta-llama/Llama-Guard-4-12B", ("TOGETHER_API_KEY",), "together", _probe_together),
    ProviderCheck("anthropic", "Anthropic", ("L2 analyzer", "L3 analyzer", "Response judge", "Response model"),
                  DEFAULT_CLASSIFIER_MODEL, ("ANTHROPIC_API_KEY",), "anthropic", _probe_anthropic),
    ProviderCheck("openai", "OpenAI", ("Response model (OpenAI targets)",), "gpt-4o", ("OPENAI_API_KEY",), "openai",
                  _openai_compatible("openai")),
    ProviderCheck("gemini", "Google Gemini", ("Response model (Gemini targets)",), "gemini-3.8-flash",
                  ("GEMINI_API_KEY",), "openai", _openai_compatible("gemini")),
    ProviderCheck("xai", "xAI", ("Response model (xAI targets)",), "grok-4.7", ("XAI_API_KEY",), "openai",
                  _openai_compatible("xai")),
)
CHECKS_BY_ID = {check.id: check for check in CHECKS}


# ── running ───────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _package_available(package: str) -> bool:
    return importlib.util.find_spec(package) is not None


def run_check(check: ProviderCheck, environ: Optional[Mapping[str, str]] = None, *, live: bool = True,
              package_available: Callable[[str], bool] = _package_available) -> HealthResult:
    """Check one provider. ``live=False`` reports configuration only and sends nothing."""
    values = os.environ if environ is None else environ
    base = {"provider": check.id, "label": check.label, "components": list(check.components),
            "model": check.model, "checked_at": _now()}
    if not _first_key(values, check.credential_envs):
        return HealthResult(**base, status=NOT_TESTED, configured=False, verified=False,
                            action=f"Not configured. Set {' or '.join(check.credential_envs)} to use it.")
    if not package_available(check.package):
        return HealthResult(**base, status=MISCONFIGURED, configured=True, verified=False,
                            category="invalid_request", group=GROUPS["invalid_request"],
                            action=f"Key set but the '{check.package}' package is not installed.")
    if not live:
        return HealthResult(**base, status=NOT_TESTED, configured=True, verified=False,
                            action="Configured; live check not run.")
    started = time.perf_counter()
    try:
        detail = check.probe(values) or {}
    except Exception as exc:  # noqa: BLE001 - every failure becomes a classified result
        latency = round((time.perf_counter() - started) * 1000, 1)
        if isinstance(exc, ProbeFailure):
            info, message = exc.error, exc.message
        elif _certificate_failure(exc):
            return HealthResult(**base, status=UNAVAILABLE, configured=True, verified=True, category=CONNECTION,
                                group=CERTIFICATE_GROUP, action=CERTIFICATE_ACTION, latency_ms=latency)
        else:
            info, message = classify_provider_error(exc, check.id), sanitized_message(exc)
        return HealthResult(**base, status=_STATUS_BY_CATEGORY.get(info.category, UNAVAILABLE), configured=True,
                            verified=True, category=info.category, group=info.group, http_status=info.http_status,
                            provider_message=message, action=MESSAGES[info.category], latency_ms=latency)
    latency = round((time.perf_counter() - started) * 1000, 1)
    result = HealthResult(**base, status=HEALTHY, configured=True, verified=True, latency_ms=latency,
                          detail=_safe_detail(detail))
    remaining = detail.get("credits_remaining_usd")
    if isinstance(remaining, (int, float)) and remaining < LOW_BALANCE_USD:
        result.status, result.category, result.group = DEGRADED, BILLING, GROUPS[BILLING]
        result.action = f"Balance is ${remaining:.2f}; add credits before it runs out."
    elif detail.get("secondary_category"):
        result.status = DEGRADED
        result.action = (f"{detail['secondary_model']}: {MESSAGES[detail['secondary_category']]} "
                         "Layers 2 and 3 are unaffected.")
    elif latency > SLOW_PROBE_MS:
        result.status, result.action = DEGRADED, "Responding slowly; expect timeouts under load."
    return result


def _safe_detail(detail: Mapping[str, Any]) -> dict[str, Any]:
    """Numbers, booleans and short identifiers only."""
    return {key: value for key, value in detail.items()
            if isinstance(value, (int, float, bool)) or value is None
            or (isinstance(value, str) and len(value) <= 120)}


def run_checks(provider_ids: Optional[Sequence[str]] = None, environ: Optional[Mapping[str, str]] = None, *,
               live: bool = True) -> list[HealthResult]:
    """Check the named providers, or all of them; unknown ids raise ``KeyError``."""
    checks = CHECKS if not provider_ids else tuple(CHECKS_BY_ID[pid] for pid in provider_ids)
    return [run_check(check, environ, live=live) for check in checks]


def save_results(settings_store: Any, results: Sequence[HealthResult]) -> None:
    """Keep the latest result per provider; configuration-only results never replace a live one."""
    stored = load_results(settings_store)
    updates = {r.provider: r.to_dict() for r in results
               if r.verified or not (stored.get(r.provider) or {}).get("verified")}
    if updates:
        settings_store.set_many(HEALTH_NAMESPACE, updates)


def load_results(settings_store: Any) -> dict[str, dict[str, Any]]:
    return {key: value for key, value in settings_store.get_namespace(HEALTH_NAMESPACE).items()
            if isinstance(value, dict)}


__all__ = [
    "CHECKS", "CHECKS_BY_ID", "DEGRADED", "HEALTHY", "HEALTH_NAMESPACE", "MISCONFIGURED", "NOT_TESTED",
    "STATUS_LABELS", "UNAVAILABLE", "HealthResult", "ProbeFailure", "ProviderCheck",
    "load_results", "run_check", "run_checks", "save_results",
]
