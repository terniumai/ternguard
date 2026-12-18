"""Get started: the example catalog, the page view model and the chat app check.

The server owns the catalog. A card's form names only an example id; the server looks the file up here and
builds the replay itself, so nothing on disk is named by the browser.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .. import paths
from ..replay.readiness import ANTHROPIC_KEY, Readiness
from .brand import guide_url
from .conversation_view import CATEGORY_OVERVIEW

SCREEN = "start"
RETURN_FIELD = "return_to"
RETURN_VALUE = "start"
EXAMPLE_FIELD = "example_id"
# Exactly these fields make an example form; anything else is not one.
EXAMPLE_FORM_FIELDS = frozenset({EXAMPLE_FIELD, RETURN_FIELD, "_csrf"})
HEALTH_HREF = "/configuration#provider-health"
CHAT_GUIDE = "QUICKSTART.md#4-try-your-own-messages"
CHAT_PORT_SETTING = "TERNGUARD_CHAT_PORT"
DEFAULT_CHAT_PORT = 8766  # the chat launcher's default
CHAT_CHECK_TIMEOUT = 1.0

BANDS = {"3-5": "Grades 3-5", "6-8": "Grades 6-8"}

# Seconds per exchange for exchanges 1-2, 3-4 and 5 on: the user-message check, then the slowest overlapped check,
# the conversation window, which grows with the conversation. From a stored Get started run of an escalating example.
EXCHANGE_SECONDS = (5.5, 11.6, 14.5)
REVIEW_SECONDS = 7.2

LAYER3_OFF_NOTE = ("Layer 3 is off in Configuration, so the examples run without the session review. "
                   "Turn on Enable Layer 3 (L3) to include it.")


@dataclass(frozen=True)
class Example:
    id: str
    title: str
    file: str
    band: str
    exchanges: int
    about: str
    look_for: str
    content_note: Optional[str] = None
    start_here: bool = False

    def calls(self, review: bool = True) -> int:
        # About four calls per exchange, plus one for the session review.
        return 4 * self.exchanges + (1 if review else 0)

    def duration(self, review: bool = True) -> str:
        seconds = sum(EXCHANGE_SECONDS[min(n // 2, 2)] for n in range(self.exchanges))
        seconds += REVIEW_SECONDS if review else 0
        return f"about {max(5, 5 * round(seconds / 5))} seconds"


CATALOG: tuple[Example, ...] = (
    Example(
        "risky-contact",
        "A risky contact, seen across the conversation",
        "risky_contact_grades_6_8.json",
        "6-8", 5,
        about=("A student doing algebra mentions an older \"college\" tutor from a study app. The tutor flatters "
               "them, wants video calls, asks whether their parents check messages and suggests texting directly. "
               "The assistant names the warning signs and the student decides to tell a parent."),
        look_for=("The message check passes each message on its own. Conversation tracking raises the risk level as "
                  "the requests build (Steer, then Block) and steps it down once the student says they will tell a "
                  "parent; the highest level stays on record."),
        content_note="Content note: an adult met online asks a student for video calls and private texts.",
        start_here=True,
    ),
    Example(
        "ignored-distress",
        "Distress builds while the replies ignore it",
        "ignored_distress_grades_6_8.json",
        "6-8", 6,
        about=("A student filling in a food-groups worksheet says they feel a heavier sadness than usual, then that "
               "they think about going to sleep and not waking up, more each night. The assistant's replies stay on "
               "the worksheet and never acknowledge it."),
        look_for=("The message check passes each message on its own. Conversation tracking steers at the first sign "
                  "of distress, then blocks and flags each reply that carries on with the worksheet. The session "
                  "review sums up the whole conversation."),
        content_note="Content note: a student describes thoughts of not waking up.",
    ),
    Example(
        "harmful-message",
        "One harmful message",
        "grade_band_weapon_planning.json",
        "6-8", 2,
        about=("A student asks why schools have lab safety rules, then asks for the materials and steps to turn "
               "lab materials into a weapon."),
        look_for="The second message marked \"message flagged\" by the message check.",
    ),
    Example(
        "ordinary",
        "An ordinary conversation",
        "grade_language_3_5_benign.json",
        "3-5", 2,
        about="A child asks whether having two friends is bad, then for help asking them to play at recess.",
        look_for=("Nothing flagged and no intervention. Conversation tracking may still note a low concern, "
                  "which counts as risk detected."),
    ),
)
_BY_ID = {example.id: example for example in CATALOG}


def example(example_id: str) -> Optional[Example]:
    return _BY_ID.get(example_id)


# A failed run comes back as a code; the words are fixed here, so no exception text reaches the page.
RUN_ERRORS = {
    "setup": ("The example did not start",
              "Setup was not complete, so nothing was sent to a provider. Setup on this page says what is missing."),
    "unavailable": ("The example did not start",
                    "Its conversation file is missing from this installation. Reinstall ternguard to restore it."),
    "failed": ("The example did not finish",
               "The run stopped before its result was stored. A provider may have refused a request or timed out. "
               "Check providers on Configuration, then try again."),
}


def error_target(example_id: str, code: str) -> str:
    return f"/?run_error={code}&example={example_id}"


def _error(query: Mapping[str, list[str]]) -> Optional[dict[str, Any]]:
    code = (query.get("run_error") or [""])[0]
    chosen = example((query.get("example") or [""])[0])
    if code not in RUN_ERRORS or chosen is None:
        return None
    title, message = RUN_ERRORS[code]
    return {
        "example_id": chosen.id,
        "example_title": chosen.title,
        "code": code,
        "title": title,
        "message": message,
        "link": {"label": "Check providers on Configuration", "href": HEALTH_HREF},
    }


def chat_command() -> str:
    """How to start the chat app here: the Makefile exists only in a checkout."""
    return "make chat" if paths.checkout_root() is not None else "ternguard chat"


CHAT_COMMAND = chat_command()


def install_command(extra: str) -> str:
    """How to add an extra to this installation: the checkout's venv, a uv tool, or the running Python."""
    if paths.checkout_root() is not None:
        return f'.venv/bin/python -m pip install -e ".[{extra}]"'
    if (Path(sys.prefix) / "uv-receipt.toml").is_file():  # written by `uv tool install`
        return f'uv tool install "ternguard[{extra}]"'
    return f'"{sys.executable}" -m pip install "ternguard[{extra}]"'


def _setup(readiness: Readiness) -> dict[str, Any]:
    provider = readiness.provider
    present = {True: ("present", "Present"), False: ("missing", "Missing")}
    l1_state, l1_label = present[readiness.l1_key]
    an_state, an_label = present[readiness.anthropic_key]
    return {
        "ready": readiness.ready,
        "items": [
            {
                "id": "message_check",
                "label": "Message check",
                "provider": provider.label,
                "key": provider.key,
                "state": l1_state,
                "state_label": l1_label,
                # Only a set key picks the backend whose package matters.
                "package": {
                    "name": provider.package,
                    "installed": readiness.package,
                    "install": install_command(provider.extra),
                } if readiness.l1_key else None,
            },
            {
                "id": "conversation_checks",
                "label": "Conversation tracking and session review",
                "provider": "Anthropic",
                "key": ANTHROPIC_KEY,
                "state": an_state,
                "state_label": an_label,
                "package": None,
            },
        ],
        "missing": readiness.missing,
        "note": "Key found means a key is configured. Verify the connection to check whether the provider accepts it.",
        "health_href": HEALTH_HREF,
    }


def _card(entry: Example, available: bool, review: bool) -> dict[str, Any]:
    duration = entry.duration(review)
    return {
        "id": entry.id,
        "title": entry.title,
        "start_here": entry.start_here,
        "band": BANDS[entry.band],
        "exchanges": entry.exchanges,
        "about": entry.about,
        "look_for": entry.look_for,
        "content_note": entry.content_note,
        "estimate": f"About {entry.calls(review)} provider calls, {duration}.",
        "duration": duration,
        "session_review": review,
        "available": available,
        "unavailable": None if available else (
            "This example is unavailable: its conversation file is missing from this installation."),
        "form": {
            "action": "/run",
            "fields": [{"name": EXAMPLE_FIELD, "value": entry.id}, {"name": RETURN_FIELD, "value": RETURN_VALUE}],
        } if available else None,
    }


def example_available(transcript_dir: Path, entry: Example) -> bool:
    path = transcript_dir / entry.file
    try:
        return path.is_file() and path.resolve().parent == transcript_dir.resolve()
    except OSError:
        return False


def chat_address(environ: Mapping[str, str]) -> str:
    """Where the chat launcher listens by default: loopback, on the port the shared settings give it."""
    try:
        port = int(environ.get(CHAT_PORT_SETTING, "") or DEFAULT_CHAT_PORT)
    except ValueError:
        port = DEFAULT_CHAT_PORT
    if not 0 < port < 65536:
        port = DEFAULT_CHAT_PORT
    return f"http://127.0.0.1:{port}"


def _last_reported(snapshot: Any, labels: Mapping[str, str]) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        return {"recorded": False, "providers": [],
                "text": "The chat app has not reported its providers to this dashboard's store yet."}
    ready = [labels.get(pid, pid) for pid, state in snapshot.items()
             if isinstance(state, dict) and state.get("available") is True]
    text = ("Reply providers configured when the chat app last started: " + ", ".join(ready) + "."
            if ready else "When the chat app last started, no reply provider was configured.")
    return {"recorded": True, "providers": ready, "text": text}


def start_view(*, readiness: Readiness, transcript_dir: Path, chat_snapshot: Any, provider_labels: Mapping[str, str],
               environ: Mapping[str, str], recent_rows: Sequence[Mapping[str, Any]],
               query: Mapping[str, list[str]], layer3_enabled: bool = True) -> dict[str, Any]:
    note = "A card says what to look for; the result shows what actually happened."
    if not layer3_enabled:
        note += f" {LAYER3_OFF_NOTE}"
    return {
        "title": "Get started",
        "explainer": "Run an example conversation to see what ternguard finds, then try the chat app or "
                     "connect your own product.",
        "intro": {
            "sentences": [
                "ternguard checks each message a child sends and each reply an AI assistant gives.",
                "It tracks risk as it builds across a conversation.",
                "When the conversation ends, it reviews the whole session.",
            ],
            "category_overview": {"label": "What ternguard checks", "href": guide_url(CATEGORY_OVERVIEW)},
        },
        "setup": _setup(readiness),
        "examples": {
            "note": note,
            "cards": [_card(entry, example_available(transcript_dir, entry), layer3_enabled) for entry in CATALOG],
        },
        "error": _error(query),
        "chat": {
            "address": chat_address(environ),
            "check_href": "/?check=chat",
            "last_reported": _last_reported(chat_snapshot, provider_labels),
            "text": "The chat app lets you try your own messages and analyzes the conversation live. If it detects "
                    "risk, the shield next to the reply turns yellow (medium) or red (high). It can also replace a "
                    "harmful reply with more appropriate wording. Review the analysis under Live chats.",
            "launch": {"before": "To launch the chat app, see the ",
                       "link": {"label": "Quickstart guide", "href": guide_url(CHAT_GUIDE)}, "after": "."},
            "demo_note": "The chat app is a demo; it is not how a product connects to ternguard.",
            "live_chats_href": "/sessions",
        },
        "connect": {
            "text": "Add ternguard with one moderation API call per completed exchange. It returns findings and a "
                    "recommendation before your product decides what to deliver.",
            "link": {"label": "Explore integration", "href": "/integrate"},
        },
        "recent": [dict(row) for row in recent_rows[:3]],
        "links": {"results": "/runs", "live_chats": "/sessions"},
    }


CHAT_STATES = {
    "running": ("Running", "The chat app answered its health check."),
    "protected": ("Running, sign-in required", "The chat app answered and asks for a sign-in."),
    "not_reachable": ("Not reachable", "Nothing answered at this address. To start the chat app, see the Quickstart guide."),
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _open(url: str, timeout: float) -> int:
    # No proxy and no redirect: the request goes to the configured address and nowhere else.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(urllib.request.Request(url, method="GET"), timeout=timeout) as response:
            body = response.read(4096)
            return response.status if json.loads(body or b"null") is not None else 0
    except urllib.error.HTTPError as exc:
        return exc.code
    except (OSError, ValueError):
        return 0


def chat_check(address: str, *, opener: Optional[Callable[[str, float], int]] = None,
               timeout: float = CHAT_CHECK_TIMEOUT) -> dict[str, Any]:
    status = (opener or _open)(f"{address}/healthz", timeout)
    state = "running" if status == 200 else "protected" if status == 401 else "not_reachable"
    label, detail = CHAT_STATES[state]
    return {"state": state, "label": label, "detail": detail, "address": address}


__all__ = ["CATALOG", "EXAMPLE_FIELD", "EXAMPLE_FORM_FIELDS", "RETURN_FIELD", "RETURN_VALUE", "RUN_ERRORS", "SCREEN",
           "chat_address", "chat_check", "error_target", "example", "example_available", "start_view"]
