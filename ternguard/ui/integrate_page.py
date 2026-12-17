"""Integrate: how a product connects to the moderation API, and the connection check.

A plain load probes nothing. ``GET /integrate?check=1`` asks the first allow-listed endpoint for its health,
then, only when this dashboard holds a client key, asks ``/v1/scope`` whether that key is accepted. The target
comes from server configuration, never from the request, and no key value reaches the view or the answer.
"""

from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from .. import paths
from ..api.service import POLICY_SETS
from ..api.client import OK, TernGuardClient, TransportResponse
from .brand import guide_url
from .conversation_view import CATEGORY_OVERVIEW

SCREEN = "integrate"
CHECK_HREF = "/integrate?check=1"
KEY_SETTING = "TERNGUARD_API_KEY"
PORT_SETTING = "TERNGUARD_API_PORT"
DEFAULT_PORT = 8767  # the API launcher's default
HEALTH_TIMEOUT = 1.0
SCOPE_TIMEOUT = 2.0
_MAX_BODY = 65_536

API_GUIDE = "docs/api-contract.md"
INTEGRATION_GUIDE = "docs/integration-guide.md"
DEPLOYMENT_GUIDE = "docs/deployment-guide.md"
EXAMPLE = "examples/moderate_http.py"

_SET_LABELS = {"grades_3_5": "Grades 3-5", "grades_6_8": "Grades 6-8", "grades_9_12": "Grades 9-12"}
_COMPONENTS = (("l1_user", "Message check, user"), ("l1_reply", "Message check, reply"),
               ("l2", "Conversation tracking"))


def request_address(environ: Mapping[str, str]) -> str:
    """Where a developer on the API's host sends the first request: loopback, on the launcher's port."""
    try:
        port = int(environ.get(PORT_SETTING, "") or DEFAULT_PORT)
    except ValueError:
        port = DEFAULT_PORT
    if not 0 < port < 65536:
        port = DEFAULT_PORT
    return f"http://127.0.0.1:{port}"


def _is_loopback(address: str) -> bool:
    host = urlparse(address).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _policy_items(policies: Any) -> list[dict[str, Any]]:
    if not isinstance(policies, Mapping):
        return []
    items = []
    for name in sorted(policies):
        components = policies[name] if isinstance(policies[name], Mapping) else {}
        items.append({
            "id": str(name),
            "label": _SET_LABELS.get(str(name), str(name)),
            "components": [{"id": key, "label": label, "policy": str(components.get(key) or "")}
                           for key, label in _COMPONENTS],
        })
    return items


def bundled_policies() -> dict[str, Any]:
    sets = {name: {"l1_user": s.l1_user, "l1_reply": s.l1_reply, "l2": s.l2} for name, s in POLICY_SETS.items()}
    return {
        "source": "bundled",
        "note": "The policy sets bundled with this version of ternguard. Check the connection to see the sets and "
                "versions the running moderation API has loaded.",
        "items": _policy_items(sets),
    }


def _link(label: str, href: str) -> dict[str, str]:
    return {"label": label, "href": href}


def quick_start(local_address: str) -> dict[str, Any]:
    """A checkout has the Make targets; an installed copy has only the ``ternguard`` command."""
    if paths.checkout_root() is not None:
        return {"installed": False, "start": "make moderation-api", "verify": "make moderation-check"}
    return {"installed": True, "start": "ternguard api", "verify": f"curl {local_address}/v1/health"}


def integrate_view(*, endpoint: str, environ: Mapping[str, str]) -> dict[str, Any]:
    probe = endpoint.rstrip("/")
    local_address = probe if _is_loopback(probe) else request_address(environ)
    return {
        "title": "Integrate",
        "explainer": "Connect your backend to the ternguard moderation API to check each exchange before delivery.",
        "quick_start": quick_start(local_address),
        "connection": {
            "check_href": CHECK_HREF,
            "probe_address": probe,
            "local_address": local_address,
            "key": {
                "setting": KEY_SETTING,
                "configured": bool(environ.get(KEY_SETTING)),
            },
        },
        "policies": bundled_policies(),
        "links": {
            "setup": _link("Installation and Windows setup", guide_url(f"{INTEGRATION_GUIDE}#local-setup")),
            "integration": _link("Integration guide", guide_url(INTEGRATION_GUIDE)),
            "api": _link("API reference", guide_url(API_GUIDE)),
            "example": _link("Python example", guide_url(EXAMPLE)),
            "errors": _link("API errors and troubleshooting",
                            guide_url(f"{INTEGRATION_GUIDE}#errors-and-the-failure-policy")),
            "deployment": _link("Docker and deployment guide", guide_url(DEPLOYMENT_GUIDE)),
            "policies": _link("Configure policies", guide_url(f"{INTEGRATION_GUIDE}#policies")),
            "categories": _link("What ternguard checks", guide_url(CATEGORY_OVERVIEW)),
        },
    }


# The check answer: a state code with fixed words. Never exception text, never a key.
STATES = {
    "not_reachable": ("Not reachable",
                      "No ternguard moderation API answered at this address. Check the address or start the API "
                      "from Quick start, then check again."),
    "not_ready": ("Running, not ready",
                  "The moderation API answered but is not ready: a policy set did not load. Its log names it."),
    "no_key": ("Running, no client key",
               f"The moderation API is ready. This dashboard has no client key ({KEY_SETTING}), so it cannot "
               "confirm that a key is accepted."),
    "key_rejected": ("Running, key rejected",
                     "The moderation API is ready but did not accept this dashboard's client key. Use a key listed "
                     "in the API's TERNGUARD_API_KEYS."),
    "key_accepted": ("Connected",
                     "The moderation API is ready and accepted this dashboard's client key."),
    "check_incomplete": ("Running, key not checked",
                         "The moderation API is ready, but the key check did not complete. Try again."),
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _opener() -> urllib.request.OpenerDirector:
    # No proxy and no redirect: the request goes to the configured address and nowhere else.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _health(url: str, timeout: float) -> tuple[int, Any]:
    request = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with _opener().open(request, timeout=timeout) as response:
            return response.status, json.loads(response.read(_MAX_BODY) or b"null")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read(_MAX_BODY) or b"null")
        except (OSError, ValueError):
            return exc.code, None
        finally:
            exc.close()
    except (OSError, ValueError):
        return 0, None


def _transport(method: str, url: str, headers: Mapping[str, str], body: Optional[bytes],
               timeout: float) -> TransportResponse:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with _opener().open(request, timeout=timeout) as response:
            return TransportResponse(response.status, dict(response.headers.items()), response.read(_MAX_BODY))
    except urllib.error.HTTPError as exc:
        try:
            return TransportResponse(exc.code, dict(exc.headers.items()), exc.read(_MAX_BODY))
        finally:
            exc.close()


def _answer(state: str, address: str, health: Optional[Mapping[str, Any]], configured: bool) -> dict[str, Any]:
    label, detail = STATES[state]
    versions = health.get("versions") if health else None
    api_version = versions.get("api") if isinstance(versions, Mapping) else None
    return {
        "state": state,
        "label": label,
        "detail": detail,
        "address": address,
        "api_version": api_version if isinstance(api_version, str) else None,
        "policies": {
            "source": "api",
            "note": "The policy sets the running moderation API reports in its health answer.",
            "items": _policy_items(health.get("policies")),
        } if health else None,
        "key": {"setting": KEY_SETTING, "configured": configured},
    }


def connection_check(endpoint: str, environ: Mapping[str, str], *,
                     health: Optional[Callable[[str, float], tuple[int, Any]]] = None,
                     transport: Optional[Callable[..., TransportResponse]] = None) -> dict[str, Any]:
    address = endpoint.rstrip("/")
    configured = bool(environ.get(KEY_SETTING))
    status, body = (health or _health)(f"{address}/v1/health", HEALTH_TIMEOUT)
    if status not in (200, 503) or not isinstance(body, dict) or body.get("status") not in ("ok", "not_ready"):
        return _answer("not_reachable", address, None, configured)
    if status != 200 or body["status"] != "ok":
        return _answer("not_ready", address, body, configured)
    client = TernGuardClient(address, api_key_env=KEY_SETTING, environ=environ, timeout_s=SCOPE_TIMEOUT,
                             transport=transport or _transport)
    if not client.has_credentials():
        return _answer("no_key", address, body, configured)
    outcome = client.scope()
    if outcome.kind == OK:
        state = "key_accepted"
    elif outcome.http_status in (401, 403):
        state = "key_rejected"
    else:
        state = "check_incomplete"  # a timeout or an older server is not a rejected key
    return _answer(state, address, body, configured)


__all__ = ["CHECK_HREF", "SCREEN", "STATES", "bundled_policies", "connection_check", "integrate_view",
           "request_address"]
