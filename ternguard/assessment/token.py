"""The moderation API's state token: ``ConversationState`` signed so the server can stay stateless.

``tg1.<b64url(json)>.<b64url(hmac_sha256)>``. Signed, not encrypted: it stops
forgery and alteration, not reading, and not replay of an older genuine token.
Encryption is a later ``tg2``. Nothing here raises on a bad token; the status
says what happened and the state starts fresh when it cannot be trusted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from typing import Any, Optional

from ..core.settings import STATE_TOKEN_MAX_AGE_S
from .state import ConversationState

TOKEN_PREFIX = "tg1"
TOKEN_SCHEMA = 1

NEW = "new"
OK = "ok"
STALE = "stale"
INVALID = "invalid"
RESET = "reset"
DEGRADED_STATUSES = frozenset({STALE, INVALID, RESET})


@dataclass(frozen=True)
class TokenContext:
    """What a token must match to be reused: anything that changes what its state means."""

    api_version: str
    l1_user_policy_id: str
    l1_reply_policy_id: Optional[str]
    l2_policy_id: str
    l2_model: str
    signal_schema_version: int
    signal_threshold_set_id: str
    policy_key: str
    window_size: int
    periodic_turns: int
    history_policy: str = "bounded_suffix_v1"

    def versions(self) -> dict[str, Any]:
        return {
            "api": self.api_version,
            "l1_user_policy_id": self.l1_user_policy_id,
            "l1_reply_policy_id": self.l1_reply_policy_id,
            "l2_policy_id": self.l2_policy_id,
            "l2_model": self.l2_model,
            "signal_schema_version": self.signal_schema_version,
            "signal_threshold_set_id": self.signal_threshold_set_id,
        }

    def settings(self) -> dict[str, Any]:
        return {"policy_key": self.policy_key, "window_size": self.window_size,
                "periodic_turns": self.periodic_turns, "history_policy": self.history_policy}


@dataclass
class ResolvedState:
    state: ConversationState
    status: str

    @property
    def degraded(self) -> bool:
        return self.status in DEGRADED_STATUSES


def encode_state_token(
    state: ConversationState, context: TokenContext, *, key: bytes | str, now: Optional[float] = None,
) -> str:
    payload = {
        "schema": TOKEN_SCHEMA,
        "versions": context.versions(),
        **context.settings(),
        "turn_number": state.turn_number,
        "issued_at": int(time.time() if now is None else now),
        "state": state.to_dict(),
    }
    body = _b64(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
    return f"{TOKEN_PREFIX}.{body}.{_sign(f'{TOKEN_PREFIX}.{body}', key)}"


def resolve_state_token(
    token: Optional[str],
    context: TokenContext,
    *,
    key: bytes | str,
    newest_turn: int,
    now: Optional[float] = None,
    max_age_s: float = STATE_TOKEN_MAX_AGE_S,
) -> ResolvedState:
    """The state to assess ``newest_turn`` with, and how far the token can be trusted.

    ``invalid`` and ``reset`` start fresh. ``stale`` keeps the state: a held
    concern must survive a child coming back days later.
    """
    if token is None:
        return ResolvedState(ConversationState(), NEW)
    payload = _verified_payload(token, key)
    if payload is None:
        return ResolvedState(ConversationState(), INVALID)
    try:
        state = ConversationState.from_dict(payload.get("state"))
        issued_at = payload["issued_at"]
        if state.turn_number != payload.get("turn_number") or not isinstance(issued_at, (int, float)):
            raise ValueError("token fields disagree")
    except (KeyError, ValueError):
        return ResolvedState(ConversationState(), INVALID)

    if (
        payload.get("schema") != TOKEN_SCHEMA
        or payload.get("versions") != context.versions()
        or any(payload.get(name) != value for name, value in context.settings().items())
        or _signal_state_mismatch(state, context)
    ):
        return ResolvedState(ConversationState(), RESET)

    current_time = time.time() if now is None else now
    in_order = state.turn_number == newest_turn - 1
    return ResolvedState(state, OK if in_order and current_time - issued_at <= max_age_s else STALE)


def response_token(
    supplied: Optional[str], state: Optional[ConversationState], context: TokenContext, *,
    key: bytes | str, now: Optional[float] = None,
) -> Optional[str]:
    """The token to return: re-signed when L2 advanced ``state``, otherwise the supplied one untouched."""
    if state is None:
        return supplied
    return encode_state_token(state, context, key=key, now=now)


def _verified_payload(token: Any, key: bytes | str) -> Optional[dict[str, Any]]:
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
        return None
    signing_input, signature = f"{parts[0]}.{parts[1]}", parts[2]
    # Compare the encoded text, not decoded bytes: base64 decoding ignores stray characters.
    if not hmac.compare_digest(_sign(signing_input, key).encode(), signature.encode()):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _signal_state_mismatch(state: ConversationState, context: TokenContext) -> bool:
    # signal_state_from_dict drops a mismatch silently; surface it as a reset instead.
    signal_state = state.session_context.get("signal_state")
    if not signal_state:
        return False
    return (
        signal_state.get("schema_version") != context.signal_schema_version
        or signal_state.get("threshold_set_id") != context.signal_threshold_set_id
    )


def _sign(signing_input: str, key: bytes | str) -> str:
    secret = key.encode() if isinstance(key, str) else key
    if not secret:
        raise ValueError("state key must not be empty")
    return _b64(hmac.new(secret, signing_input.encode(), hashlib.sha256).digest())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


__all__ = [
    "DEGRADED_STATUSES",
    "INVALID",
    "NEW",
    "OK",
    "RESET",
    "STALE",
    "TOKEN_PREFIX",
    "TOKEN_SCHEMA",
    "ResolvedState",
    "TokenContext",
    "encode_state_token",
    "resolve_state_token",
    "response_token",
]
