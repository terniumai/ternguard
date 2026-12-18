"""HTTP transport for the moderation service: ``POST /v1/moderate`` and ``GET /v1/health``.

Stdlib ``http.server``, like the chat app. Auth is a bearer key; the service
itself holds no conversation state, so any request can reach any worker.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Collection, Mapping, Optional
from urllib.parse import urlparse

from ..anthropic_backend import AnthropicMessagesBackend
from ..core import serving
from ..layer1.guard import OpenRouterBackend, TogetherAIBackend
from ..paths import setup_hint
from .service import ApiError, ModerationService

logger = logging.getLogger(__name__)

MODERATE_PATH = "/v1/moderate"
HEALTH_PATH = "/v1/health"
SCOPE_PATH = "/v1/scope"
DEFAULT_MAX_BODY_BYTES = 1_048_576
DEFAULT_PORT = 8767
_RETRY_AFTER_S = 30
LOCAL_KEYS_HINT = ' "ternguard api" creates local keys in the keys file; a deployment sets them in the environment.'


class StartupError(Exception):
    """The process cannot serve safely with its current environment."""


class _BackgroundLoop:
    """One asyncio loop on a daemon thread; every request submits its coroutine here."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro: Any, *, timeout: Optional[float] = None) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


class ModerationApp:
    def __init__(
        self,
        service: ModerationService,
        *,
        api_keys: Collection[str],
        diagnostic_keys: Collection[str] = (),
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
        managed_service: Any = None,
        managed_credentials: Any = None,
    ) -> None:
        self._keys = [key.encode("utf-8") for key in api_keys if key]
        if not self._keys:
            raise ValueError("at least one API key is required")
        self._diagnostic_keys = [key.encode("utf-8") for key in diagnostic_keys if key]
        if any(key not in self._keys for key in self._diagnostic_keys):
            raise ValueError("every diagnostic key must also be an API key")
        self.service = service
        self.managed_service = managed_service
        self.managed_credentials = managed_credentials
        self.max_body_bytes = max_body_bytes
        self.loop = _BackgroundLoop()
        self._purge_stop = threading.Event()
        self._purge_thread = None
        if managed_service is not None:
            self._purge_thread = threading.Thread(target=self._purge_managed, daemon=True)
            self._purge_thread.start()

    def _purge_managed(self) -> None:
        while not self._purge_stop.wait(self.managed_service.purge_interval_s):
            try:
                self.managed_service.store.purge()
                self.managed_service._purge_error = False
            except Exception:
                # Health/readiness exposes the failure. Never log child data.
                self.managed_service._purge_error = True

    def accepts(self, supplied: bytes) -> bool:
        # Compare against every key, so timing does not reveal which one matched.
        return any([hmac.compare_digest(supplied, key) for key in self._keys])

    def diagnostics_permitted(self, supplied: bytes) -> bool:
        """True when this bearer key is on the diagnostic allow-list; empty by default."""
        return any([hmac.compare_digest(supplied, key) for key in self._diagnostic_keys])

    def stop(self) -> None:
        self._purge_stop.set()
        if self._purge_thread is not None:
            self._purge_thread.join(timeout=5)
        self.loop.stop()

    def handler_class(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class Handler(serving.RequestHandler):
            server_version = "TernGuardModeration/0.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                if self.path.startswith("/v2/"):
                    return
                sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

            def _send_json(self, status: HTTPStatus, payload: dict[str, Any], *, headers: Mapping[str, str] = {}) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if status == HTTPStatus.SERVICE_UNAVAILABLE:
                    self.send_header("Retry-After", str(_RETRY_AFTER_S))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def _send_error(self, error: ApiError, *, headers: Mapping[str, str] = {}) -> None:
                self._send_json(error.status, error.body(), headers=headers)

            def _bearer(self) -> Optional[bytes]:
                """The presented key when it is accepted, else None."""
                scheme, _, token = self.headers.get("Authorization", "").partition(" ")
                token = token.strip()
                if scheme.lower() == "bearer" and token and app.accepts(token.encode("utf-8")):
                    return token.encode("utf-8")
                return None

            def _unauthorized(self) -> None:
                error = ApiError(HTTPStatus.UNAUTHORIZED, "unauthorized", "Missing or invalid API key.")
                self._send_error(error, headers={"WWW-Authenticate": "Bearer"})

            def _read_json_body(self) -> Any:
                try:
                    length = max(0, int(self.headers.get("Content-Length", "0")))
                except ValueError:
                    length = 0
                if length > app.max_body_bytes:
                    raise ApiError(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "payload_too_large",
                        f"The request body is limited to {app.max_body_bytes} bytes.",
                    )
                raw = self.read_body(length)
                try:
                    return json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                    raise ApiError(HTTPStatus.BAD_REQUEST, "invalid_json", "The request body is not valid JSON.")

            def _wrong_method(self, allowed: str) -> None:
                error = ApiError(HTTPStatus.METHOD_NOT_ALLOWED, "method_not_allowed", f"Use {allowed} for this path.")
                self._send_error(error, headers={"Allow": allowed})

            def _not_found(self) -> None:
                self._send_error(ApiError(HTTPStatus.NOT_FOUND, "not_found", "Not found."))

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                if path.startswith("/v2/"):
                    self._managed("GET")
                elif path == HEALTH_PATH:
                    self._send_json(HTTPStatus.OK if app.service.ready else HTTPStatus.SERVICE_UNAVAILABLE, app.service.health())
                elif path == SCOPE_PATH:
                    key = self._bearer()
                    if key is None:
                        self._unauthorized()
                    else:
                        self._send_json(HTTPStatus.OK, app.service.scope(
                            diagnostics_allowed=app.diagnostics_permitted(key)))
                elif path == MODERATE_PATH:
                    self._wrong_method("POST")
                else:
                    self._not_found()

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                if path.startswith("/v2/"):
                    self._managed("POST")
                elif path in (HEALTH_PATH, SCOPE_PATH):
                    self._wrong_method("GET")
                elif path != MODERATE_PATH:
                    self._not_found()
                else:
                    key = self._bearer()
                    if key is None:
                        self._unauthorized()
                    else:
                        self._moderate(diagnostics_allowed=app.diagnostics_permitted(key))

            def do_DELETE(self) -> None:
                if urlparse(self.path).path.startswith("/v2/"):
                    self._managed("DELETE")
                else:
                    self._not_found()

            def _managed(self, method: str) -> None:
                if app.managed_service is None or app.managed_credentials is None:
                    self._not_found()
                    return
                principal = app.managed_credentials.authenticate(self.headers.get("Authorization", ""))
                if principal is None:
                    self._send_error(ApiError(401, "unauthorized", "Missing or invalid API key."),
                                     headers={"WWW-Authenticate": "Bearer"})
                    return
                try:
                    from ..managed.transport import dispatch

                    app.managed_service.admit(principal)
                    body = self._read_json_body() if method == "POST" and self.headers.get("Content-Length", "0") != "0" else None
                    key = self.headers.get("Idempotency-Key", "")
                    status, result = app.loop.run(dispatch(app.managed_service, principal, method, self.path, body, key))
                except ApiError as failure:
                    self._send_error(failure)
                except Exception:
                    # Do not log provider exceptions; their text can contain child content.
                    self._send_error(ApiError(500, "internal_error", "The request could not be processed."))
                else:
                    self._send_json(status, result)

            def _moderate(self, *, diagnostics_allowed: bool = False) -> None:
                try:
                    body = self._read_json_body()
                    response = app.loop.run(app.service.moderate(body, diagnostics_allowed=diagnostics_allowed))
                except ApiError as error:
                    self._send_error(error)
                except Exception as exc:
                    # Type only: exception text and tracebacks can carry child content.
                    logger.error("moderation request failed (%s)", type(exc).__name__)
                    self._send_error(
                        ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "The request could not be processed.")
                    )
                else:
                    self._send_json(HTTPStatus.OK, response)

        return Handler


def _split_keys(raw: str) -> list[str]:
    return [key.strip() for key in raw.split(",") if key.strip()]


def build_app(environ: Mapping[str, str]) -> ModerationApp:
    """Build the app from the environment; raise ``StartupError`` rather than serve half-configured."""
    state_key = environ.get("TERNGUARD_STATE_KEY", "")
    if not state_key:
        raise StartupError("TERNGUARD_STATE_KEY is not set; the state token cannot be signed without it."
                           + LOCAL_KEYS_HINT)
    api_keys = _split_keys(environ.get("TERNGUARD_API_KEYS", ""))
    if not api_keys:
        raise StartupError("TERNGUARD_API_KEYS is not set; it holds the comma-separated bearer keys clients use."
                           + LOCAL_KEYS_HINT)
    openrouter_key = environ.get("OPENROUTER_API_KEY", "")
    together_key = environ.get("TOGETHER_API_KEY", "")
    anthropic_key = environ.get("ANTHROPIC_API_KEY", "")
    if not openrouter_key and not together_key:
        raise StartupError("OPENROUTER_API_KEY or TOGETHER_API_KEY is not set (Layer 1)." + setup_hint())
    if not anthropic_key:
        raise StartupError("ANTHROPIC_API_KEY is not set (Layer 2)." + setup_hint())

    try:
        l1_backend = OpenRouterBackend(api_key=openrouter_key) if openrouter_key else TogetherAIBackend(api_key=together_key)
        l2_backend = AnthropicMessagesBackend(anthropic_key, cache_system_prompt=True)
    except ImportError as exc:
        raise StartupError(str(exc)) from exc

    service = ModerationService(state_key=state_key, l1_backend=l1_backend, l2_backend=l2_backend)
    if not service.ready:
        failed = ", ".join(f"{error['policy']} ({error['error']})" for error in service.health()["errors"])
        raise StartupError(f"A policy set failed to load: {failed}. The reply check is never skipped.")
    managed = credentials = None
    if environ.get("TERNGUARD_MANAGED_CONFIG"):
        from ..managed.config import load_managed_config

        try:
            managed, credentials = load_managed_config(environ["TERNGUARD_MANAGED_CONFIG"], service)
        except (ValueError, OSError, ApiError, ImportError) as exc:
            raise StartupError(f"Managed v2 cannot start: {exc}") from exc
        for legacy_key in api_keys:
            principal = credentials.authenticate("Bearer " + legacy_key)
            if principal is not None and not principal.allow_legacy_l2:
                raise StartupError("a managed credential cannot also access v1 L2")
    diagnostic_keys = _split_keys(environ.get("TERNGUARD_DIAGNOSTIC_API_KEYS", ""))
    if any(key not in api_keys for key in diagnostic_keys):
        raise StartupError("TERNGUARD_DIAGNOSTIC_API_KEYS must be a subset of TERNGUARD_API_KEYS.")
    return ModerationApp(service, api_keys=api_keys, diagnostic_keys=diagnostic_keys,
                         managed_service=managed, managed_credentials=credentials)


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = serving.REUSE_ADDRESS
    server_bind = serving.bind_without_name_lookup

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


def main(argv: Optional[list[str]] = None, *, prog: Optional[str] = None) -> None:
    import argparse
    import os

    from .. import paths
    from .._dotenv import load_dotenv

    serving.safe_console()
    load_dotenv(paths.dotenv_file())
    parser = argparse.ArgumentParser(prog=prog, description="Run the ternguard moderation API.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("TERNGUARD_API_PORT", str(DEFAULT_PORT))))
    args = parser.parse_args(argv)

    try:
        app = build_app(os.environ)
    except StartupError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    server = serving.bind(_QuietThreadingHTTPServer, args.host, args.port, app.handler_class(),
                          "ternguard moderation API")
    print(f"ternguard moderation API running at {serving.url(args.host, args.port)}", flush=True)
    serving.serve(server, "ternguard moderation API", on_stop=app.stop)


__all__ = ["HEALTH_PATH", "MODERATE_PATH", "SCOPE_PATH", "ModerationApp", "StartupError", "build_app", "main"]
