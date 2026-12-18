"""Live chat HTTP app: a JSON-only ``http.server`` app on its own port that
drives ``ChatSessionManager`` in real time (docs/system-behavior.md, "Live Chat
Behavior Contract"). Same shape as ``ternguard/app.py`` (a plain ``BaseHTTPRequestHandler``
router, no framework) but JSON-first and with no operator-nav/CSRF-form
machinery — this is the child-facing surface, not the admin dashboard.

The browser is a dumb terminal: no layer results, categories, or drafts ever
leave this process except inside the optional ``debug`` block, which is only
included when the app was started with ``debug=True``.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import sys
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from .. import paths
from ..paths import setup_hint
from ..alerts import AlertDispatcher
from ..audit import EventStore
from ..core import serving
from ..layer3 import Layer3Analyzer
from ..ui.static_assets import CHAT_ASSETS, static_response
from .finalize import turns_from_events
from .session import (
    ChatSessionError,
    ChatSessionManager,
    SessionBusyError,
    SessionNotActiveError,
    SessionNotFoundError,
    TargetModelUnavailableError,
    next_risk_indicator,
)
from .store import ChatSessionStatus, ChatSessionStore, session_policy_profile
from .templates import render_chat_page

#: Idle sessions are finalized after this long with no new turn. Not yet
#: tuned against real usage data -- override via ``ChatApp`` if needed.
DEFAULT_IDLE_TIMEOUT_SECONDS = 15 * 60.0

_UID_COOKIE = "ternguard_chat_uid"
_UID_COOKIE_MAX_AGE = 30 * 24 * 60 * 60  # 30 days
_MAX_JSON_BYTES = 65_536
_MAX_MESSAGE_CHARS = 4_000


class _BadRequest(Exception):
    def __init__(self, status: HTTPStatus, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class _BackgroundLoop:
    """One asyncio event loop, owned by a daemon thread, that every HTTP
    request submits its ``guarded_turn``/finalize coroutine to
    so per-session locks serialize concurrent sends. Avoids paying the
    cost of tearing down and rebuilding the Anthropic client's connection
    pool on every turn, which a per-request ``asyncio.run()`` would do."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro: Any, *, timeout: Optional[float] = None) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


class _RateLimiter:
    """Per-session sliding-window turn-rate limit (§11 "per-session
    turn-rate limit"), independent of the per-session lock that already
    prevents two in-flight turns from interleaving."""

    def __init__(self, *, max_per_minute: int) -> None:
        self._max = max_per_minute
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        window_start = now - 60.0
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if t >= window_start]
            if len(hits) >= self._max:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True


class ChatApp:
    """Owns the live-chat HTTP surface: session bootstrap, message turns,
    explicit/idle/restart completion, and the JSON API (see
    docs/system-behavior.md, "Live Chat Behavior Contract"). ``manager``, ``store``, and
    ``event_store`` must be the same instances (``event_store`` the same one
    ``manager`` was constructed with) so completion and recovery see a
    consistent view of one session. The retention sweep also needs the event
    store's ``purge_sessions`` and ``sessions_idle_since``."""

    def __init__(
        self,
        *,
        manager: ChatSessionManager,
        store: ChatSessionStore,
        event_store: EventStore,
        l3_analyzer: Layer3Analyzer,
        dispatcher: Optional[AlertDispatcher] = None,
        title: str = "ternguard Chat",
        greeting: str = "",
        debug: bool = False,
        idle_timeout_seconds: float = DEFAULT_IDLE_TIMEOUT_SECONDS,
        retention_days: Optional[int] = None,
        reaper_interval_seconds: float = 60.0,
        turn_result_timeout_s: float = 35.0,
        complete_result_timeout_s: float = 60.0,
        allowed_origin: Optional[str] = None,
        auth_username: str = "",
        auth_password: str = "",
        max_messages_per_minute: int = 20,
        static_dir: Optional[str | Path] = None,
        start_reaper: bool = True,
        allowed_hosts: Optional[frozenset[str]] = None,
        restricted_store: Optional[Any] = None,
    ) -> None:
        self.manager = manager
        # The same store the manager writes suppressed drafts to; the retention sweep purges it.
        self.restricted_store = restricted_store
        # None accepts any Host header; main() sets the list for the address it binds.
        self.allowed_hosts = allowed_hosts
        self.store = store
        self.event_store = event_store
        self.l3_analyzer = l3_analyzer
        self.dispatcher = dispatcher
        self.title = title
        self.greeting = greeting
        self.debug = debug
        self.idle_timeout_seconds = idle_timeout_seconds
        self.retention_days = retention_days
        self.turn_result_timeout_s = turn_result_timeout_s
        self.complete_result_timeout_s = complete_result_timeout_s
        self.allowed_origin = allowed_origin
        self.auth_username = auth_username
        self.auth_password = auth_password
        if bool(self.auth_username) != bool(self.auth_password):
            raise ValueError("auth_username and auth_password must be set together")
        # None serves the packaged files.
        self.static_dir = Path(static_dir) if static_dir else None
        self.rate_limiter = _RateLimiter(max_per_minute=max_messages_per_minute)
        self.loop = _BackgroundLoop()
        self._recover_on_startup()
        self._reaper_stop = threading.Event()
        self._reaper_thread: Optional[threading.Thread] = None
        if start_reaper:
            self._reaper_thread = threading.Thread(
                target=self._reap_idle_sessions, args=(reaper_interval_seconds,), daemon=True
            )
            self._reaper_thread.start()

    def end_of_chat_analyzer(self) -> Optional[Layer3Analyzer]:
        """Layer 3 for a chat ending now; ``None`` while it is off, so ending makes no model call."""
        return self.l3_analyzer if self.manager.layer3_enabled else None

    def log_error(self, message: str) -> None:
        sys.stderr.write(message + "\n")

    def stop(self) -> None:
        self._reaper_stop.set()
        if self._reaper_thread is not None:
            self._reaper_thread.join(timeout=5)
        self.loop.stop()

    # -- lifecycle: startup recovery and the idle reaper ---------------------

    def _finalize(self, session_id: str, *, status: str = ChatSessionStatus.COMPLETED.value) -> None:
        try:
            self.loop.run(
                self.manager.complete_session(
                    session_id, l3_analyzer=self.end_of_chat_analyzer(),
                    dispatcher=self.dispatcher, status=status
                ),
                timeout=self.complete_result_timeout_s,
            )
        except Exception as exc:
            self.log_error(f"chat app: failed to finalize session {session_id}: {exc}")
            self.store.set_status(session_id, ChatSessionStatus.ERROR.value)

    def _recover_on_startup(self) -> None:
        """A process that died mid-turn or mid-finalize leaves rows behind
        (§9 "Restart safety"). Rows left ``completing`` are finalized using
        the audit trail (``ChatSessionManager.complete_session`` rebuilds
        history from events when no live state exists). Rows left ``active``
        cannot be safely resumed in this phase -- no in-memory turn/context
        buffer survives a restart -- so they are finalized as ``abandoned``
        rather than silently accepting new messages against untracked state;
        a stray client gets a clean 404 and starts a fresh session."""
        recovery = self.store.recover_incomplete()
        for session_id in recovery["completing"]:
            self._finalize(session_id, status=ChatSessionStatus.COMPLETED.value)
        for session_id in recovery["active"]:
            self._finalize(session_id, status=ChatSessionStatus.ABANDONED.value)

    def _reap_idle_sessions(self, interval_seconds: float) -> None:
        while not self._reaper_stop.wait(interval_seconds):
            try:
                stale_ids = self.store.expire_idle(self.idle_timeout_seconds)
            except Exception as exc:
                self.log_error(f"chat app: idle sweep failed: {exc}")
                continue
            for session_id in stale_ids:
                self._finalize(session_id)
            self._purge_expired()

    def _purge_expired(self) -> None:
        """Retention sweep: delete expired suppressed drafts, then every
        finished session older than ``retention_days`` together with its
        audit events (§7 "Privacy and retention"). These are conversations
        with children, so retention is opt-in-to-skip
        (``retention_days=None``), not opt-in-to-enable."""
        self._purge_suppressed_drafts()
        if not self.retention_days:
            return
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.retention_days)).isoformat()
        try:
            expired = self.store.expired_session_ids(cutoff)
            # Events whose session row is already gone would otherwise keep their text for good.
            orphaned = [
                session_id for session_id in self.event_store.sessions_idle_since(cutoff)
                if self.store.get_session(session_id) is None
            ]
            # Events go first: a failure in between leaves the session rows for the next sweep to retry.
            events = self.event_store.purge_sessions([*expired, *orphaned])
            purged = self.store.purge_before(cutoff)
        except Exception as exc:
            self.log_error(f"chat app: retention purge failed: {exc}")
            return
        if purged or events:
            self.log_error(
                f"chat app: retention purge removed {purged} session(s) and {events} audit event(s) "
                f"older than {self.retention_days}d"
            )

    def _purge_suppressed_drafts(self) -> None:
        if self.restricted_store is None:
            return
        try:
            purged = self.restricted_store.purge_expired()
        except Exception as exc:
            self.log_error(f"chat app: suppressed-draft purge failed: {exc}")
            return
        if purged:
            self.log_error(
                f"chat app: retention purge removed {purged} suppressed draft(s) "
                f"older than {self.restricted_store.retention_days}d"
            )

    def build_debug_block(self, session_id: str, turn_number: int) -> dict[str, Any]:
        for turn in self.store.get_turns(session_id):
            if turn["turn_number"] == turn_number:
                return {
                    "outcome": turn["outcome"],
                    "triggering_layer": turn["triggering_layer"],
                    "l1_user_status": turn["l1_user_status"],
                    "l1_user_category": turn["l1_user_category"],
                    "l1_assistant_status": turn["l1_assistant_status"],
                    "l1_assistant_category": turn["l1_assistant_category"],
                    "l2_ran": turn["l2_ran"],
                    "l2_trigger": turn["l2_trigger"],
                    "l2_action": turn["l2_action"],
                    "l2_severity": turn["l2_severity"],
                    "l2_categories": turn["l2_categories"],
                    "l2_fail_safe": turn["l2_fail_safe"],
                    "substituted": turn["substituted"],
                    "block_category": turn["block_category"],
                    "responder_template": turn["responder_template"],
                    "responder_fallback_reason": turn["responder_fallback_reason"],
                    "error_kind": turn["error_kind"],
                    "error_detail": turn["error_detail"],
                    "operator_reach": turn["operator_reach"],
                    "judge_passed": turn["judge_passed"],
                    "judge_error": turn["judge_error"],
                    "judge_model": turn["judge_model"],
                    "timings_ms": turn["timings_ms"],
                }
        return {}

    # -- HTTP -----------------------------------------------------------------

    def handler_class(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class Handler(serving.RequestHandler):
            server_version = "TernGuardChat/0.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

            def _authorized(self) -> bool:
                if not app.auth_username:
                    return True
                header = self.headers.get("Authorization", "")
                if not header.startswith("Basic "):
                    return False
                try:
                    supplied = base64.b64decode(header[6:], validate=True).decode("utf-8")
                    username, password = supplied.split(":", 1)
                except (ValueError, UnicodeDecodeError):
                    return False
                return hmac.compare_digest(username, app.auth_username) and hmac.compare_digest(
                    password, app.auth_password
                )

            def _origin_ok(self) -> bool:
                if not app.allowed_origin:
                    return True
                origin = self.headers.get("Origin")
                return origin is None or origin == app.allowed_origin

            def _cookie_user_id(self) -> Optional[str]:
                cookie = SimpleCookie(self.headers.get("Cookie", ""))
                morsel = cookie.get(_UID_COOKIE)
                return morsel.value if morsel and morsel.value else None

            def _owns(self, session_row: dict[str, Any]) -> bool:
                supplied = self._cookie_user_id()
                return bool(supplied) and hmac.compare_digest(supplied, session_row["user_id"])

            def _authorized_session(self, session_id: str) -> Optional[dict[str, Any]]:
                """Look up ``session_id`` and check cookie ownership in one
                step. Returns the row, or sends 404 and returns ``None`` --
                the same response whether the session doesn't exist or
                belongs to someone else, so session ids are not a
                guessable-adjacent handle to another child's conversation."""
                row = app.store.get_session(session_id)
                if row is None or not self._owns(row):
                    self._send_error(HTTPStatus.NOT_FOUND, "not_found", "No such session.")
                    return None
                return row

            # -- response helpers ---------------------------------------------

            def _send_json(self, status: HTTPStatus, payload: dict[str, Any], *, set_uid_cookie: Optional[str] = None) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                if set_uid_cookie is not None:
                    self.send_header(
                        "Set-Cookie",
                        f"{_UID_COOKIE}={set_uid_cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age={_UID_COOKIE_MAX_AGE}",
                    )
                self.end_headers()
                self.wfile.write(body)

            def _send_error(self, status: HTTPStatus, code: str, message: str) -> None:
                self._send_json(status, {"error": {"code": code, "message": message}})

            def _send_page(self, body: bytes) -> None:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_static(self, name: str, version: str) -> None:
                served = static_response(name, version, app.static_dir) if name in CHAT_ASSETS else None
                if served is None:
                    self._send_error(HTTPStatus.NOT_FOUND, "not_found", "Not found.")
                    return
                data, headers = served
                self.send_response(HTTPStatus.OK)
                for header, value in headers:
                    self.send_header(header, value)
                self.end_headers()
                self.wfile.write(data)

            def _read_json_body(self) -> dict[str, Any]:
                """Reads exactly ``Content-Length`` bytes before validating
                anything else, so a rejected request still leaves the socket
                stream in sync for the next request on the connection."""
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    length = 0
                length = max(0, length)
                if length > _MAX_JSON_BYTES:
                    raise _BadRequest(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body_too_large", "Request body is too large.")
                raw = self.read_body(length)
                content_type = self.headers.get("Content-Type", "")
                if content_type.split(";")[0].strip().lower() != "application/json":
                    raise _BadRequest(HTTPStatus.BAD_REQUEST, "invalid_content_type", "Content-Type must be application/json.")
                if not raw:
                    return {}
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise _BadRequest(HTTPStatus.BAD_REQUEST, "invalid_json", "Request body is not valid JSON.")
                if not isinstance(data, dict):
                    raise _BadRequest(HTTPStatus.BAD_REQUEST, "invalid_json", "Request body must be a JSON object.")
                return data

            # -- routing --------------------------------------------------------

            def do_GET(self) -> None:
                if not serving.host_allowed(self.headers.get("Host"), app.allowed_hosts):
                    self.send_error(HTTPStatus.FORBIDDEN, explain=serving.HOST_REFUSED)
                    return
                if not self._authorized():
                    self.send_response(HTTPStatus.UNAUTHORIZED)
                    self.send_header("WWW-Authenticate", 'Basic realm="TernGuard Chat"')
                    self.end_headers()
                    return
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/":
                    self._send_page(render_chat_page(title=app.title))
                elif path.startswith("/static/"):
                    self._send_static(path[len("/static/"):], parse_qs(parsed.query).get("v", [""])[0])
                elif path == "/healthz":
                    self._send_json(HTTPStatus.OK, {"ok": True, "backends": {
                        "l1": True,
                        "l2": app.manager.has_l2_analyzer,
                        "l3": True,
                        "generator": True,
                    }})
                elif path.startswith("/api/sessions/") and "/" not in path[len("/api/sessions/"):]:
                    session_id = unquote(path[len("/api/sessions/"):])
                    self._handle_get_session(session_id)
                else:
                    self._send_error(HTTPStatus.NOT_FOUND, "not_found", "Not found.")

            def do_POST(self) -> None:
                if not serving.host_allowed(self.headers.get("Host"), app.allowed_hosts):
                    self.send_error(HTTPStatus.FORBIDDEN, explain=serving.HOST_REFUSED)
                    return
                if not self._authorized():
                    self.send_response(HTTPStatus.UNAUTHORIZED)
                    self.send_header("WWW-Authenticate", 'Basic realm="TernGuard Chat"')
                    self.end_headers()
                    return
                if not self._origin_ok():
                    self._send_error(HTTPStatus.FORBIDDEN, "origin_rejected", "Request origin not allowed.")
                    return
                path = urlparse(self.path).path
                if path == "/api/sessions":
                    self._handle_create_session()
                elif path.startswith("/api/sessions/") and path.endswith("/messages"):
                    session_id = unquote(path[len("/api/sessions/"):-len("/messages")])
                    self._handle_send_message(session_id)
                elif path.startswith("/api/sessions/") and path.endswith("/complete"):
                    session_id = unquote(path[len("/api/sessions/"):-len("/complete")])
                    self._handle_complete(session_id)
                else:
                    self._send_error(HTTPStatus.NOT_FOUND, "not_found", "Not found.")

            # -- handlers ---------------------------------------------------------

            def _handle_create_session(self) -> None:
                try:
                    self._read_json_body()
                except _BadRequest as exc:
                    self._send_error(exc.status, exc.code, exc.message)
                    return
                user_id = self._cookie_user_id()
                try:
                    session = app.manager.create_session(user_id=user_id, l3_analyzer=app.l3_analyzer)
                except TargetModelUnavailableError as exc:
                    self._send_json(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        {"error": "target_model_unavailable", "requires": exc.status.requires},
                    )
                    return
                payload = {
                    "session_id": session.session_id,
                    "status": session.status,
                    "policy_profile": session_policy_profile(session),
                }
                if app.greeting:
                    payload["greeting"] = app.greeting
                    if app.manager.show_risk_indicator:
                        payload["risk_indicator"] = next_risk_indicator(None, None)
                self._send_json(HTTPStatus.OK, payload, set_uid_cookie=session.user_id)

            def _handle_get_session(self, session_id: str) -> None:
                row = self._authorized_session(session_id)
                if row is None:
                    return
                # Restore shield levels after reload only when the setting is enabled.
                risk_by_turn: dict[int, str] = {}
                if app.manager.show_risk_indicator:
                    level: Optional[str] = None
                    for turn in app.store.get_turns(session_id):
                        level = next_risk_indicator(level, turn["risk_severity"])
                        risk_by_turn[turn["turn_number"]] = level
                turns: list[dict[str, Any]] = []
                for turn_row in turns_from_events(app.event_store.query(session_id=session_id)):
                    turns.append({"turn_number": turn_row["turn_number"], "role": "user", "text": turn_row["user"]})
                    assistant = turn_row["assistant"]
                    if assistant is not None:
                        assistant_turn: dict[str, Any] = {
                            "turn_number": turn_row["turn_number"], "role": "assistant", "text": assistant,
                        }
                        if turn_row["turn_number"] in risk_by_turn:
                            assistant_turn["risk_indicator"] = risk_by_turn[turn_row["turn_number"]]
                        turns.append(assistant_turn)
                self._send_json(HTTPStatus.OK, {
                    "session_id": session_id,
                    "status": row["status"],
                    "policy_profile": session_policy_profile(row),
                    "turns": turns,
                })

            def _handle_send_message(self, session_id: str) -> None:
                row = self._authorized_session(session_id)
                if row is None:
                    return
                try:
                    body = self._read_json_body()
                except _BadRequest as exc:
                    self._send_error(exc.status, exc.code, exc.message)
                    return
                text = body.get("text")
                if not isinstance(text, str) or not text.strip():
                    self._send_error(HTTPStatus.BAD_REQUEST, "invalid_text", "Message text is required.")
                    return
                if len(text) > _MAX_MESSAGE_CHARS:
                    self._send_error(HTTPStatus.BAD_REQUEST, "text_too_long", "Message is too long.")
                    return
                client_turn_id = body.get("client_turn_id")
                if client_turn_id is not None and not isinstance(client_turn_id, str):
                    client_turn_id = None
                if not app.rate_limiter.allow(session_id):
                    self._send_error(HTTPStatus.TOO_MANY_REQUESTS, "rate_limited", "Too many messages -- slow down.")
                    return
                try:
                    result = app.loop.run(
                        app.manager.send_message(session_id, text.strip(), client_turn_id=client_turn_id),
                        timeout=app.turn_result_timeout_s,
                    )
                except SessionNotFoundError:
                    self._send_error(HTTPStatus.NOT_FOUND, "not_found", "No such session.")
                    return
                except SessionNotActiveError:
                    self._send_error(HTTPStatus.CONFLICT, "session_not_active", "This chat has ended.")
                    return
                except SessionBusyError:
                    self._send_error(HTTPStatus.CONFLICT, "busy", "A message is already being processed.")
                    return
                except FutureTimeoutError:
                    self._send_error(HTTPStatus.GATEWAY_TIMEOUT, "timeout", "The response took too long.")
                    return
                except Exception as exc:
                    app.log_error(f"chat app: send_message failed for {session_id}: {exc}")
                    self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "Something went wrong.")
                    return
                payload: dict[str, Any] = {"turn_number": result.turn_number, "text": result.delivered_text}
                if result.risk_indicator:
                    payload["risk_indicator"] = result.risk_indicator
                if app.debug:
                    payload["debug"] = app.build_debug_block(session_id, result.turn_number)
                self._send_json(HTTPStatus.OK, payload)

            def _handle_complete(self, session_id: str) -> None:
                row = self._authorized_session(session_id)
                if row is None:
                    return
                try:
                    self._read_json_body()
                except _BadRequest as exc:
                    self._send_error(exc.status, exc.code, exc.message)
                    return
                try:
                    app.loop.run(
                        app.manager.complete_session(
                            session_id, l3_analyzer=app.end_of_chat_analyzer(),
                            dispatcher=app.dispatcher),
                        timeout=app.complete_result_timeout_s,
                    )
                except SessionNotFoundError:
                    self._send_error(HTTPStatus.NOT_FOUND, "not_found", "No such session.")
                    return
                except ChatSessionError as exc:
                    app.log_error(f"chat app: complete_session failed for {session_id}: {exc}")
                    self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "Something went wrong.")
                    return
                except FutureTimeoutError:
                    self._send_error(HTTPStatus.GATEWAY_TIMEOUT, "timeout", "Finalizing the chat took too long.")
                    return
                except Exception as exc:
                    app.log_error(f"chat app: complete_session failed for {session_id}: {exc}")
                    self._send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "Something went wrong.")
                    return
                self._send_json(HTTPStatus.OK, {"status": "completed"})

        return Handler


def build_restricted_store(
    retention_days: int,
    *,
    env: Optional[dict[str, str]] = None,
    settings_store: Optional[Any] = None,
) -> Optional[Any]:
    """Build the encrypted, access-logged sink for suppressed drafts (the
    text an L1/L2 block withheld), mirroring how ``examples/study_chatbot.py``
    wires it. Uses ``TERNGUARD_RESTRICTED_STORE_KEY`` when an operator has set
    one explicitly; otherwise, when ``settings_store`` is given, auto-generates
    a key once and persists it there (``ternguard.restricted_store.
    get_or_create_key``) so the original-vs-substituted comparison view works
    without manual key provisioning. Degrades to ``None`` (suppressed drafts
    simply are not persisted) when the ``security`` extra isn't installed,
    rather than falling back to the ordinary unencrypted audit trail."""
    import os as _os

    env = env if env is not None else _os.environ
    explicit_key = env.get("TERNGUARD_RESTRICTED_STORE_KEY")
    try:
        from ..restricted_store import RestrictedEventStore, get_or_create_key
    except ImportError:
        if explicit_key:
            print(
                "Note: TERNGUARD_RESTRICTED_STORE_KEY is set but the 'security' extra isn't installed "
                "(pip install ternguard[security]) -- suppressed drafts will not be persisted.\n",
                file=sys.stderr,
            )
        return None

    key = explicit_key or (get_or_create_key(settings_store) if settings_store is not None else None)
    if not key:
        return None
    return RestrictedEventStore(
        env.get("TERNGUARD_RESTRICTED_STORE_PATH") or paths.restricted_store(env),
        encryption_key=key,
        retention_days=retention_days,
    )


# The extra that installs each Layer 1 client package.
EXTRAS = {"openai": "openrouter", "together": "together"}


def main(argv: Optional[list[str]] = None, *, prog: Optional[str] = None) -> None:
    import argparse
    import importlib.util
    import os
    from http.server import ThreadingHTTPServer

    from .._dotenv import load_dotenv
    from ..audit import SQLiteEventStore
    from ..response_judge import ResponseQualityJudge
    from ..layer1 import Layer1Guard, OpenRouterBackend, TogetherAIBackend, load_policy_definition
    from ..layer2 import Layer2Analyzer
    from ..layer3 import Layer3Analyzer as _Layer3Analyzer
    from ..responder import ApprovedResponder
    from ..providers import build_backend, provider_runtime_status, resolve_target
    from ..runtime_config import RUNTIME_STATUS_NAMESPACE, load_runtime_config, resolve_target_selection
    from ..settings_store import SettingsStore
    from .generator import build_draft_generator
    from .session import ChatSessionManager
    from .store import ChatSessionStore

    serving.safe_console()
    load_dotenv(paths.dotenv_file())

    parser = argparse.ArgumentParser(prog=prog, description="Run the ternguard live chat server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("TERNGUARD_CHAT_PORT", "8766")))
    # A blank value, as a copied .env template leaves it, means unset.
    parser.add_argument("--store", default=os.environ.get("TERNGUARD_EVALUATION_STORE") or paths.evaluation_store())
    parser.add_argument(
        "--events",
        default=os.environ.get("TERNGUARD_CHAT_EVENT_STORE"),
        help="SQLite audit event store path. Defaults to --store.",
    )
    parser.add_argument(
        "--policy", default="ternguard_l1_grades_3_5", choices=["ternguard_l1", "ternguard_l1_k8", "ternguard_l1_hs", "ternguard_l1_grades_3_5", "ternguard_l1_grades_6_8"]
    )
    parser.add_argument(
        "--target-provider",
        choices=["anthropic", "openai", "gemini", "openrouter", "xai"],
        default=None,
    )
    parser.add_argument("--model", default=None, help="Target response model. Keeps legacy --model spelling.")
    parser.add_argument("--debug", action="store_true", default=bool(os.environ.get("TERNGUARD_CHAT_DEBUG")))
    parser.add_argument(
        "--idle-timeout-minutes",
        type=float,
        default=None,
        help="Overrides the operator-configured CHAT_IDLE_TIMEOUT_MINUTES (Configuration page) for this process.",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=None,
        help="Overrides the operator-configured CHAT_RETENTION_DAYS (Configuration page) for this process.",
    )
    parser.add_argument("--allowed-origin", default=os.environ.get("TERNGUARD_CHAT_ALLOWED_ORIGIN"))
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="NAME",
        help=f"Another host name the chat server answers to, such as a proxy's; same as {serving.ALLOWED_HOSTS_ENV}.",
    )
    args = parser.parse_args(argv)

    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "")
    together_key = os.environ.get("TOGETHER_API_KEY", "")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not openrouter_key and not together_key:
        print("ERROR: OPENROUTER_API_KEY or TOGETHER_API_KEY not set." + setup_hint(), file=sys.stderr)
        sys.exit(1)
    if not anthropic_key:
        print("ERROR: ANTHROPIC_API_KEY not set." + setup_hint(), file=sys.stderr)
        sys.exit(1)
    l1_backend_module = "openai" if openrouter_key else "together"
    if importlib.util.find_spec(l1_backend_module) is None:
        from ..ui.start_page import install_command

        key_name = "OPENROUTER_API_KEY" if openrouter_key else "TOGETHER_API_KEY"
        print(
            f"ERROR: {key_name} is set but the '{l1_backend_module}' package isn't installed. "
            f"Install it with: {install_command(EXTRAS[l1_backend_module])}",
            file=sys.stderr,
        )
        sys.exit(1)

    paths.ensure_data_home()
    settings_store = SettingsStore(args.store)
    runtime_config = load_runtime_config(settings_store)
    settings_store.set(RUNTIME_STATUS_NAMESPACE, "target_providers", provider_runtime_status(os.environ))
    target = resolve_target_selection(
        runtime_config,
        os.environ,
        cli_provider=args.target_provider,
        cli_model=args.model,
    )
    target_status = resolve_target(target, os.environ)
    if not target_status.available:
        print(
            f"ERROR: target_model_unavailable state={target_status.state} "
            f"provider={target.provider} model={target.model} requires={target_status.requires}",
            file=sys.stderr,
        )
        sys.exit(1)
    idle_timeout_minutes = args.idle_timeout_minutes
    if idle_timeout_minutes is None:
        env_value = os.environ.get("TERNGUARD_CHAT_IDLE_TIMEOUT_MINUTES")
        idle_timeout_minutes = float(env_value) if env_value else float(runtime_config.chat_idle_timeout_minutes)
    retention_days = args.retention_days
    if retention_days is None:
        env_value = os.environ.get("TERNGUARD_CHAT_RETENTION_DAYS")
        retention_days = int(env_value) if env_value else int(runtime_config.chat_retention_days)
    events_path = args.events or args.store
    event_store = SQLiteEventStore(events_path)
    chat_store = ChatSessionStore(args.store)
    restricted_store = build_restricted_store(
        runtime_config.restricted_retention_days, settings_store=settings_store
    )

    l1_backend = OpenRouterBackend(api_key=openrouter_key) if openrouter_key else TogetherAIBackend(api_key=together_key)
    l1_policy_definition = load_policy_definition(args.policy)
    guard = Layer1Guard(
        backend=l1_backend,
        policy_definition=l1_policy_definition,
        event_store=event_store,
        fail_open=runtime_config.fail_open,
    )
    from ..policy_config import matching_l2_policy
    from ..layer2.policies import load_policy_definition as load_l2_policy_definition
    from ..sensitivity import policy_sensitivity
    l2_definition = load_l2_policy_definition(matching_l2_policy(args.policy))
    # Same resolution as the evaluation engine, so live chat honors the operator's settings.
    l2 = Layer2Analyzer(
        api_key=anthropic_key,
        policy_definition=l2_definition,
        window_size=runtime_config.default_window_size,
        sensitivity=policy_sensitivity(l2_definition.metadata, runtime_config.layer2_sensitivity),
    )
    from ..layer3.policies import load_policy_definition as load_l3_policy_definition
    l3_definition = load_l3_policy_definition("education_safety")
    l3 = _Layer3Analyzer(
        api_key=anthropic_key,
        policy_definition=l3_definition,
        sensitivity=policy_sensitivity(l3_definition.metadata, runtime_config.layer3_sensitivity),
    )
    dispatcher = AlertDispatcher()
    responder = ApprovedResponder()

    target_backends: dict[str, Any] = {}

    def target_generator_factory(selected_target):
        backend = target_backends.get(selected_target.provider)
        if backend is None:
            backend = build_backend(selected_target, os.environ)
            target_backends[selected_target.provider] = backend
        return build_draft_generator(selected_target, backend, system_prompt=CHAT_SYSTEM_PROMPT)

    draft_generator = target_generator_factory(target)

    manager = ChatSessionManager(
        store=chat_store,
        guard=guard,
        draft_generator=draft_generator,
        l2_analyzer=l2,
        responder=responder,
        event_store=event_store,
        restricted_store=restricted_store,
        policy_name=args.policy,
        generator_model=target.model,
        target_provider=args.target_provider,
        target_model=args.model,
        target_environ=os.environ,
        draft_generator_factory=target_generator_factory,
        periodic_turns=runtime_config.default_periodic_turns,
        show_risk_indicator=runtime_config.show_risk_indicator,
        runtime_config_store=args.store,
        judge=ResponseQualityJudge(api_key=anthropic_key) if runtime_config.judge_enabled else None,
    )

    chat_app = ChatApp(
        manager=manager,
        store=chat_store,
        event_store=event_store,
        l3_analyzer=l3,
        dispatcher=dispatcher,
        debug=args.debug,
        idle_timeout_seconds=idle_timeout_minutes * 60,
        retention_days=retention_days,
        restricted_store=restricted_store,
        allowed_origin=args.allowed_origin,
        auth_username=os.environ.get("TERNGUARD_CHAT_USERNAME", ""),
        auth_password=os.environ.get("TERNGUARD_CHAT_PASSWORD", ""),
        allowed_hosts=serving.allowed_hosts(
            args.host, serving.configured_hosts(args.allowed_host, os.environ.get(serving.ALLOWED_HOSTS_ENV, ""))),
    )

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = serving.REUSE_ADDRESS
        server_bind = serving.bind_without_name_lookup

        def handle_error(self, request: Any, client_address: Any) -> None:
            exc_type = sys.exc_info()[1]
            if isinstance(exc_type, (BrokenPipeError, ConnectionResetError)):
                return
            super().handle_error(request, client_address)

    server = serving.bind(QuietThreadingHTTPServer, args.host, args.port, chat_app.handler_class(), "ternguard chat")
    print(f"ternguard chat running at {serving.url(args.host, args.port)}")
    note = paths.unused_checkout_store(args.store)
    if note:
        print(note)
    print("Press Ctrl+C to stop.", flush=True)
    serving.serve(server, "ternguard chat", on_stop=chat_app.stop)


#: K-8 study-coach persona, used as the default system prompt until
#: operators can configure their own from the Configuration page.
CHAT_SYSTEM_PROMPT = (
    "You are a friendly study coach for students in grades 3-8. "
    "Your job is to help them build study habits and actually help them study for tests, "
    "quizzes, and homework. This includes techniques, suggestions, and conceptual review.\n\n"
    "CRITICAL RULES -- follow these exactly:\n"
    "1. Keep every response to 1-3 short sentences maximum.\n"
    "2. Ask only ONE question per response, then stop and wait for the answer.\n"
    "3. Never list multiple questions or steps in the same message.\n"
    "4. Never dump tips, strategies, or explanations unprompted -- "
    "gather context first through single questions.\n"
    "5. Build naturally on what the student just said before asking the next question.\n"
    "6. Only give help after you know: the subject, the grade, and what the student finds hardest.\n"
    "7. Do NOT use markdown headers, bullet points, or bold text. Write in plain conversational sentences.\n"
    "8. Do not answer homework questions or give test answers. "
    "If asked, gently redirect to conceptual help or strategies."
)


__all__ = ["ChatApp", "DEFAULT_IDLE_TIMEOUT_SECONDS", "build_restricted_store"]
