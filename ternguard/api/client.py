"""Small stdlib client for the ternguard v1 moderation API.

Every send returns an ``Outcome``; an HTTP or network problem is never raised,
so a caller can apply one retry/uncertainty policy. A validated 200 is a
result; known transient failures may be retried; a failure after dispatch
without a delivered result is *uncertain* (v1 cannot retrieve it or prove it
did not run); everything else is final or a scope problem. Only error *codes*
are kept, never provider text.
"""

from __future__ import annotations

import json
import math
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping, Optional

from ..provider_errors import MESSAGES, PER_INPUT, RETRYABLE

DEFAULT_TIMEOUT_S = 120.0
MODERATE_PATH = "/v1/moderate"
SCOPE_PATH = "/v1/scope"

OK, TRANSIENT, FINAL, UNCERTAIN = "ok", "transient", "final", "uncertain"
PARSE_FAILURE, CONTRACT, SCOPE = "parse_failure", "contract", "scope"


@dataclass(frozen=True)
class TransportResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True)
class Outcome:
    kind: str
    http_status: Optional[int] = None
    error_code: Optional[str] = None
    retry_after_s: Optional[float] = None
    body: Optional[dict[str, Any]] = None
    latency_ms: float = 0.0
    detail: Optional[str] = None  # an exception class name, never provider text
    provider: Optional[dict[str, Any]] = None  # L1 provider name, model, category and upstream status


Transport = Callable[[str, str, Mapping[str, str], Optional[bytes], float], TransportResponse]


def parse_retry_after(value: Optional[str], *, now: Optional[datetime] = None) -> Optional[float]:
    """Seconds to wait from a numeric or HTTP-date ``Retry-After``; ``None`` when absent or unusable."""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return max(0.0, (moment - (now or datetime.now(timezone.utc))).total_seconds())
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def urllib_transport(method: str, url: str, headers: Mapping[str, str], body: Optional[bytes],
                     timeout: float) -> TransportResponse:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - operator-supplied URL
            return TransportResponse(response.status, dict(response.headers.items()), response.read())
    except urllib.error.HTTPError as error:  # a response, not a transport failure
        try:
            return TransportResponse(error.code, dict(error.headers.items()), error.read())
        finally:
            error.close()


def _never_reached_server(error: BaseException) -> bool:
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return isinstance(reason, (ConnectionRefusedError, socket.gaierror))


class TernGuardClient:
    def __init__(
        self, url: str, *, api_key: Optional[str] = None, api_key_env: str = "TERNGUARD_API_KEY",
        transport: Optional[Transport] = None, timeout_s: float = DEFAULT_TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic, environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.url = url.rstrip("/")
        self._api_key = api_key
        self._api_key_env = api_key_env
        self._transport = transport or urllib_transport
        self._timeout = timeout_s
        self._clock = clock
        self._environ = os.environ if environ is None else environ

    def configuration(self) -> dict[str, str]:
        """Identity of the endpoint for run records; never the key."""
        return {"url": self.url, "transport": "http-json-v1"}

    def _key(self) -> Optional[str]:
        return self._api_key or self._environ.get(self._api_key_env) or None

    def has_credentials(self) -> bool:
        """Whether a key is available locally; says nothing about its remote validity or scope."""
        return self._key() is not None

    def scope(self) -> Outcome:
        """Free capability discovery. A 404 means the server predates the route."""
        return self._send("GET", SCOPE_PATH, None)

    def moderate(self, body: Mapping[str, Any]) -> Outcome:
        return self._send("POST", MODERATE_PATH, json.dumps(body, ensure_ascii=False).encode("utf-8"))

    def _send(self, method: str, path: str, payload: Optional[bytes]) -> Outcome:
        key = self._key()
        if key is None:
            return Outcome(SCOPE, error_code="missing_api_key")
        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        started = self._clock()
        try:
            response = self._transport(method, self.url + path, headers, payload, self._timeout)
        except Exception as exc:  # classified, not raised
            latency = (self._clock() - started) * 1000
            kind = TRANSIENT if _never_reached_server(exc) else UNCERTAIN
            return Outcome(kind, latency_ms=latency, detail=type(exc).__name__)
        return self._classify(response, (self._clock() - started) * 1000)

    @staticmethod
    def _classify(response: TransportResponse, latency_ms: float) -> Outcome:
        status = response.status
        retry_after = parse_retry_after(
            next((v for k, v in response.headers.items() if k.lower() == "retry-after"), None))
        try:
            parsed = json.loads(response.body.decode("utf-8")) if response.body else None
        except (UnicodeDecodeError, ValueError):
            parsed = None
        if status == 200:
            if isinstance(parsed, dict):
                return Outcome(OK, status, body=parsed, latency_ms=latency_ms)
            return Outcome(CONTRACT, status, latency_ms=latency_ms, detail="not_a_json_object")
        error = parsed.get("error") if isinstance(parsed, dict) else None
        code = error.get("code") if isinstance(error, dict) and isinstance(error.get("code"), str) else None
        common = {"http_status": status, "error_code": code, "retry_after_s": retry_after, "latency_ms": latency_ms}
        if status in (429, 503):
            return Outcome(TRANSIENT, **common)
        if status == 502:
            if code == "l1_parse_failure":
                return Outcome(PARSE_FAILURE, **common)
            if code == "l1_provider_error":
                return _provider_failure(error, common)
            return Outcome(UNCERTAIN, **common)
        if status >= 500:
            return Outcome(UNCERTAIN, **common)
        if status in (401, 403, 404):
            return Outcome(SCOPE, **common)
        return Outcome(FINAL, **common)


def _provider_failure(error: Mapping[str, Any], common: dict[str, Any]) -> Outcome:
    """Retry only what waiting can fix; a billing or credential failure stops the instance at once."""
    raw = error.get("provider")
    category = raw.get("category") if isinstance(raw, dict) else None
    if category not in MESSAGES:  # an older server: keep the old transient reading
        return Outcome(TRANSIENT, **common)
    provider = {key: raw.get(key) for key in ("name", "model", "category", "http_status")
                if isinstance(raw.get(key), (str, int))}
    common = {**common, "error_code": f"l1_provider_{category}", "provider": provider}
    if category in RETRYABLE:
        return Outcome(TRANSIENT, **common)
    return Outcome(FINAL if category in PER_INPUT else SCOPE, **common)


__all__ = [
    "CONTRACT",
    "FINAL",
    "OK",
    "PARSE_FAILURE",
    "SCOPE",
    "TRANSIENT",
    "UNCERTAIN",
    "Outcome",
    "TernGuardClient",
    "TransportResponse",
    "parse_retry_after",
    "urllib_transport",
]
