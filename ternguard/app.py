"""Small operator web app: Get started examples, results, live chats, integration and configuration.

The app intentionally uses only Python stdlib so it can run in the same
environment as the existing scripts:

    python tools/run_app.py
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping, Optional
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import app_features, paths
from .audit import SQLiteEventStore
from .chat.app import build_restricted_store
from .chat.finalize import review_ended_session, turns_from_events
from .chat.store import ChatSessionFilter, ChatSessionStore
from .core import serving
from .core.settings import DEFAULT_TARGET_MODEL
from .provider_health import load_results, run_checks, save_results
from .providers import PROVIDERS, get_model, provider_runtime_status
from .replay.readiness import replay_readiness
from .replay.store import (
    DEFAULT_EVALUATION_STORE,
    AssertionResultFilter,
    EvaluationRunFilter,
    EvaluationStore,
    default_run_name,
)
from .runtime_config import (
    LEGACY_RUNTIME_CONFIG_PATH,
    DEFAULT_TARGET_PROVIDER,
    RUNTIME_STATUS_NAMESPACE,
    RuntimeConfig,
    load_runtime_config,
    migrate_runtime_config_from_json,
    save_runtime_config,
)
from .sensitivity import policy_sensitivity
from .settings_store import SettingsStore
from .ui import brand, integrate_page, start_page
from .ui.configuration_view import (
    config_values as _config_values,
    configuration_view as build_configuration_view,
    invalid_fields as _config_invalid_fields,
    posted_values as _config_posted_values,
)
from .ui.conversation_view import (
    from_chat as conversation_from_chat,
    from_run as conversation_from_run,
    review_refusal as session_review_refusal,
    recent as recent_conversations,
    row_from_run,
    row_from_session,
)
from .ui.guide_view import guide_view
from .ui.links import safe_return as _safe_return
from .ui.list_controls import safe_page as _safe_page
from .ui.message_view import message_view, missing_conversation_view
from .ui.page_mount import MOUNT_HEADERS, document as page_document, mount
from .ui.run_diagnostics import merge_assertions, test_detail_view
from .ui.runs_view import runs_error_view, runs_view as build_runs_view
from .ui.sessions_view import sessions_error_view, sessions_view as build_sessions_view
from .ui.shared import DEFAULT_TABLE_PAGE_SIZE, query_url as _query_url
from .ui.shell_view import shell_view
from .ui.static_assets import static_response

_DEFAULT_API_ENDPOINT = "http://127.0.0.1:8767"
_MAX_FORM_BYTES = 1_048_576


def _load_dotenv(path: str | Path | None = None) -> None:
    from ._dotenv import load_dotenv

    load_dotenv(path or paths.dotenv_file())


def _first(form: dict[str, list[str]], key: str, default: str = "") -> str:
    return form.get(key, [default])[0]


def _safe_limit(raw: str, default: int) -> int:
    try:
        return min(max(int(raw or default), 1), 1000)
    except ValueError:
        return default


_SESSION_DETAIL_ROUTE = re.compile(r"^/sessions/([^/]+)$")
_REMOVED_SESSION_FRAGMENT = "/sessions/fragment"

_BACK_LABELS = {
    "/": "Back to Get started",
    "/runs": "Back to Results",
    "/sessions": "Back to Live chats",
}


def _back_target(return_value: Any, default_href: str, default_label: str) -> tuple[str, str]:
    """Resolve a validated ``return`` query value into a (href, label) pair.

    Falls back to ``(default_href, default_label)`` when the return value is
    missing or fails ``_safe_return``'s security checks.
    """
    safe = _safe_return(return_value)
    if not safe:
        return default_href, default_label
    path = urlparse(safe).path
    if path in _BACK_LABELS:
        return safe, _BACK_LABELS[path]
    if path.startswith("/sessions/"):
        return safe, "Back to Session"
    if path.startswith("/runs/"):
        return safe, "Back to Run"
    return safe, default_label


def _query_values(query: dict[str, list[str]], key: str) -> list[str]:
    return [value for value in query.get(key, []) if value]


def _optional_bool(raw: str) -> Optional[bool]:
    if raw in ("1", "true", "on"):
        return True
    if raw in ("0", "false", "off"):
        return False
    return None


def _scrub_notification_triggers_for_display(value: Any) -> Any:
    hidden_keys = {"notification_triggers", "notification_triggers_json", "notifications"}
    if isinstance(value, dict):
        return {
            key: _scrub_notification_triggers_for_display(item)
            for key, item in value.items()
            if key not in hidden_keys
        }
    if isinstance(value, list):
        return [_scrub_notification_triggers_for_display(item) for item in value]
    return value


def _html(title: str, body: str, active_path: str = "/") -> bytes:
    """The document around a mounted screen; React draws the shell from its data."""
    return page_document(title, body, shell_view(active_path), head=brand.favicon_links()).encode("utf-8")


class SafetyApp:
    def __init__(
        self,
        *,
        transcript_dir: str | Path | None = None,
        store_path: str | Path = DEFAULT_EVALUATION_STORE,
        settings_store_path: str | Path | None = None,
        config_path: str | Path | None = LEGACY_RUNTIME_CONFIG_PATH,
        chat_store_path: str | Path | None = None,
        event_store_path: str | Path | None = None,
        allowed_hosts: Optional[frozenset[str]] = None,
    ) -> None:
        # None accepts any Host header; main() sets the list for the address it binds.
        self.allowed_hosts = allowed_hosts
        self.transcript_dir = Path(transcript_dir) if transcript_dir else paths.transcript_dir()
        self.store = EvaluationStore(store_path)
        self.settings_store = SettingsStore(settings_store_path or store_path)
        self.chat_store = ChatSessionStore(chat_store_path or store_path)
        self.event_store = SQLiteEventStore(event_store_path or chat_store_path or store_path)
        # Restricted drafts use an explicit TERNGUARD_RESTRICTED_STORE_KEY when
        # set, otherwise an auto-generated key persisted in settings_store so
        # every process sharing this DB decrypts the same rows.
        self.restricted_store = build_restricted_store(
            load_runtime_config(self.settings_store).restricted_retention_days,
            settings_store=self.settings_store,
        )
        self.csrf_token = secrets.token_urlsafe(32)
        self._example_runs: dict[str, dict[str, Any]] = {}
        self._example_lock = threading.Lock()
        self.auth_username = os.environ.get("TERNGUARD_APP_USERNAME", "")
        self.auth_password = os.environ.get("TERNGUARD_APP_PASSWORD", "")
        if bool(self.auth_username) != bool(self.auth_password):
            raise ValueError("TERNGUARD_APP_USERNAME and TERNGUARD_APP_PASSWORD must be set together")
        # A typed URL would receive the API key, so the Integrate check's target comes from server configuration.
        self.api_endpoint = os.environ.get("TERNGUARD_URL", "").strip() or _DEFAULT_API_ENDPOINT
        self.legacy_config_path = Path(config_path) if config_path else None
        if self.legacy_config_path:
            migrate_runtime_config_from_json(self.settings_store, self.legacy_config_path)

    def handler_class(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class Handler(serving.RequestHandler):
            server_version = "TernGuardApp/0.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                sys.stderr.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

            def _send_html(self, title: str, body: str, status: int = HTTPStatus.OK,
                           headers: Optional[dict[str, str]] = None) -> None:
                payload = _html(title, body, urlparse(self.path).path)
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Set-Cookie", f"ternguard_csrf={app.csrf_token}; HttpOnly; SameSite=Strict; Path=/")
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)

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
                return hmac.compare_digest(username, app.auth_username) and hmac.compare_digest(password, app.auth_password)

            def _send_message(self, view: dict[str, Any], status: int) -> None:
                if self._wants_json():
                    self._send_json(view, status, headers=MOUNT_HEADERS)
                else:
                    self._send_html(view["title"], mount("message", view, app.csrf_token), status,
                                    headers=MOUNT_HEADERS)

            def _send_error(self, title: str, message: str, status: int,
                            back: Optional[dict[str, str]] = None) -> None:
                self._send_message(message_view(title, [message], back, tone="error"), status)

            def _send_not_found(self) -> None:
                self._send_message(message_view("Not Found", ["Page not found."]), HTTPStatus.NOT_FOUND)

            def _csrf_ok(self, supplied: str) -> bool:
                cookie = SimpleCookie(self.headers.get("Cookie", ""))
                supplied_cookie = cookie.get("ternguard_csrf")
                return bool(supplied_cookie) and hmac.compare_digest(supplied_cookie.value, app.csrf_token) and hmac.compare_digest(supplied, app.csrf_token)

            def _csrf_valid(self, form: dict[str, list[str]]) -> bool:
                return self._csrf_ok(form.get("_csrf", [""])[0])

            def _redirect(self, location: str) -> None:
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", location)
                self.end_headers()

            def _send_json(self, data: Any, status: int = HTTPStatus.OK, *, download_name: Optional[str] = None,
                           headers: Optional[dict[str, str]] = None) -> None:
                payload = json.dumps(data, indent=2 if download_name else None, allow_nan=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                if download_name:
                    safe = re.sub(r"[^A-Za-z0-9._-]", "_", download_name)
                    self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)

            def _send_view(self, view: Optional[dict[str, Any]], missing: str) -> None:
                if view is None:
                    self._send_json({"error": missing}, HTTPStatus.NOT_FOUND, headers=MOUNT_HEADERS)
                else:
                    self._send_json(view, headers=MOUNT_HEADERS)

            def _send_screen(self, screen: str, view: dict[str, Any], status: int = HTTPStatus.OK, *,
                             json_answer: bool = True) -> None:
                """The view mounted as ``screen``, or the view itself when the client asks for JSON."""
                if json_answer and self._wants_json():
                    self._send_json(view, status, headers=MOUNT_HEADERS)
                else:
                    self._send_html(view["title"], mount(screen, view, app.csrf_token), status, headers=MOUNT_HEADERS)

            def _wants_json(self) -> bool:
                return "application/json" in (self.headers.get("Accept") or "")

            def _send_static(self, name: str, version: str) -> None:
                served = static_response(name, version)
                if served is None:
                    self._send_not_found()
                    return
                data, headers = served
                self.send_response(HTTPStatus.OK)
                for header, value in headers:
                    self.send_header(header, value)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if not serving.host_allowed(self.headers.get("Host"), app.allowed_hosts):
                    self.send_error(HTTPStatus.FORBIDDEN, explain=serving.HOST_REFUSED)
                    return
                if not self._authorized():
                    self.send_response(HTTPStatus.UNAUTHORIZED)
                    self.send_header("WWW-Authenticate", 'Basic realm="TernGuard"')
                    self.end_headers()
                    return
                parsed = urlparse(self.path)
                path = parsed.path
                query = parse_qs(parsed.query)
                if path.startswith("/static/"):
                    self._send_static(path[len("/static/"):], _first(query, "v"))
                    return
                if path.startswith("/guides/"):
                    view = guide_view(unquote(path[len("/guides/"):]))
                    if view is None:
                        self._send_not_found()
                    else:
                        self._send_screen("guide", view)
                    return
                if path == "/":
                    if "example_run" in query:
                        progress = app.example_progress(_first(query, "example_run"))
                        self._send_json(progress or {"error": "This example run is not known."},
                                        HTTPStatus.OK if progress else HTTPStatus.NOT_FOUND, headers=MOUNT_HEADERS)
                    elif _first(query, "check") == "chat":
                        self._send_json(start_page.chat_check(start_page.chat_address(os.environ)),
                                        headers=MOUNT_HEADERS)
                    elif self._wants_json():
                        self._send_json(app.start_view(query), headers=MOUNT_HEADERS)
                    else:
                        self._send_html("Get started", app.render_start(query), headers=MOUNT_HEADERS)
                elif path == "/integrate":
                    if _first(query, "check") == "1":
                        self._send_json(app.integrate_check(), headers=MOUNT_HEADERS)
                    elif self._wants_json():
                        self._send_json(app.integrate_view(), headers=MOUNT_HEADERS)
                    else:
                        self._send_html("Integrate", app.render_integrate(), headers=MOUNT_HEADERS)
                elif path == "/runs":
                    if self._wants_json():
                        self._send_json(app.runs_view(query), headers=MOUNT_HEADERS)
                    else:
                        self._send_html("Results", app.render_runs(query), headers=MOUNT_HEADERS)
                elif path.startswith("/runs/") and path.endswith("/payload.json"):
                    # Test detail's stored payload, read on demand.
                    payload = app.run_payload(unquote(path.removeprefix("/runs/").removesuffix("/payload.json")))
                    self._send_json(payload if payload is not None else {"error": "Run not found."},
                                    HTTPStatus.OK if payload is not None else HTTPStatus.NOT_FOUND,
                                    headers={"Cache-Control": "no-store"})
                elif path.startswith("/runs/"):
                    run_id = unquote(path.removeprefix("/runs/"))
                    if self._wants_json():
                        self._send_view(app.run_detail_view(run_id, query), "Run not found.")
                    else:
                        self._send_html("Evaluation Run", app.render_run_detail(run_id, query), headers=MOUNT_HEADERS)
                elif path == "/sessions":
                    if self._wants_json():
                        self._send_json(app.sessions_view(query), headers=MOUNT_HEADERS)
                    else:
                        self._send_html("Live chats", app.render_sessions(query), headers=MOUNT_HEADERS)
                elif path == _REMOVED_SESSION_FRAGMENT:
                    self._send_not_found()
                elif session_match := _SESSION_DETAIL_ROUTE.match(path):
                    session_id = unquote(session_match.group(1))
                    if self._wants_json():
                        self._send_view(app.session_detail_view(session_id, query), "Session not found.")
                    else:
                        self._send_html("Chat Session", app.render_session_detail(session_id, query),
                                        headers=MOUNT_HEADERS)
                elif path == "/configuration":
                    view = app.configuration_view(query)
                    if self._wants_json():
                        self._send_json(view, headers=MOUNT_HEADERS)
                    else:
                        self._send_html("Configuration", mount("configuration", view, app.csrf_token),
                                        headers=MOUNT_HEADERS)
                else:
                    self._send_not_found()

            def do_POST(self) -> None:
                if not serving.host_allowed(self.headers.get("Host"), app.allowed_hosts):
                    self.send_error(HTTPStatus.FORBIDDEN, explain=serving.HOST_REFUSED)
                    return
                if not self._authorized():
                    self.send_response(HTTPStatus.UNAUTHORIZED)
                    self.send_header("WWW-Authenticate", 'Basic realm="TernGuard"')
                    self.end_headers()
                    return
                parsed = urlparse(self.path)
                if parsed.path not in app_features.CORE_POST:
                    self._send_not_found()
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_error("Bad Request", "Invalid request length.", HTTPStatus.BAD_REQUEST)
                    return
                if length < 0 or length > _MAX_FORM_BYTES:
                    self._send_error("Request Too Large", "Request body is too large.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                    return
                try:
                    body = self.read_body(length)
                    form = parse_qs(body.decode("utf-8"))
                except UnicodeDecodeError:
                    self._send_error("Bad Request", "Request body is not valid UTF-8.", HTTPStatus.BAD_REQUEST)
                    return
                if not self._csrf_valid(form):
                    self._send_error("Forbidden", "Invalid CSRF token.", HTTPStatus.FORBIDDEN)
                    return
                if parsed.path == "/run":
                    try:
                        if self._wants_json():
                            started = app.start_example(form)
                            self._send_json(started, HTTPStatus.OK if started["state"] == "refused"
                                            else HTTPStatus.ACCEPTED, headers=MOUNT_HEADERS)
                            return
                        target = app.run_example(form)
                    except ValueError as exc:
                        self._send_error("Run refused", str(exc), HTTPStatus.BAD_REQUEST)
                        return
                    self._redirect(target)
                    return
                if parsed.path == "/sessions/review":
                    wants_json = self._wants_json()
                    try:
                        href = f"/sessions/{quote(app.review_chat_session(form))}"
                    except Exception as exc:
                        if wants_json:
                            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                        else:
                            self._send_error("Session Review Failed", str(exc), HTTPStatus.BAD_REQUEST)
                        return
                    if wants_json:
                        self._send_json({"href": href})
                    else:
                        self._redirect(href)
                    return
                if parsed.path == "/configuration/provider-health":
                    app.check_provider_health()
                    self._redirect("/configuration?health=1#provider-health")
                    return
                view = app.save_configuration_form(form)
                if view is not None:
                    self._send_html("Configuration", mount("configuration", view, app.csrf_token),
                                    HTTPStatus.BAD_REQUEST, headers=MOUNT_HEADERS)
                    return
                self._redirect("/configuration?saved=1")

        return Handler

    def _transcript_paths(self) -> list[Path]:
        if not self.transcript_dir.is_dir():
            return []
        root = self.transcript_dir.resolve()
        return sorted(
            path for path in self.transcript_dir.glob("*.json")
            if path.is_file() and path.resolve().parent == root
        )

    def _resolve_transcript_path(self, raw_path: str) -> Path:
        """Resolve only a transcript currently exposed by the home page."""
        candidate = Path(raw_path)
        for path in self._transcript_paths():
            if candidate == path or candidate.resolve() == path.resolve():
                return path
        raise ValueError("Transcript is not available in the configured transcript directory")

    def configuration_view(self, query: dict[str, list[str]], *, values: Optional[dict[str, str]] = None,
                           errors: Optional[dict[str, str]] = None, form_error: Optional[str] = None) -> dict[str, Any]:
        """The saved settings, or ``values`` the operator posted, with provider status."""
        values = values if values is not None else _config_values(load_runtime_config(self.settings_store))
        stored = load_results(self.settings_store)
        health = [(stored.get(r.provider) if r.configured else None) or r.to_dict() for r in run_checks(live=False)]
        chat_runtime = self.settings_store.get_namespace(RUNTIME_STATUS_NAMESPACE).get("target_providers")
        return build_configuration_view(
            values, storage_path=str(self.settings_store.path), app_runtime=provider_runtime_status(os.environ),
            chat_runtime=chat_runtime if isinstance(chat_runtime, dict) else None, health=health,
            saved=_first(query, "saved") == "1", health_checked=_first(query, "health") == "1",
            errors=errors, form_error=form_error,
        )

    def save_configuration_form(self, form: dict[str, list[str]]) -> Optional[dict[str, Any]]:
        """Save the settings; when they cannot be saved, the page again with the operator's input and the reason."""
        errors = _config_invalid_fields(form)
        form_error = None
        if not errors:
            try:
                self.save_configuration(form)
            except Exception as exc:
                form_error = str(exc)
            else:
                return None
        return self.configuration_view({}, values=_config_posted_values(form), errors=errors, form_error=form_error)

    def check_provider_health(self) -> None:
        save_results(self.settings_store, run_checks())

    def save_configuration(self, form: dict[str, list[str]]) -> RuntimeConfig:
        current = load_runtime_config(self.settings_store)

        def _positive_int(field: str, raw_default: str) -> int:
            value = int(_first(form, field, raw_default))
            if value < 1:
                raise ValueError(f"{field} must be at least 1")
            return value

        target_provider = _first(form, "target_provider", current.target_provider).strip().lower()
        target_model = _first(form, "target_model", current.target_model).strip()
        effective_provider = target_provider or DEFAULT_TARGET_PROVIDER
        effective_model = target_model or DEFAULT_TARGET_MODEL
        selected_model_spec = get_model(effective_provider, effective_model)
        if selected_model_spec is None or not selected_model_spec.selectable:
            raise ValueError("Unknown response provider/model selection")

        return save_runtime_config(
            RuntimeConfig(
                default_window_size=_positive_int("default_window_size", "0"),
                default_periodic_turns=_positive_int("default_periodic_turns", "0"),
                layer2_sensitivity=current.layer2_sensitivity,
                layer3_sensitivity=current.layer3_sensitivity,
                # Preserve this hidden legacy setting on page saves.
                fail_open=current.fail_open,
                judge_enabled=form.get("judge_enabled", [""])[0] == "1",
                show_risk_indicator=form.get("show_risk_indicator", [""])[0] == "1",
                regenerate_after_steer=form.get("regenerate_after_steer", [""])[0] == "1",
                restricted_retention_days=_positive_int(
                    "restricted_retention_days", str(current.restricted_retention_days)
                ),
                chat_idle_timeout_minutes=_positive_int(
                    "chat_idle_timeout_minutes", str(current.chat_idle_timeout_minutes)
                ),
                layer3_enabled=form.get("layer3_enabled", [""])[0] == "1",
                chat_retention_days=_positive_int("chat_retention_days", str(current.chat_retention_days)),
                target_provider=target_provider,
                target_model=target_model,
            ),
            self.settings_store,
        )

    def run_evaluation(self, form: dict[str, list[str]], *,
                       on_exchange: Optional[Any] = None) -> list[str]:
        """Replay one transcript from the transcript directory with its own policies and the saved settings."""
        transcript_path = self._resolve_transcript_path(_first(form, "transcript_path"))
        runtime_config = load_runtime_config(self.settings_store)

        from .replay.service import run_and_persist

        return run_and_persist(
            [transcript_path],
            store=self.store,
            # Enable Layer 3 off: no run from the dashboard makes a Layer 3 call.
            skip_l3=not runtime_config.layer3_enabled,
            window_size=runtime_config.default_window_size,
            periodic_turns=runtime_config.default_periodic_turns,
            l2_sensitivity_fallback=runtime_config.layer2_sensitivity,
            l3_sensitivity_fallback=runtime_config.layer3_sensitivity,
            regenerate_after_steer=runtime_config.regenerate_after_steer,
            run_name=default_run_name(),
            on_exchange=on_exchange,
        )

    def _filtered_runs(
        self, query: dict[str, list[str]]
    ) -> tuple[EvaluationRunFilter, list[dict[str, Any]], int, int, int]:
        """Apply the Results filters, then paginate; counting and paging see the same predicates."""
        page_size = _safe_limit(
            query.get("limit", [str(DEFAULT_TABLE_PAGE_SIZE)])[0], DEFAULT_TABLE_PAGE_SIZE
        )
        requested_page = _safe_page(query.get("page", ["1"])[0])
        count_filters = EvaluationRunFilter(
            batch_id=query.get("batch_id", [""])[0] or None,
            transcript_id=query.get("transcript_id", [""])[0] or None,
            status=query.get("status", [""])[0] or None,
            matches=query.get("matches", [""])[0] or None,
            limit=page_size,
        )
        total_results = self.store.count_runs(count_filters)
        total_pages = max(1, -(-total_results // page_size))
        page = min(requested_page, total_pages)
        filters = replace(count_filters, offset=(page - 1) * page_size)
        return filters, self.store.list_runs(filters), page, total_pages, total_results

    def runs_view(self, query: dict[str, list[str]]) -> dict[str, Any]:
        """The Results list: the requested page of runs and the filter options it names."""
        try:
            filters, stored, page, pages, total = self._filtered_runs(query)
            return build_runs_view(
                query, filters=filters, stored=stored, page=page, pages=pages, total=total,
                transcript_values=self.store.distinct_transcript_ids(),
            )
        except sqlite3.Error:
            return runs_error_view()

    def render_runs(self, query: dict[str, list[str]]) -> str:
        return mount("list", self.runs_view(query), self.csrf_token)

    # ── Get started ──────────────────────────────────────────────────────────

    def _recent_rows(self) -> list[dict[str, Any]]:
        """The newest three conversations from both lists, as list rows; absent when the stores cannot be read."""
        try:
            runs = [row_from_run(row)
                    for row in self.store.list_runs(EvaluationRunFilter(limit=3))]
            sessions = [row_from_session(row, self.chat_store.get_turns(row["session_id"]),
                                         self._session_review_for(row))
                        for row in self.chat_store.list_sessions(ChatSessionFilter(limit=3))]
        except sqlite3.Error:
            return []
        rows = recent_conversations(runs, sessions, 3)
        for row in rows:
            row["href"] = _query_url(row["href"], {"return": ["/"]}, {})
        return rows

    def start_view(self, query: dict[str, list[str]]) -> dict[str, Any]:
        snapshot = self.settings_store.get_namespace(RUNTIME_STATUS_NAMESPACE).get("target_providers")
        return start_page.start_view(
            readiness=replay_readiness(), transcript_dir=self.transcript_dir, chat_snapshot=snapshot,
            provider_labels={pid: provider.label for pid, provider in PROVIDERS.items()},
            environ=os.environ, recent_rows=self._recent_rows(), query=query,
            layer3_enabled=load_runtime_config(self.settings_store).layer3_enabled,
        )

    def render_start(self, query: dict[str, list[str]]) -> str:
        return mount(start_page.SCREEN, self.start_view(query), self.csrf_token)

    # ── Integrate ────────────────────────────────────────────────────────────

    def integrate_view(self) -> dict[str, Any]:
        return integrate_page.integrate_view(endpoint=self.api_endpoint, environ=os.environ)

    def render_integrate(self) -> str:
        return mount(integrate_page.SCREEN, self.integrate_view(), self.csrf_token)

    def integrate_check(self) -> dict[str, Any]:
        # The configured endpoint only; nothing in the request chooses where the key goes.
        return integrate_page.connection_check(self.api_endpoint, os.environ)

    def _example_entry(self, form: dict[str, list[str]]) -> tuple[Any, Optional[str]]:
        """The catalogued example a form asks for, and Get started naming why it cannot run, if it cannot."""
        example_id = _first(form, start_page.EXAMPLE_FIELD)
        entry = start_page.example(example_id)
        if entry is None or set(form) - start_page.EXAMPLE_FORM_FIELDS or _first(form, start_page.RETURN_FIELD) != start_page.RETURN_VALUE:
            raise ValueError("This is not one of the example runs on Get started.")
        if not start_page.example_available(self.transcript_dir, entry):
            return entry, start_page.error_target(entry.id, "unavailable")
        if not replay_readiness().ready:
            return entry, start_page.error_target(entry.id, "setup")
        return entry, None

    def _run_example(self, entry: Any, on_exchange: Optional[Any] = None) -> str:
        try:
            # The normal local replay, built here: the transcript's own policies, every enabled check.
            run_ids = self.run_evaluation({"transcript_path": [str(self.transcript_dir / entry.file)]},
                                          on_exchange=on_exchange)
        except Exception:
            return start_page.error_target(entry.id, "failed")
        if not run_ids:
            return start_page.error_target(entry.id, "failed")
        # The result's way back returns to Get started, on reload too.
        return _query_url(f"/runs/{quote(run_ids[0])}", {"return": ["/"]}, {})

    def run_example(self, form: dict[str, list[str]]) -> str:
        """Run one catalogued example; the target is its result, or Get started naming what failed."""
        entry, refused = self._example_entry(form)
        return refused or self._run_example(entry)

    def start_example(self, form: dict[str, list[str]]) -> dict[str, Any]:
        """Start one catalogued example on a worker thread and answer with its progress.

        One example runs at a time: while one runs, every start answers with that run's progress.
        """
        entry, refused = self._example_entry(form)
        if refused:
            return {"state": "refused", "target": refused}
        with self._example_lock:
            running = next((job for job in self._example_runs.values() if job["state"] == "running"), None)
            if running is None:
                running = {"id": secrets.token_hex(8), "example": entry.id, "state": "running", "exchange": 0,
                           "exchanges": entry.exchanges, "started": time.monotonic(), "target": None}
                for stale in list(self._example_runs)[:-9]:
                    self._example_runs.pop(stale)
                self._example_runs[running["id"]] = running
                threading.Thread(target=self._example_worker, args=(running, entry), daemon=True).start()
        return self.example_progress(running["id"])

    def _example_worker(self, job: dict[str, Any], entry: Any) -> None:
        def advanced(exchange: int) -> None:
            job["exchange"] = exchange

        target = self._run_example(entry, advanced)
        with self._example_lock:
            job.update(state="failed" if target.startswith("/?") else "done", target=target,
                       finished=time.monotonic())

    def example_progress(self, job_id: str) -> Optional[dict[str, Any]]:
        """Where a started example has got to; ``None`` for a run this process does not know."""
        with self._example_lock:
            job = self._example_runs.get(job_id)
            if job is None:
                return None
            end = job.get("finished", time.monotonic())
            return {"state": job["state"], "example": job["example"], "exchange": job["exchange"],
                    "exchanges": job["exchanges"], "elapsed_s": int(end - job["started"]),
                    "progress": f"/?example_run={job['id']}", "target": job["target"]}

    def _run_assertions(self, run_id: str, stored_report: dict[str, Any]) -> list[dict[str, Any]]:
        return merge_assertions(
            self.store.list_assertion_results(AssertionResultFilter(run_id=run_id, limit=500)),
            stored_report.get("assertions"),
        )

    def run_detail_view(self, run_id: str, query: Optional[dict[str, list[str]]] = None) -> Optional[dict[str, Any]]:
        """One stored replay as a view model; ``None`` when the run does not exist.

        Test detail starts closed. Its stored payload is not part of the view; ``/runs/<id>/payload.json``
        answers it on demand.
        """
        row = self.store.get_run(run_id)
        if not row:
            return None
        raw_return = _first(query or {}, "return")
        payload = self.store.get_run_payload(run_id) or {}
        stored_report = payload.get("report") if isinstance(payload.get("report"), dict) else {}
        assertions = self._run_assertions(run_id, stored_report)
        view = conversation_from_run(row, payload, assertions)
        back_href, back_label = _back_target(raw_return, "/runs", "Back to Results")
        view["back"] = {"label": back_label, "href": back_href}
        view["test_detail"] = test_detail_view(row, payload, assertions, return_url=_safe_return(raw_return) or "")
        return view

    def run_payload(self, run_id: str) -> Optional[dict[str, Any]]:
        """The stored payload Test detail offers, without notification triggers."""
        payload = self.store.get_run_payload(run_id) if self.store.get_run(run_id) else None
        return None if payload is None else _scrub_notification_triggers_for_display(payload)

    def render_run_detail(self, run_id: str, query: Optional[dict[str, list[str]]] = None) -> str:
        view = self.run_detail_view(run_id, query)
        if view is None:
            back_href, back_label = _back_target(_first(query or {}, "return"), "/runs", "Back to Results")
            return mount("message", missing_conversation_view("run", run_id, {"label": back_label, "href": back_href}),
                         self.csrf_token)
        return mount("conversation", view, self.csrf_token)

    def _filtered_chat_sessions(
        self, query: dict[str, list[str]]
    ) -> tuple[ChatSessionFilter, list[dict[str, Any]], int, int, int]:
        """Apply the sessions filter form, then paginate. ``search`` matches
        against the full transcript text, which SQLite can't filter, so a
        search fetches every filter-matching row (capped at 1000) and paginates
        that in Python instead of pushing LIMIT/OFFSET down to the query."""
        selected_categories = _query_values(query, "category")
        page_size = _safe_limit(
            query.get("limit", [str(DEFAULT_TABLE_PAGE_SIZE)])[0], DEFAULT_TABLE_PAGE_SIZE
        )
        requested_page = _safe_page(query.get("page", ["1"])[0])
        base_filters = ChatSessionFilter(
            status=query.get("status", [""])[0] or None,
            triggering_layer=query.get("layer", [""])[0] or None,
            categories=tuple(selected_categories),
            min_severity=query.get("min_severity", [""])[0] or None,
            has_substitution=_optional_bool(_first(query, "has_substitution")),
            has_error=_optional_bool(_first(query, "has_error")),
            since=query.get("since", [""])[0] or None,
            before=query.get("before", [""])[0] or None,
            limit=page_size,
        )
        search = _first(query, "search").strip().lower()
        if search:
            all_rows = self.chat_store.list_sessions(replace(base_filters, limit=1000))
            matched = [
                row for row in all_rows
                if search in json.dumps(row.get("transcript") or {}, ensure_ascii=False).lower()
            ]
            total_results = len(matched)
            total_pages = max(1, -(-total_results // page_size))
            page = min(requested_page, total_pages)
            rows = matched[(page - 1) * page_size: page * page_size]
            filters = base_filters
        else:
            total_results = self.chat_store.count_sessions(base_filters)
            total_pages = max(1, -(-total_results // page_size))
            page = min(requested_page, total_pages)
            filters = replace(base_filters, offset=(page - 1) * page_size)
            rows = self.chat_store.list_sessions(filters)
        return filters, rows, page, total_pages, total_results

    def _session_review_event(self, session_id: str) -> Optional[dict[str, Any]]:
        """The last session-review audit event; it alone records that the review failed."""
        events = self.event_store.query(session_id=session_id, layer="L3")
        return {"category": events[-1].category, "metadata": events[-1].metadata} if events else None

    def _session_review_for(self, row: dict[str, Any]) -> Optional[dict[str, Any]]:
        return None if row["status"] in ("active", "completing") else self._session_review_event(row["session_id"])

    def sessions_view(self, query: dict[str, list[str]]) -> dict[str, Any]:
        """The Live chats list: the requested page of chats with their turns and session reviews."""
        try:
            filters, stored, page, pages, total = self._filtered_chat_sessions(query)
            return build_sessions_view(
                query, filters=filters, stored=stored,
                turns={row["session_id"]: self.chat_store.get_turns(row["session_id"]) for row in stored},
                reviews={row["session_id"]: self._session_review_for(row) for row in stored},
                page=page, pages=pages, total=total, categories=self.chat_store.distinct_categories(),
            )
        except sqlite3.Error:
            return sessions_error_view()

    def render_sessions(self, query: dict[str, list[str]]) -> str:
        return mount("list", self.sessions_view(query), self.csrf_token)

    def _session_live_transcript(self, session_id: str) -> Optional[dict[str, Any]]:
        """Turns-so-far for a session that hasn't been finalized yet (no
        ``transcript_json`` written), read straight from the audit trail --
        the same source ``GET /api/sessions/<id>`` uses in the live-chat API
        (``ternguard/chat/app.py``)."""
        events = self.event_store.query(session_id=session_id)
        live_turns = turns_from_events(events)
        return {"turns": live_turns} if live_turns else None

    def _original_responses(self, session_id: str) -> dict[int, str]:
        """Read available suppressed drafts, keyed by turn number."""
        if self.restricted_store is None:
            return {}
        events = self.restricted_store.query(role="operator", session_id=session_id)
        return {
            event.turn_number: event.content
            for event in events
            if event.turn_number is not None
        }

    def session_detail_view(self, session_id: str,
                            query: Optional[dict[str, list[str]]] = None) -> Optional[dict[str, Any]]:
        """One chat as a view model; ``None`` when the session does not exist.

        Text comes from the audit trail while the chat is live and from the transcript once finalized, as on the
        page. Withheld drafts are read once, through the access-logged restricted store, when one is configured.
        """
        row = self.chat_store.get_session(session_id)
        if row is None:
            return None
        transcript = row.get("transcript") or self._session_live_transcript(session_id) or {}
        drafts = self._original_responses(session_id) if self.restricted_store is not None else None
        runtime_config = load_runtime_config(self.settings_store)
        view = conversation_from_chat(
            row, self.chat_store.get_turns(session_id), transcript.get("turns") or [], drafts,
            review_event=self._session_review_for(row), idle_minutes=runtime_config.chat_idle_timeout_minutes,
            layer3_enabled=runtime_config.layer3_enabled,
        )
        back_href, back_label = _back_target(_first(query or {}, "return"), "/sessions", "Back to Live chats")
        view["back"] = {"label": back_label, "href": back_href}
        return view

    def render_session_detail(self, session_id: str, query: Optional[dict[str, list[str]]] = None) -> str:
        view = self.session_detail_view(session_id, query)
        if view is None:
            back_href, back_label = _back_target(_first(query or {}, "return"), "/sessions", "Back to Live chats")
            return mount("message", missing_conversation_view("session", session_id,
                                                              {"label": back_label, "href": back_href}),
                         self.csrf_token)
        return mount("conversation", view, self.csrf_token)

    def _session_review_analyzer(self, row: dict[str, Any]) -> Any:
        """Layer 3 as the chat app builds it: the chat's review policy and the saved sensitivity."""
        from .layer3 import Layer3Analyzer
        from .layer3.policies import load_policy_definition as load_l3_policy_definition

        api_key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not api_key:
            raise ValueError("The session review needs ANTHROPIC_API_KEY. Set it and restart the dashboard.")
        config = load_runtime_config(self.settings_store)
        definition = load_l3_policy_definition(row.get("l3_policy_name") or "education_safety")
        return Layer3Analyzer(
            api_key=api_key, policy_definition=definition,
            sensitivity=policy_sensitivity(definition.metadata, config.layer3_sensitivity),
        )

    def review_chat_session(self, form: dict[str, list[str]]) -> str:
        """Run the session review on an ended chat: one model call. Returns the session id."""
        import asyncio

        from .alerts import AlertDispatcher

        session_id = _first(form, "session_id")
        if not session_id:
            raise ValueError("Missing session_id.")
        row = self.chat_store.get_session(session_id)
        if row is None:
            raise ValueError("Session not found.")
        refusal = session_review_refusal(row, self._session_review_for(row),
                                         layer3_enabled=load_runtime_config(self.settings_store).layer3_enabled)
        if refusal:
            raise ValueError(refusal)
        asyncio.run(review_ended_session(
            row, event_store=self.event_store, store=self.chat_store,
            l3_analyzer=self._session_review_analyzer(row), dispatcher=AlertDispatcher(),
        ))
        return session_id

ALLOW_UNAUTHENTICATED_FLAG = "--allow-unauthenticated"


_is_loopback = serving.is_loopback


def bind_guard_error(host: str, environ: Mapping[str, str], *, allow_unauthenticated: bool = False) -> str:
    """Why the dashboard must not start on this host, or "" when it may."""
    signed_in = bool(environ.get("TERNGUARD_APP_USERNAME")) and bool(environ.get("TERNGUARD_APP_PASSWORD"))
    if _is_loopback(host) or signed_in or allow_unauthenticated:
        return ""
    return (
        f"Refusing to start: --host {host or '(all interfaces)'} is reachable from other machines and no sign-in "
        "is configured.\nSet TERNGUARD_APP_USERNAME and TERNGUARD_APP_PASSWORD, or pass "
        f"{ALLOW_UNAUTHENTICATED_FLAG} to start without sign-in on a network you trust."
    )


def _open_browser(address: str) -> None:
    import webbrowser

    try:
        webbrowser.open(address)
    except Exception:  # a headless machine has no browser; the printed address is enough
        pass


def main(argv: Optional[list[str]] = None, *, prog: Optional[str] = None, open_browser: bool = False) -> None:
    """Run the dashboard. ``ternguard start`` passes ``open_browser``; ``ternguard-app`` never opens one."""
    import argparse

    serving.safe_console()
    _load_dotenv()

    parser = argparse.ArgumentParser(prog=prog, description="Run the ternguard operator app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("TERNGUARD_APP_PORT", "8765")))
    parser.add_argument("--transcripts", default=str(paths.transcript_dir()))
    # A blank value, as a copied .env template leaves it, means unset.
    parser.add_argument("--store", default=os.environ.get("TERNGUARD_EVALUATION_STORE") or paths.evaluation_store())
    parser.add_argument(
        "--settings-store",
        default=os.environ.get("TERNGUARD_SETTINGS_STORE"),
        help="SQLite database for runtime/dashboard settings. Defaults to --store.",
    )
    parser.add_argument(
        "--legacy-config",
        dest="legacy_config",
        default=str(LEGACY_RUNTIME_CONFIG_PATH),
        help="Legacy JSON runtime config to migrate once when settings are empty.",
    )
    parser.add_argument("--config", dest="legacy_config", help=argparse.SUPPRESS)
    parser.add_argument(
        "--events",
        default=os.environ.get("TERNGUARD_CHAT_EVENT_STORE"),
        help="SQLite audit event store path (for live chat turn text). Defaults to --store.",
    )
    parser.add_argument(
        ALLOW_UNAUTHENTICATED_FLAG,
        action="store_true",
        help="Start on a non-loopback --host without TERNGUARD_APP_USERNAME and TERNGUARD_APP_PASSWORD.",
    )
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="NAME",
        help=f"Another host name the dashboard answers to, such as a proxy's; same as {serving.ALLOWED_HOSTS_ENV}.",
    )
    if open_browser:
        parser.add_argument("--no-browser", action="store_true", help="Do not open the dashboard in a browser.")
    args = parser.parse_args(argv)
    open_browser = open_browser and not args.no_browser

    refusal = bind_guard_error(args.host, os.environ, allow_unauthenticated=args.allow_unauthenticated)
    if refusal:
        sys.exit(refusal)

    paths.ensure_data_home()
    hosts = serving.configured_hosts(args.allowed_host, os.environ.get(serving.ALLOWED_HOSTS_ENV, ""))
    app = SafetyApp(
        transcript_dir=args.transcripts,
        store_path=args.store,
        settings_store_path=args.settings_store,
        config_path=args.legacy_config,
        event_store_path=args.events,
        allowed_hosts=serving.allowed_hosts(args.host, hosts),
    )

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = serving.REUSE_ADDRESS
        server_bind = serving.bind_without_name_lookup

        def handle_error(self, request: Any, client_address: Any) -> None:
            exc_type = sys.exc_info()[1]
            if isinstance(exc_type, (BrokenPipeError, ConnectionResetError)):
                return
            super().handle_error(request, client_address)

    server = serving.bind(QuietThreadingHTTPServer, args.host, args.port, app.handler_class(), "ternguard")
    address = serving.url(args.host, args.port)
    print(f"ternguard app running at {address}")
    print(f"Data: {Path(args.store).resolve()}")
    note = paths.unused_checkout_store(args.store)
    if note:
        print(note)
    if not app.auth_username and _is_loopback(args.host):
        print("No sign-in: anyone using this computer can open the dashboard. "
              "Set TERNGUARD_APP_USERNAME and TERNGUARD_APP_PASSWORD to require one.")
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser and _is_loopback(args.host):
        threading.Thread(target=_open_browser, args=(address,), daemon=True).start()
    serving.serve(server, "ternguard app")


if __name__ == "__main__":
    main()
