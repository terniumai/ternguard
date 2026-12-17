"""Launch the operator app, starting the moderation API first when it is not already running.

A healthy API on the target port is reused and never stopped. An API started here
is stopped when the app exits, and gets temporary in-memory keys for any of
TERNGUARD_STATE_KEY / TERNGUARD_API_KEYS left unset. Unrecognised arguments pass
through to the app.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence
from urllib.parse import urlparse
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ternguard._dotenv import load_dotenv  # noqa: E402
from ternguard.api.server import DEFAULT_PORT, HEALTH_PATH  # noqa: E402

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
READY_TIMEOUT_S = 30.0
POLL_INTERVAL_S = 0.25
STOP_GRACE_S = 5.0
_NO_PROXY = build_opener(ProxyHandler({}))  # loopback must never go through a corporate proxy


class LaunchError(Exception):
    """The API could not be made available; the message is shown to the operator as-is."""


def resolve_endpoint(environ: Mapping[str, str]) -> str:
    """The API base URL the app will use: TERNGUARD_URL when set, else the local API port."""
    configured = environ.get("TERNGUARD_URL", "").strip()
    if configured:
        return configured.rstrip("/")
    raw = environ.get("TERNGUARD_API_PORT", "").strip() or str(DEFAULT_PORT)
    try:
        port = int(raw)
    except ValueError:
        raise LaunchError(f"TERNGUARD_API_PORT must be a port number, got {raw!r}.") from None
    return f"http://127.0.0.1:{port}"


def loopback_port(endpoint: str) -> Optional[int]:
    """Port when the endpoint is a local plain-HTTP API this tool may start; None for anything else."""
    parsed = urlparse(endpoint)
    try:
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme == "http" and parsed.hostname in LOOPBACK_HOSTS and port:
        return port
    return None


def _first_key(environ: Mapping[str, str], name: str) -> str:
    return next((key.strip() for key in environ.get(name, "").split(",") if key.strip()), "")


def ui_overrides(environ: Mapping[str, str], endpoint: str, *, managed: bool) -> dict[str, str]:
    """Settings the app needs to reach the API, only where the operator left them blank."""
    overrides: dict[str, str] = {}
    if not environ.get("TERNGUARD_URL", "").strip():
        overrides["TERNGUARD_URL"] = endpoint
    # A local key is only ever offered to the local API.
    if managed and not environ.get("TERNGUARD_API_KEY", "").strip():
        key = _first_key(environ, "TERNGUARD_DIAGNOSTIC_API_KEYS") or _first_key(environ, "TERNGUARD_API_KEYS")
        if key:
            overrides["TERNGUARD_API_KEY"] = key
    return overrides


def temporary_api_secrets(environ: Mapping[str, str]) -> dict[str, str]:
    """Throwaway credentials for an API started here, for only what the operator left blank.

    Held in memory for this launch, never written or printed. Provider keys are not generated.
    """
    generated: dict[str, str] = {}
    if not environ.get("TERNGUARD_STATE_KEY", "").strip():
        generated["TERNGUARD_STATE_KEY"] = secrets.token_urlsafe(32)
    if not _first_key(environ, "TERNGUARD_API_KEYS"):
        key = secrets.token_urlsafe(24)
        generated["TERNGUARD_API_KEYS"] = key
        # The Integrate page's check may ask for diagnostics; honour an operator-set list.
        if not _first_key(environ, "TERNGUARD_DIAGNOSTIC_API_KEYS"):
            generated["TERNGUARD_DIAGNOSTIC_API_KEYS"] = key
    return generated


def is_healthy(endpoint: str, timeout: float = 1.0) -> bool:
    try:
        with _NO_PROXY.open(f"{endpoint}{HEALTH_PATH}", timeout=timeout) as response:
            body = json.load(response)
    except (OSError, ValueError):  # HTTP 503 raises HTTPError, an OSError
        return False
    return isinstance(body, dict) and body.get("status") == "ok"


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def api_command(port: int) -> list[str]:
    return [sys.executable, str(ROOT / "tools" / "run_moderation_api.py"), "--host", "127.0.0.1", "--port", str(port)]


def start_api(
    port: int, extra_env: Optional[Mapping[str, str]] = None, *, command: Optional[Sequence[str]] = None
) -> subprocess.Popen:
    return subprocess.Popen(list(command or api_command(port)), env={**os.environ, **(extra_env or {})})


def wait_ready(
    proc: subprocess.Popen,
    endpoint: str,
    *,
    timeout: float,
    probe: Callable[[str], bool] = is_healthy,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    deadline = clock() + timeout
    while True:
        code = proc.poll()
        if code is not None:
            raise LaunchError(f"moderation API exited with code {code} before it became healthy (output above).")
        if probe(endpoint):
            return
        if clock() >= deadline:
            raise LaunchError(f"moderation API at {endpoint} was not healthy after {timeout:g}s.")
        sleep(POLL_INTERVAL_S)


def stop_api(proc: subprocess.Popen, grace: float = STOP_GRACE_S) -> None:
    """Stop a child this process started. Never called for an API it merely reused."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def install_signal_handlers() -> None:
    """Turn SIGTERM/SIGHUP into SystemExit so the cleanup in main() still runs."""

    def _exit(signum: int, _frame: object) -> None:
        sys.exit(128 + signum)

    for name in ("SIGTERM", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is not None:
            signal.signal(signum, _exit)


def _run_ui(args: Sequence[str], overrides: Mapping[str, str]) -> int:
    os.environ.update(overrides)
    from ternguard.app import main as app_main

    sys.argv = [str(ROOT / "tools" / "run_app.py"), *args]
    app_main()
    return 0


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    environ: Optional[Mapping[str, str]] = None,
    probe: Callable[[str], bool] = is_healthy,
    port_open: Callable[[int], bool] = port_open,
    spawn: Callable[[int, Mapping[str, str]], subprocess.Popen] = start_api,
    run_ui: Callable[[Sequence[str], Mapping[str, str]], int] = _run_ui,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--api-timeout", type=float, default=READY_TIMEOUT_S, help="Seconds to wait for a started API to be healthy."
    )
    args, ui_args = parser.parse_known_args(argv)

    if environ is None:
        load_dotenv(".env")
        environ = os.environ

    api: Optional[subprocess.Popen] = None
    try:
        endpoint = resolve_endpoint(environ)
        port = loopback_port(endpoint)
        overrides = ui_overrides(environ, endpoint, managed=port is not None)
        if port is None:
            print(f"Using moderation API at {endpoint} (not a local endpoint; not started or stopped here).", flush=True)
        elif probe(endpoint):
            print(f"Moderation API already running at {endpoint}; reusing it.", flush=True)
        elif port_open(port):
            raise LaunchError(
                f"port {port} is in use, but {endpoint}{HEALTH_PATH} is not a healthy ternguard API. "
                "Stop that process or set TERNGUARD_API_PORT to a free port."
            )
        else:
            generated = temporary_api_secrets(environ)
            if generated:
                names = ", ".join(name for name in generated if name != "TERNGUARD_DIAGNOSTIC_API_KEYS")
                print(f"{names} not set; using temporary keys for this run (not saved).", flush=True)
                overrides = ui_overrides({**environ, **generated}, endpoint, managed=True)
            print(f"Starting moderation API at {endpoint} ...", flush=True)
            api = spawn(port, generated)
            wait_ready(api, endpoint, timeout=args.api_timeout, probe=probe)
            print(f"Moderation API ready at {endpoint}.", flush=True)
        return run_ui(ui_args, overrides)
    except LaunchError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        print("To open the operator app without the API: make app-only", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if api is not None:
            stop_api(api)


if __name__ == "__main__":
    install_signal_handlers()
    sys.exit(main())
