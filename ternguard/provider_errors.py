"""Reduce a failed provider call to a category, an HTTP status and a fixed message.

The provider's own error body refines the HTTP status: an OpenRouter 402, an Anthropic 400 about the credit
balance and an OpenAI 429 ``insufficient_quota`` all mean money, not load. Status semantics differ per provider,
so the few provider-specific readings sit in ``_PROVIDER_RULES``. Moderation errors carry only the category, the
status and our fixed wording; ``sanitized_message`` is for health checks, whose probe text is fixed and benign.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

AUTH = "auth"
MISSING_CREDENTIALS = "missing_credentials"
BILLING = "billing"
QUOTA = "quota"
RATE_LIMIT = "rate_limit"
INVALID_REQUEST = "invalid_request"
MODEL_UNAVAILABLE = "model_unavailable"
UPSTREAM = "upstream"
TIMEOUT = "timeout"
CONNECTION = "connection"
UNKNOWN = "unknown"

MESSAGES = {
    AUTH: "Invalid or expired API key. Check provider credentials.",
    MISSING_CREDENTIALS: "API key not configured. Set the provider's key in .env or the environment.",
    BILLING: "Insufficient credits or billing issue. Add credits or check billing.",
    QUOTA: "Quota exceeded. Check provider limits.",
    RATE_LIMIT: "Rate limit exceeded. Retry later or lower concurrency.",
    INVALID_REQUEST: "Invalid request rejected by the provider.",
    MODEL_UNAVAILABLE: "Model unavailable or not accessible with this account.",
    UPSTREAM: "Provider temporarily unavailable or upstream error.",
    TIMEOUT: "Provider request timed out.",
    CONNECTION: "Unable to connect to the provider.",
    UNKNOWN: "Provider call failed for an unrecognised reason.",
}

# The operator-facing grouping; the finer categories stay in error kinds and the API.
GROUPS = {
    AUTH: "Authentication", MISSING_CREDENTIALS: "Authentication", BILLING: "Billing", QUOTA: "Quota",
    RATE_LIMIT: "Rate limit", INVALID_REQUEST: "Configuration", MODEL_UNAVAILABLE: "Configuration",
    UPSTREAM: "Provider unavailable", TIMEOUT: "Timeout", CONNECTION: "Network", UNKNOWN: "Unknown",
}

# Waiting fixes these; the rest fail the same way on every later call or input.
RETRYABLE = frozenset({RATE_LIMIT, UPSTREAM, TIMEOUT, CONNECTION, UNKNOWN})
# A per-input rejection, not an account or configuration problem.
PER_INPUT = frozenset({INVALID_REQUEST})

_BILLING_MARKERS = ("insufficient credits", "insufficient_credits", "credit balance", "billing", "payment required",
                    "add more credits", "openrouter_credits")
_QUOTA_MARKERS = ("quota", "usage limit", "spend limit", "spend_limit", "key limit")
_MODEL_MARKERS = ("no endpoints found", "model not found", "not a valid model", "model_not_found",
                  "is not available", "does not exist", "no allowed providers")
# SDKs without a status on the exception (Together) still name the cause in the class.
_CLASS_NAMES = (
    ("missingcredential", MISSING_CREDENTIALS),
    ("authentication", AUTH), ("permissiondenied", AUTH), ("ratelimit", RATE_LIMIT),
    ("notfound", MODEL_UNAVAILABLE), ("invalidrequest", INVALID_REQUEST), ("badrequest", INVALID_REQUEST),
    ("timeout", TIMEOUT), ("connection", CONNECTION),
    ("serviceunavailable", UPSTREAM), ("internalserver", UPSTREAM), ("overloaded", UPSTREAM),
)


@dataclass(frozen=True)
class ProviderError:
    category: str
    http_status: Optional[int] = None

    @property
    def retryable(self) -> bool:
        return self.category in RETRYABLE

    @property
    def message(self) -> str:
        return MESSAGES[self.category]

    @property
    def group(self) -> str:
        return GROUPS[self.category]

    def as_dict(self) -> dict[str, Any]:
        return {"category": self.category, "http_status": self.http_status, "retryable": self.retryable}


@dataclass(frozen=True)
class _Shape:
    status: Optional[int]
    text: str  # lower-cased error body and codes; read for markers only, never returned


def _chain(error: Optional[BaseException]) -> list[BaseException]:
    seen: list[BaseException] = []
    while error is not None and all(error is not e for e in seen):
        seen.append(error)
        error = error.__cause__ or error.__context__
    return seen


def _dump(value: Any) -> str:
    if value is None:
        return ""
    try:
        return (value if isinstance(value, str) else json.dumps(value, default=str)).lower()
    except (TypeError, ValueError):
        return ""


def _shape(error: BaseException) -> Optional[_Shape]:
    """Status and body of one exception: an OpenAI/Anthropic SDK error or a urllib error."""
    response = getattr(error, "response", None)
    for source in (error, response):
        status = getattr(source, "status_code", None)
        if isinstance(status, int):
            return _Shape(status, _dump(getattr(error, "body", None)))
    status = getattr(error, "code", None)  # urllib.error.HTTPError
    if isinstance(status, int) and hasattr(error, "headers"):
        codes = " ".join(str(getattr(error, attr, "") or "") for attr in ("error_code", "error_type"))
        return _Shape(status, codes.lower())
    return None


def _has(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def _by_status(shape: _Shape) -> str:
    status, text = shape.status, shape.text
    if status == 429:
        if _has(text, _QUOTA_MARKERS):
            return QUOTA
        return BILLING if _has(text, _BILLING_MARKERS) else RATE_LIMIT
    if status == 402 or _has(text, _BILLING_MARKERS):
        return BILLING
    if status == 403 and _has(text, _QUOTA_MARKERS):
        return QUOTA
    if status in (401, 403):
        return AUTH
    if status == 404 or (status in (400, 422) and _has(text, _MODEL_MARKERS)):
        return MODEL_UNAVAILABLE
    if status in (400, 413, 422):
        return INVALID_REQUEST
    if status == 408:
        return TIMEOUT
    if status is not None and status >= 500:
        return UPSTREAM
    return UNKNOWN


def _openrouter(shape: _Shape) -> Optional[str]:
    # OpenRouter answers 403 when its own moderation flags the input: a per-input rejection, not the key.
    if shape.status == 403 and _has(shape.text, ("flagged", "moderation")):
        return INVALID_REQUEST
    return None


_PROVIDER_RULES: dict[str, Callable[[_Shape], Optional[str]]] = {"openrouter": _openrouter}


def classify_provider_error(error: BaseException, provider: Optional[str] = None) -> ProviderError:
    """Category and HTTP status of a provider exception, read through its ``__cause__`` chain."""
    chain = _chain(error)
    rule = _PROVIDER_RULES.get(provider or "")
    for item in chain:
        shape = _shape(item)
        if shape is None:
            continue
        return ProviderError((rule and rule(shape)) or _by_status(shape), shape.status)
    if any(isinstance(item, TimeoutError) for item in chain):
        return ProviderError(TIMEOUT)
    for item in chain:
        name = type(item).__name__.lower()
        for marker, category in _CLASS_NAMES:
            if marker in name:
                return ProviderError(category)
    if any(isinstance(item, (ConnectionError, OSError)) for item in chain):
        return ProviderError(CONNECTION)
    return ProviderError(UNKNOWN)


_SECRET_PATTERNS = (
    re.compile(r"\b(sk|rk|pk)-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"(?i)(api[_-]?key|token|secret|authorization)([\"':= ]+)\S+"),
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
)


def _redact(text: str) -> str:
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]" if pattern.groups == 2 else "[redacted]",
                           text)
    return text


def sanitized_message(error: BaseException, limit: int = 240) -> Optional[str]:
    """The provider's own error message with keys, tokens and addresses removed; for health checks only."""
    for item in _chain(error):
        found = _message(item)
        if found:
            text = _redact(" ".join(found.split()))
            return text if len(text) <= limit else text[:limit - 1] + "…"
    return None


def _message(error: BaseException) -> Optional[str]:
    body = getattr(error, "body", None)
    if isinstance(body, Mapping):
        nested = body.get("error")
        if isinstance(nested, Mapping) and isinstance(nested.get("message"), str):
            return nested["message"]
        if isinstance(body.get("message"), str):
            return body["message"]
    if isinstance(body, str) and body.strip():
        return body
    return None


def provider_name(backend: Any) -> str:
    """Short provider id for a backend, used in diagnostics and error bodies."""
    name = type(backend).__name__
    return {"OpenRouterBackend": "openrouter", "TogetherAIBackend": "together",
            "AnthropicMessagesBackend": "anthropic"}.get(name, name.lower())


def label(category: str) -> str:
    """Operator-facing wording for an ``l1_provider_<category>`` error kind."""
    return f"L1 provider: {MESSAGES.get(category, MESSAGES[UNKNOWN])}"
