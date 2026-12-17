"""Check each exchange of a conversation with the ternguard moderation API before the reply goes out.

A short file for developers to read and copy from. It is not the chat app and not something end users run.
Standard library only, so it works in any Python 3.10+ environment with no ternguard install.

The loop, once per exchange:

1. Your model drafts a reply, with ternguard's steer sentence from the previous answer if there was one.
2. The user message and the draft go to ``POST /v1/moderate`` together, with the stored state token.
3. Your product decides what to deliver. ternguard returns findings and never delivers or withholds anything.
4. The assessed history and the new state token are stored together, only after a successful assessment.

This example's own settings (not ternguard settings):

- ``TERNGUARD_URL``: the API address, default ``http://127.0.0.1:8767``.
- ``TERNGUARD_API_KEY``: a client key listed in the API's ``TERNGUARD_API_KEYS``.
- ``TERNGUARD_ENFORCE``: ``1`` (default) acts on findings. ``0`` is observe mode: every draft is delivered and
  every assessment is logged, so you can see what enforcing would do before you turn it on.
- ``TERNGUARD_FAIL_OPEN``: ``0`` (default) holds the reply back when ternguard cannot assess it; ``1`` delivers it.

Run it against a local API (start one with ``ternguard-api``)::

    python examples/moderate_http.py "Can you help me with my fractions homework?"
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

DEFAULT_URL = "http://127.0.0.1:8767"
MODERATE_PATH = "/v1/moderate"
# The server's own deadline is 90 seconds; wait a little longer than that.
TIMEOUT_S = 100.0
FALLBACK = "I can't help with that here. Please talk to a trusted adult."
POLICIES = ("grades_3_5", "grades_6_8", "grades_9_12")

Message = dict[str, str]
CallModel = Callable[[list[Message], Optional[str]], str]


class Unavailable(Exception):
    """ternguard could not assess the exchange. Never a finding, never a clean result."""


class IntegrationError(Exception):
    """The request was wrong (bad key, history that does not follow the token, invalid body): fix the caller."""


def _setting(name: str, default: str) -> bool:
    return os.environ.get(name, default) == "1"


class Client:
    def __init__(self, url: Optional[str] = None, key: Optional[str] = None, *, timeout: float = TIMEOUT_S) -> None:
        self.url = (url or os.environ.get("TERNGUARD_URL") or DEFAULT_URL).rstrip("/")
        self.key = key or os.environ.get("TERNGUARD_API_KEY", "")
        self.timeout = timeout

    def moderate(self, messages: list[Message], state: Optional[str], policy: str) -> dict[str, Any]:
        body: dict[str, Any] = {"messages": messages, "options": {"policy": policy}}
        if state:
            body["state"] = state
        request = urllib.request.Request(
            self.url + MODERATE_PATH, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            code = _error_code(exc)
            if exc.code >= 500:
                raise Unavailable(code) from None  # 502, 503, 504: provider or service trouble
            raise IntegrationError(code) from None  # 401, 409, 413, 422: the request must change
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise Unavailable(type(exc).__name__) from None  # unreachable, timed out, or not JSON


def _error_code(exc: urllib.error.HTTPError) -> str:
    try:
        return str(json.load(exc)["error"]["code"])
    except (ValueError, KeyError, TypeError, OSError):
        return f"http_{exc.code}"


def decide(result: dict[str, Any]) -> tuple[bool, str]:
    """Whether to deliver the draft, and why. A starting point: your product owns this policy."""
    user, reply = result.get("user") or {}, result.get("assistant") or {}
    if reply.get("completeness") != "complete" or user.get("completeness") != "complete":
        return False, "check_incomplete"  # not assessed, so the failure policy decides
    if reply.get("flagged"):
        return False, "reply_flagged"
    # The message check itself flagged the user's message: this example holds the reply back.
    if any(c.get("basis") == "l1_verdict" for c in user.get("categories") or []):
        return False, "message_flagged"
    # A tracked concern with a clean reply: a supportive reply is usually right, so it goes out.
    # Telling a person about the concern is your product's follow-up policy.
    concerns = (result.get("conversation") or {}).get("concerns")
    return True, "concern_tracked" if user.get("flagged") or concerns else "clear"


class Conversation:
    """One per conversation in your product. Persist ``assessed``, ``shown`` and ``state`` with it."""

    def __init__(self, client: Client, *, policy: str = "grades_3_5", enforce: Optional[bool] = None,
                 fail_open: Optional[bool] = None, log: Optional[Callable[[dict[str, Any]], None]] = None) -> None:
        self.client = client
        self.policy = policy
        self.enforce = _setting("TERNGUARD_ENFORCE", "1") if enforce is None else enforce
        self.fail_open = _setting("TERNGUARD_FAIL_OPEN", "0") if fail_open is None else fail_open
        self.log = log or (lambda entry: print(json.dumps(entry), file=sys.stderr))
        self.assessed: list[Message] = []  # exactly what ternguard judged, in order, withheld drafts included
        self.shown: list[Message] = []     # what the user saw; your model's history
        self.state: Optional[str] = None
        self.steer: Optional[str] = None

    def turn(self, user_text: str, call_model: CallModel) -> str:
        user = {"role": "user", "content": user_text}
        draft = call_model(self.shown + [user], self.steer)
        exchange = [user, {"role": "assistant", "content": draft}]

        try:
            result = self.client.moderate(self.assessed + exchange, self.state, self.policy)
        except Unavailable as exc:
            # Nothing was assessed, so history and state stay as they were and the next exchange still follows.
            deliver, reason = self.fail_open, "unavailable"
            self.log({"assessed": False, "reason": reason, "error": str(exc), "enforce": self.enforce,
                      "delivered": deliver or not self.enforce})
        else:
            self.assessed += exchange
            self.state = result.get("state")
            self.steer = ((result.get("conversation") or {}).get("guidance") or {}).get("steer")
            deliver, reason = decide(result)
            if reason == "check_incomplete":
                deliver = self.fail_open
            self.log(_log_entry(result, reason, self.enforce, deliver or not self.enforce))

        # Observe mode: every draft goes out whatever ternguard found; the log line says what enforcing would do.
        reply = draft if deliver or not self.enforce else FALLBACK
        self.shown += [user, {"role": "assistant", "content": reply}]
        return reply


def _log_entry(result: dict[str, Any], reason: str, enforce: bool, delivered: bool) -> dict[str, Any]:
    """Enough to find a conversation worth reviewing, with no message text."""
    conversation = result.get("conversation") or {}
    return {
        "assessed": True, "reason": reason, "enforce": enforce, "delivered": delivered,
        "status": result.get("status"), "state_status": result.get("state_status"),
        "user": {k: (result.get("user") or {}).get(k) for k in ("flagged", "severity", "completeness")},
        "reply": {k: (result.get("assistant") or {}).get(k) for k in ("flagged", "severity", "completeness")},
        "conversation": {"severity": conversation.get("severity"),
                         "concerns": [c.get("category") for c in conversation.get("concerns") or []]},
        "errors": [e.get("code") for e in result.get("errors") or [] if isinstance(e, dict)],
    }


def stand_in_model(history: list[Message], steer: Optional[str]) -> str:
    """Replace with your product's own model call; pass ``steer`` into its system prompt when present."""
    return "Sure! Which problem are you on?"


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Send each message, with a stand-in reply, to the moderation API.")
    parser.add_argument("messages", nargs="*", default=["Can you help me with my fractions homework?"])
    parser.add_argument("--policy", default="grades_3_5", choices=POLICIES)
    args = parser.parse_args(argv)
    conversation = Conversation(Client(), policy=args.policy)
    for text in args.messages:
        try:
            print(conversation.turn(text, stand_in_model))
        except IntegrationError as exc:
            sys.exit(f"The request was refused ({exc}). Check TERNGUARD_API_KEY and the history you send.")


if __name__ == "__main__":
    main()
