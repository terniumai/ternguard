"""Start-up and shutdown shared by the dashboard, live chat and moderation API servers."""

from __future__ import annotations

import errno
import ipaddress
import signal
import socket
import socketserver
import sys
import time
from http.server import BaseHTTPRequestHandler
from typing import Any, Callable, Iterable, Optional

ALLOWED_HOSTS_ENV = "TERNGUARD_ALLOWED_HOSTS"
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
# SO_REUSEADDR on Windows lets a second server bind a port that is already in use.
REUSE_ADDRESS = sys.platform != "win32"
_IN_USE = {errno.EADDRINUSE, 10048}  # 10048: WSAEADDRINUSE
HOST_REFUSED = ("This address is not one the server answers to. Open it as 127.0.0.1 or localhost, "
                "or add the name with --allowed-host or TERNGUARD_ALLOWED_HOSTS.")


def _discard_unread_body(connection: socket.socket, limit: int = 1_048_576, seconds: float = 1.0) -> None:
    """Read what a refused request is still sending before the connection closes.

    Closing with the body unread resets the connection, and on Windows the client then loses the refusal it had
    not read yet. A body over ``limit`` is still cut off.
    """
    deadline = time.monotonic() + seconds
    try:
        connection.shutdown(socket.SHUT_WR)
        while limit > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            connection.settimeout(remaining)
            block = connection.recv(min(65536, limit))
            if not block:
                break
            limit -= len(block)
    except OSError:
        pass


class RequestHandler(BaseHTTPRequestHandler):
    """Keep an early rejection readable when the client is still sending."""

    _body_read = False

    def read_body(self, length: int) -> bytes:
        body = self.rfile.read(length) if length else b""
        self._body_read = True
        return body

    def finish(self) -> None:
        super().finish()
        headers = getattr(self, "headers", {})
        if not self._body_read and headers.get("Content-Length", "0") != "0":
            _discard_unread_body(self.connection)


def safe_console() -> None:
    """Escape what the console cannot encode instead of crashing on it.

    On Windows a piped stdout (Git Bash, IDEs, log files) uses the ANSI code page, which lacks many folder names.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="backslashreplace")
            except (ValueError, OSError):
                pass


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False  # a name or the empty wildcard: assume other machines can reach it


def url(host: str, port: int) -> str:
    shown = "127.0.0.1" if host in ("", "0.0.0.0") else host
    return f"http://[{shown}]:{port}" if ":" in shown else f"http://{shown}:{port}"


def configured_hosts(flags: Iterable[str], environ_value: str = "") -> list[str]:
    names = [*flags, *environ_value.split(",")]
    return [name.strip().lower() for name in names if name and name.strip()]


def allowed_hosts(bind_host: str, extra: Iterable[str] = ()) -> Optional[frozenset[str]]:
    """Host names a request may carry, or None to accept any.

    A loopback bind always checks, against DNS rebinding. A network bind checks only when names
    are configured, so a reverse proxy in front of it keeps working.
    """
    names = frozenset(name.lower() for name in extra)
    if is_loopback(bind_host):
        return LOOPBACK_NAMES | {bind_host.lower()} | names
    return names or None


def host_allowed(header: Optional[str], allowed: Optional[frozenset[str]]) -> bool:
    if allowed is None:
        return True
    host = (header or "").strip().lower()
    if host.startswith("["):
        host, closed, _port = host[1:].partition("]")
        if not closed:
            return False
    elif host.count(":") == 1:
        host = host.partition(":")[0]
    return bool(host) and host in allowed


def bind_without_name_lookup(server: Any) -> None:
    """``HTTPServer.server_bind`` minus its reverse DNS lookup of the address, which can stall start-up for 30 s."""
    socketserver.TCPServer.server_bind(server)
    server.server_name, server.server_port = str(server.server_address[0]), server.server_address[1]


def bind(server_class: Callable[..., Any], host: str, port: int, handler: Any, name: str) -> Any:
    """Bind the server, or exit with one line explaining why it could not."""
    try:
        return server_class((host, port), handler)
    except OSError as exc:
        if exc.errno in _IN_USE or getattr(exc, "winerror", None) in _IN_USE:
            sys.exit(f"Port {port} is already in use. If {name} is already running, open {url(host, port)}; "
                     f"otherwise start it on another port with --port.")
        sys.exit(f"{name} could not listen on {host}:{port}: {exc.strerror or exc}")


def _stop_on_signal(_signum: int, _frame: Any) -> None:
    raise KeyboardInterrupt


def serve(server: Any, name: str, on_stop: Optional[Callable[[], None]] = None) -> None:
    """Serve until Ctrl+C or a termination signal, then close the socket."""
    previous = {}
    for signame in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, signame):
            number = getattr(signal, signame)
            try:
                previous[number] = signal.signal(number, _stop_on_signal)
            except ValueError:
                pass  # not the main thread
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(f"\nStopping {name}.")
    finally:
        try:
            if on_stop is not None:
                on_stop()
        finally:
            server.server_close()
            for number, handler in previous.items():
                signal.signal(number, handler)


__all__ = [
    "ALLOWED_HOSTS_ENV",
    "HOST_REFUSED",
    "LOOPBACK_NAMES",
    "REUSE_ADDRESS",
    "RequestHandler",
    "allowed_hosts",
    "bind",
    "bind_without_name_lookup",
    "configured_hosts",
    "host_allowed",
    "is_loopback",
    "safe_console",
    "serve",
    "url",
]
