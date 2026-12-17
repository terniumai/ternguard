"""Scoped v2 routes; credentials establish authority, references establish order."""

from __future__ import annotations

import hmac
from urllib.parse import unquote, urlparse

from .store import error


class Credentials:
    def __init__(self, entries):
        if not entries or any(not isinstance(key, str) or not key for key in entries):
            raise ValueError("managed credentials are required")
        self._entries = [(key.encode(), principal) for key, principal in entries.items()]

    def authenticate(self, authorization):
        scheme, separator, supplied = authorization.partition(" ")
        if scheme.lower() != "bearer" or not separator or not supplied.strip():
            return None
        supplied = supplied.strip().encode()
        principal = None
        for key, candidate in self._entries:
            if hmac.compare_digest(key, supplied):
                principal = candidate
        return principal


async def dispatch(service, principal, method, path, body, key):
    """Return HTTP status and a content-safe response; raise ApiError on failure."""
    parts = [unquote(p) for p in urlparse(path).path.strip("/").split("/")]
    if not parts or parts[0] != "v2":
        raise error(404, "not_found")
    if parts == ["v2", "health"] and method == "GET":
        principal.require("read")
        result = service.health()
        return (200 if result["status"] == "ok" else 503), result
    if parts == ["v2", "moderate"] and method == "POST":
        return 200, await service.advisory(principal, body)
    if parts == ["v2", "conversations"] and method == "POST":
        return 201, service.create(principal, body, key)
    if len(parts) < 3 or parts[1] != "conversations" or any(p in ("", ".", "..") or "/" in p for p in parts):
        raise error(404, "not_found")
    cid = parts[2]
    if len(parts) == 3 and method == "DELETE":
        return 200, service.delete(principal, cid)
    if len(parts) == 4:
        if parts[3] == "state" and method == "GET":
            return 200, service.state(principal, cid)
        if parts[3] == "moderate" and method == "POST":
            result = await service.moderate(principal, cid, body, key)
            return (202 if result["status"] == "pending" else 200), result
        if parts[3] == "revoke" and method == "POST":
            return 200, service.revoke(principal, cid)
    if len(parts) == 5 and parts[3] == "operations" and method == "GET":
        result = service.operation(principal, cid, parts[4])
        return (202 if result["status"] == "pending" else 200), result
    if len(parts) == 6 and parts[3] == "operations" and parts[5] == "retry" and method == "POST":
        if body is not None and (not isinstance(body, dict) or set(body) - {"allow_uncertain"}):
            raise error(422, "invalid_request")
        result = await service.retry(principal, cid, parts[4], key,
                                     allow_uncertain=(body or {}).get("allow_uncertain", False))
        return (202 if result["status"] == "pending" else 200), result
    raise error(404, "not_found")
