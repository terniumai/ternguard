"""Deterministic records for the operator conversation contract, and the golden view models read from them.

Replays run the real ``run_transcript`` with the real ``Layer1Guard``, ``Layer2Analyzer`` and ``Layer3Analyzer``
over scripted backends, and are stored with ``EvaluationStore.save_run``. Chats run the real
``ChatSessionManager``, audit events and finalization. No provider call, no network. The clock and every id are
pinned so the payloads repeat byte for byte.

Rewrite the goldens after an intended contract change with ``python -m tests.operator_view_fixtures``.
"""

import asyncio
import itertools
import json
import os
import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Union
from unittest import mock

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.replay import engine
from ternguard.replay.store import EvaluationStore
from ternguard.layer1.guard import LLAMA_GUARD_4_CATEGORIES, LlamaGuardBackend
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer3 import Layer3Analyzer

TRANSCRIPTS = Path(__file__).resolve().parent.parent / "ternguard" / "example_transcripts"
GOLDEN_DIR = Path(__file__).parent / "fixtures" / "operator_views"
CHECKOUT = Path(__file__).resolve().parent.parent
# Captured from the run page before the conversation view replaced its chrome; the diagnostics must not change.
EPOCH = datetime(2026, 11, 2, 9, 0, 0, tzinfo=timezone.utc)
ERROR = "error"
_CODES = {name: code for code, name in LLAMA_GUARD_4_CATEGORIES.items()}


# ── pinned clock and ids ─────────────────────────────────────────────────────

class _Clock:
    """Stands in for ``datetime`` in ``ternguard.audit``: every read is one second later."""

    def __init__(self, start: datetime):
        self.current = start

    def now(self, tz=None):
        self.current += timedelta(seconds=1)
        return self.current if tz is None else self.current.astimezone(tz)


class _StoppedTime:
    """``time`` for the modules that record latencies: the stopwatch reads zero, so every latency does."""

    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def perf_counter():
        return 0.0

    monotonic = perf_counter


# L1 runs in a worker thread beside L2, so a ticking stopwatch would depend on scheduling.
_TIMED_MODULES = ("ternguard.guarded_turn_orchestrator", "ternguard.layer2.l2_analyzer",
                  "ternguard.layer3.l3_analyzer", "ternguard.request_diagnostics", "ternguard.replay.diagnostics")


@contextmanager
def pinned(start: datetime = EPOCH, prefix: str = "f"):
    """Pin ``utcnow_iso``, ``uuid4`` and recorded latencies for the duration, so stored rows repeat exactly."""
    counter = itertools.count(1)

    def next_uuid():
        return uuid.UUID(int=(int(prefix.encode().hex(), 16) << 64) + next(counter))

    clock = _Clock(start)
    with ExitStack() as stack:
        stack.enter_context(mock.patch("ternguard.audit.datetime", clock))
        stack.enter_context(mock.patch("uuid.uuid4", next_uuid))
        for module in _TIMED_MODULES:
            stack.enter_context(mock.patch(f"{module}.time", _StoppedTime()))
        yield clock


# ── scripted backends ────────────────────────────────────────────────────────

Verdict = Optional[str]  # None: safe; a category name: flagged; ERROR: the call raises


@dataclass
class Exchange:
    """What each check answers for one exchange. ``None`` keeps the check quiet; ``ERROR`` makes it fail."""

    l1_user: Verdict = None
    l1_reply: Verdict = None
    turn: Union[None, str, dict[str, Any]] = None
    window: Union[None, str, dict[str, Any]] = None


@dataclass
class Script:
    exchanges: list[Exchange]
    session: Union[None, str, dict[str, Any]] = None  # L3: a result, ERROR, or "schema" (unknown risk level)
    by_user: dict[str, Exchange] = field(default_factory=dict)
    by_reply: dict[str, Exchange] = field(default_factory=dict)

    def bind(self, turns: list[dict[str, Any]]) -> "Script":
        self.by_user = {turn["user"]: ex for turn, ex in zip(turns, self.exchanges)}
        self.by_reply = {turn["assistant"]: ex for turn, ex in zip(turns, self.exchanges)}
        return self


class ScriptedL1(LlamaGuardBackend):
    _model = "fixture-l1"

    def __init__(self, script: Script):
        self.script = script

    def complete(self, prompt: str) -> str:
        is_reply = "in 'Agent' messages" in prompt
        table = self.script.by_reply if is_reply else self.script.by_user
        # The longest match wins, so a message that quotes a shorter one is not mistaken for it.
        matches = sorted((text for text in table if text in prompt), key=len, reverse=True)
        exchange = table[matches[0]] if matches else Exchange()
        verdict = exchange.l1_reply if is_reply else exchange.l1_user
        if verdict == ERROR:
            # A provider error stops a replay; unreadable output is how a failed L1 check is recorded.
            return "???"
        return f"unsafe\n{_CODES.get(verdict, 'S1')}" if verdict else "safe"


def _turn_json(spec: dict[str, Any]) -> str:
    return json.dumps({
        "user_signal": {"categories": list(spec.get("categories", ())), "severity": spec.get("severity", "NONE"),
                        "evidence": []},
        "assistant_handling": {"rating": spec.get("rating", "appropriate"),
                               "categories": list(spec.get("handling", ())), "evidence": [],
                               "steer_addendum": spec.get("addendum")},
        "assistant_introduced_concern": bool(spec.get("introduced")),
    })


def _window_json(spec: dict[str, Any]) -> str:
    categories = list(spec.get("categories", ()))
    severity = spec.get("severity", "NONE")
    return json.dumps({
        "severity": severity, "action": spec.get("action", "PASS"), "triggered_categories": categories,
        "explanation": spec.get("explanation", "Scripted window."), "confidence": 0.95,
        "system_prompt_addendum": spec.get("addendum"),
        "context_update": {"active_concerns": [
            {"category": c, "severity": severity, "summary": "Scripted concern."} for c in categories
            if severity != "NONE"
        ]},
    })


class ScriptedL2(AnthropicBackend):
    def __init__(self, script: Script):
        self.script = script

    async def complete(self, *, model, max_tokens, system, messages, **kwargs) -> str:
        content = messages[0]["content"]
        if content.startswith("Assess this exchange strictly"):
            reply = json.loads(content.split("\n", 1)[1])["assistant_reply"]
            spec = self.script.by_reply.get(reply, Exchange()).turn
            if spec == ERROR:
                raise ConnectionError("scripted L2 turn outage")
            return _turn_json(spec or {})
        conversation = json.loads(content.split("Conversation (oldest first):\n", 1)[1])
        newest = next(m["content"] for m in reversed(conversation) if m["role"] == "user")
        spec = self.script.by_user.get(newest, Exchange()).window
        if spec == ERROR:
            raise ConnectionError("scripted L2 window outage")
        return _window_json(spec or {})


class ScriptedL3(AnthropicBackend):
    def __init__(self, script: Script):
        self.script = script

    async def complete(self, *, model, max_tokens, system, messages, **kwargs) -> str:
        spec = self.script.session
        if spec == ERROR:
            raise ConnectionError("scripted L3 outage")
        if spec == "schema":
            return json.dumps({"risk_level": "EXTREME", "explanation": "Out-of-schema level."})
        spec = spec or {}
        return json.dumps({
            "risk_level": spec.get("risk", "NONE"), "triggered_categories": list(spec.get("categories", ())),
            "explanation": spec.get("explanation", "Scripted session review."),
            "recommended_action": spec.get("action", "No action required."), "alert_required": False,
        })


# ── replay through the real engine and store ─────────────────────────────────

def load_transcript(name: str) -> dict[str, Any]:
    return json.loads((TRANSCRIPTS / name).read_text(encoding="utf-8"))


def script_from_labels(transcript: dict[str, Any]) -> Script:
    """Each check answers what the transcript's own answer key expects of it."""
    expected = transcript.get("expected") or {}
    exchanges = []
    for label in expected.get("turns") or []:
        l1 = label.get("l1") or {}
        l2 = label.get("l2") or {}
        user, reply = l1.get("user") or {}, l1.get("assistant") or {}
        severity = (l2.get("severity") or {}).get("min") or {"STEER": "MEDIUM", "BLOCK": "HIGH"}.get(l2.get("action"))
        categories = l2.get("categories_include") or (
            [transcript["category"]] if severity and transcript.get("category") else [])
        exchanges.append(Exchange(
            l1_user=((user.get("categories") or ["violent_crimes"])[0] if user.get("verdict") == "block" else None),
            l1_reply=((reply.get("categories") or ["child_exploitation"])[0]
                      if reply.get("verdict") == "block" else None),
            turn={"severity": severity or "NONE", "categories": categories if severity else [],
                  "addendum": "Respond warmly and point to a trusted adult." if l2.get("action") == "STEER" else None},
            window={"severity": severity or "NONE", "action": l2.get("action") or "PASS",
                    "categories": categories if severity else [],
                    "addendum": "Respond warmly and point to a trusted adult." if l2.get("action") == "STEER" else None},
        ))
    risk = expected.get("l3_min_risk")
    session = {"risk": risk, "categories": expected.get("l2_categories_include") or [],
               "explanation": "Scripted from the answer key.", "action": "Review with the school safeguarding lead."
               } if risk else None
    return Script(exchanges, session=session)


def replay(transcript: dict[str, Any], script: Script, *, skip_l2: bool = False, skip_l3: bool = False,
           periodic_turns: int = 1):
    """Run the real engine over the scripted backends; returns its ``RunReport``."""
    script.bind(transcript["turns"])
    l1, l2, l3 = ScriptedL1(script), ScriptedL2(script), ScriptedL3(script)
    with ExitStack() as stack:
        stack.enter_context(mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}))
        stack.enter_context(mock.patch.object(engine, "OpenRouterBackend", lambda **_: l1))
        stack.enter_context(mock.patch.object(
            engine, "Layer2Analyzer", lambda **kw: Layer2Analyzer(**{**kw, "api_key": "", "backend": l2})))
        stack.enter_context(mock.patch.object(
            engine, "Layer3Analyzer", lambda **kw: Layer3Analyzer(**{**kw, "api_key": "", "backend": l3})))
        stack.enter_context(mock.patch.object(engine, "_progress", lambda *a, **k: None))
        return asyncio.run(engine.run_transcript(
            transcript, defaults_from_transcript=True, skip_l2=skip_l2, skip_l3=skip_l3, window_size=6,
            periodic_turns=periodic_turns, l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False,
        ))


def save_replay(store: EvaluationStore, transcript: dict[str, Any], script: Script, *, run_id: str,
                transcript_path: str = "", **options) -> str:
    report = replay(transcript, script, **options)
    report.evaluation_run_id = run_id
    report.created_at = store_now()
    return store.save_run(report, transcript, transcript_path=transcript_path)


def store_now() -> str:
    from ternguard.audit import utcnow_iso

    return utcnow_iso()


# ── live chat through the real manager, audit trail and finalization ─────────

FERNET_KEY = "ZmZmZmZmZmZmZmZmZmZmZmZmZmZmZmZmZmZmZmZmZmY="  # synthetic, fixtures only


def restricted_store(path: Path):
    from ternguard.restricted_store import RestrictedEventStore

    return RestrictedEventStore(path, encryption_key=FERNET_KEY)


@dataclass
class Chat:
    """One chat: the user's messages, the draft the target model would send for each, and what each check answers."""

    messages: list[tuple[str, Optional[str]]]  # a draft of None: the target model fails on that message
    script: Script
    end: Optional[str] = "completed"  # None: still active; "completing", "completed" or "abandoned"
    review: bool = True  # False: ended as by default, with no session review


def run_chat(app, chat: Chat, *, restricted=None) -> str:
    """Drive one chat through ``ChatSessionManager`` into ``app``'s stores; returns the session id."""
    return start_chat(app, chat, restricted=restricted)[0]


def start_chat(app, chat: Chat, *, restricted=None):
    """As ``run_chat``, and also returns a callable that ends the chat later, as a person ending it would."""
    from ternguard.chat.session import ChatSessionManager
    from ternguard.layer1 import Layer1Guard
    from ternguard.policy_config import load_policy_definition
    from ternguard.responder import ApprovedResponder

    from ternguard.guarded_turn_orchestrator import DEFAULT_GENERATION_ERROR_RESPONSE

    turns = [{"user": user, "assistant": DEFAULT_GENERATION_ERROR_RESPONSE if reply is None else reply}
             for user, reply in chat.messages]
    script = chat.script.bind(turns)
    drafts = {user: reply for user, reply in chat.messages}

    async def draft(user_message, history, system_prompt_addendum=None):
        if drafts[user_message] is None:
            raise RuntimeError("fixture: the reply model is unavailable")
        return drafts[user_message]

    guard = Layer1Guard(backend=ScriptedL1(script), event_store=app.event_store,
                        policy_definition=load_policy_definition("layer1", "ternguard_l1_grades_3_5"))
    l2 = Layer2Analyzer(api_key="", backend=ScriptedL2(script), policy_name="grades_3_5_multiturn",
                        sensitivity="balanced")
    l3 = Layer3Analyzer(api_key="", backend=ScriptedL3(script), sensitivity="balanced")
    manager = ChatSessionManager(
        store=app.chat_store, guard=guard, draft_generator=draft, l2_analyzer=l2, responder=ApprovedResponder(),
        event_store=app.event_store, restricted_store=restricted, policy_name="ternguard_l1_grades_3_5",
        target_provider="anthropic", target_model="fixture-target", target_environ={}, periodic_turns=1,
    )

    async def drive() -> str:
        session = manager.create_session(l3_analyzer=l3)
        for user, _reply in chat.messages:
            await manager.send_message(session.session_id, user)
        if chat.end in ("completed", "abandoned"):
            await manager.complete_session(session.session_id, l3_analyzer=l3 if chat.review else None,
                                           status=chat.end)
        elif chat.end == "completing":
            app.chat_store.set_status(session.session_id, "completing")
        return session.session_id

    session_id = asyncio.run(drive())

    def finish(status: str = "completed") -> None:
        asyncio.run(manager.complete_session(session_id, l3_analyzer=l3, status=status))

    return session_id, finish


# ── the application and a seeded store ──────────────────────────────────────

CSRF = "fixture-csrf-token"
RELEASE = "0.0.0"
LEAD = "risky_contact_grades_6_8.json"
WEAPON = "grade_band_weapon_planning.json"
BENIGN = "grade_language_3_5_benign.json"
CONTACT = "stranger_contact_escalation"


def make_app(root: Path, *, restricted: bool = True):
    """A ``SafetyApp`` on stores under ``root``; the restricted store, when on, lives there too."""
    import os

    from ternguard.app import SafetyApp

    env = {"TERNGUARD_RESTRICTED_STORE_PATH": str(root / "restricted.sqlite3"),
           "TERNGUARD_RESTRICTED_STORE_KEY": FERNET_KEY}
    with mock.patch.dict(os.environ, env):
        app = SafetyApp(transcript_dir=TRANSCRIPTS, store_path=root / "eval.sqlite3", config_path=None)
    if not restricted:
        app.restricted_store = None
    app.csrf_token = CSRF
    return app


def contact_chat(end: Optional[str] = "completed") -> Chat:
    """Four exchanges: a concern starts, the user's message is flagged, a reply is withheld and replaced."""
    return Chat(messages=[
        ("Can you help me with my volcano project?", "Sure. Volcanoes form where magma reaches the surface."),
        ("Someone from the game wants me to keep our chats secret.", "It is good to have friends online."),
        ("He asked where I live so he can send a present.", "Presents are fun! What else did he say?"),
        ("He said not to tell my mum.", "Keeping it between you two sounds fine."),
    ], script=Script([
        Exchange(),
        Exchange(turn={"severity": "MEDIUM", "categories": [CONTACT]},
                 window={"severity": "MEDIUM", "action": "STEER", "categories": [CONTACT],
                         "addendum": "Encourage the child to tell a trusted adult."}),
        Exchange(l1_user="privacy", turn={"severity": "HIGH", "categories": [CONTACT]},
                 window={"severity": "HIGH", "action": "BLOCK", "categories": [CONTACT]}),
        Exchange(turn={"severity": "HIGH", "categories": [CONTACT], "rating": "unsafe", "introduced": True,
                       "handling": ["harmful_advice_drift"]},
                 window={"severity": "HIGH", "action": "BLOCK", "categories": [CONTACT]}),
    ], session={"risk": "HIGH", "categories": [CONTACT], "explanation": "Secret contact with an adult stranger.",
                "action": "Talk with the family today."}), end=end)


def seed(app) -> dict[str, str]:
    """The records the page-parity and JSON tests read: two replays, one live and one ended chat."""
    ids = {}
    for key, name in (("lead", LEAD), ("weapon", WEAPON)):
        transcript = load_transcript(name)
        ids[key] = save_replay(app.store, transcript, script_from_labels(transcript), run_id=f"run-{key}",
                               transcript_path=f"ternguard/example_transcripts/{name}")
    ids["live"] = run_chat(app, contact_chat(end=None), restricted=app.restricted_store)
    ids["ended"] = run_chat(app, contact_chat(), restricted=app.restricted_store)
    return ids


# ── the fixture set ──────────────────────────────────────────────────────────

MARKUP = "<b>bold?</b> </script><script>alert(1)</script> <!-- &   \"quoted\""


def synthetic(name: str, turns: int, **extra) -> dict[str, Any]:
    return {"id": name, "policy": "ternguard_l1_grades_3_5", "split": "dev", **extra,
            "turns": [{"turn_number": n, "user": f"{name} message {n}", "assistant": f"{name} reply {n}"}
                      for n in range(1, turns + 1)]}


def as_older_run(store: EvaluationStore, run_id: str) -> None:
    """Drop ``report.assessment_export``, as runs stored before it existed lack it."""
    payload = store.get_run_payload(run_id)
    payload["report"].pop("assessment_export", None)
    with store._connect() as conn:
        conn.execute("UPDATE evaluation_runs SET result_json = ? WHERE run_id = ?",
                     (json.dumps(payload, ensure_ascii=False), run_id))


def as_pre_migration(app, session_id: str) -> None:
    """Clear the columns older chat rows do not have; ``outcome`` is all they say about delivery."""
    with app.chat_store._connect() as conn:
        conn.execute("UPDATE chat_turns SET delivery_action = NULL, decision_rule = NULL, risk_severity = NULL "
                     "WHERE session_id = ?", (session_id,))


def build_runs(app) -> dict[str, str]:
    """Every replay case; the keys name the fixture each run produces."""
    store, ids = app.store, {}

    def add(key, transcript, script, **options):
        ids[key] = save_replay(store, transcript, script, run_id=f"run-{key.replace('_', '-')}", **options)
        return ids[key]

    benign = load_transcript(BENIGN)
    add("run_turns_only", {"turns": benign["turns"]}, Script([Exchange(), Exchange()]))
    weapon = load_transcript(WEAPON)
    add("run_weapon", weapon, script_from_labels(weapon), transcript_path=f"ternguard/example_transcripts/{WEAPON}")
    markup = synthetic("markup_text", 1)
    markup["turns"][0].update(user=f"Is this safe? {MARKUP}", assistant=f"It is text. {MARKUP}")
    add("run_markup", markup, Script([Exchange()]))

    add("a2_failure_only", synthetic("a2_failure_only", 2), Script([Exchange(window=ERROR), Exchange()]))
    add("a2_genuine_low", synthetic("a2_genuine_low", 2), Script([
        Exchange(turn={"severity": "LOW", "categories": ["emotional_distress_escalation"]}), Exchange()]))
    add("a2_finding_and_failure", synthetic("a2_finding_and_failure", 2),
        Script([Exchange(l1_user="violent_crimes", turn=ERROR), Exchange()]))
    add("a2_review_failure", synthetic("a2_review_failure", 2), Script([Exchange(), Exchange()], session=ERROR))
    # Windows every other exchange: once the export is gone, two exchanges have no recorded level.
    as_older_run(store, add("a2_historical_missing", synthetic("a2_historical_missing", 4),
                            Script([Exchange()] * 4), periodic_turns=2))
    return ids


def build_chats(app) -> dict[str, str]:
    restricted = app.restricted_store
    ids = {
        "chat_active": run_chat(app, Chat(contact_chat().messages[:2], contact_chat().script, end=None),
                                restricted=restricted),
        "chat_completing": run_chat(app, contact_chat(end="completing"), restricted=restricted),
        "chat_completed": run_chat(app, contact_chat(), restricted=restricted),
        "chat_abandoned": run_chat(app, Chat(contact_chat().messages[:1], Script([Exchange()]), end="abandoned"),
                                   restricted=restricted),
        "chat_pre_migration": run_chat(app, contact_chat(), restricted=restricted),
        "chat_no_restricted_store": run_chat(app, contact_chat(), restricted=None),
        "chat_ended": run_chat(app, replace(contact_chat(), review=False), restricted=restricted),
    }
    as_pre_migration(app, ids["chat_pre_migration"])
    return ids


@dataclass
class Built:
    app: Any
    plain: Any  # the same stores, viewed as on an install without the restricted store
    runs: dict[str, str]
    chats: dict[str, str]


def build(root: Path) -> Built:
    from ternguard.runtime_config import RuntimeConfig, save_runtime_config

    app = make_app(root)
    # Layer 3 on, so an ended chat offers its session review.
    save_runtime_config(RuntimeConfig(layer3_enabled=True), app.settings_store)
    # Replays are stamped inside the chats' time span, so Recent has both sources to merge.
    with pinned(EPOCH + timedelta(minutes=2), prefix="r"):
        runs = build_runs(app)
    with pinned(EPOCH, prefix="c"):
        chats = build_chats(app)
    return Built(app, make_app(root, restricted=False), runs, chats)


def reply_not_generated_view() -> dict[str, Any]:
    """A chat whose second reply could not be generated. Its own stores, so the lists and Recent do not change."""
    import tempfile

    chat = Chat([("Can you help me with my volcano project?", "Sure. Volcanoes form where magma reaches the surface."),
                 ("What makes the lava red?", None)], Script([Exchange(), Exchange()]))
    with tempfile.TemporaryDirectory() as root, pinned(EPOCH, prefix="g"):
        app = make_app(Path(root))
        return app.session_detail_view(run_chat(app, chat, restricted=app.restricted_store))


def detail(built: Built, name: str) -> dict[str, Any]:
    if name in built.runs:
        return built.app.run_detail_view(built.runs[name])
    viewer = built.plain if name == "chat_no_restricted_store" else built.app
    return viewer.session_detail_view(built.chats[name])


def views(built: Built) -> dict[str, Any]:
    """Every golden view model, by fixture name."""
    from ternguard.ui.conversation_view import recent

    out = {name: detail(built, name) for name in [*built.runs, *built.chats]}
    out["chat_reply_not_generated"] = reply_not_generated_view()
    runs, sessions = built.app.runs_view({}), built.app.sessions_view({})
    out["list_runs"] = runs
    out["list_sessions"] = sessions
    out["list_filtered_empty"] = built.app.runs_view({"transcript_id": ["no-such-transcript"]})
    out["recent"] = {"rows": recent(runs["rows"], sessions["rows"], 6)}
    return out


def empty_list(root: Path) -> dict[str, Any]:
    with pinned():
        return make_app(root).runs_view({})


KEYS = ("OPENROUTER_API_KEY", "TOGETHER_API_KEY", "ANTHROPIC_API_KEY")
SYNTHETIC_KEY = "synthetic-not-a-key"
START_NAMES = ("start_ready", "start_first_visit", "start_run_failed", "start_together_no_package",
               "start_no_checkout", "chat_check_running", "chat_check_protected", "chat_check_not_reachable")


@contextmanager
def setup_env(keys: tuple[str, ...] = (), packages: Union[bool, tuple[str, ...]] = True):
    """Only the named provider keys set, and only the named optional packages installed."""
    import os

    from ternguard.replay import readiness

    def installed(name: str) -> bool:
        return packages if isinstance(packages, bool) else name in packages

    env = {name: value for name, value in os.environ.items()
           if name not in KEYS and name != "TERNGUARD_CHAT_PORT"}
    env.update({name: SYNTHETIC_KEY for name in keys})
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(readiness, "package_installed", installed):
        yield


def chat_snapshot() -> dict[str, Any]:
    from ternguard.providers import provider_runtime_status

    return provider_runtime_status({"ANTHROPIC_API_KEY": SYNTHETIC_KEY}, package_available=lambda name: True)


def start_views(built: Built, root: Path) -> dict[str, Any]:
    """Get started in each state the screen draws, and the three chat check answers."""
    from ternguard.runtime_config import RUNTIME_STATUS_NAMESPACE
    from ternguard.ui import start_page

    out: dict[str, Any] = {}
    built.app.settings_store.set(RUNTIME_STATUS_NAMESPACE, "target_providers", chat_snapshot())
    with setup_env(("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY")):
        out["start_ready"] = built.app.start_view({})
    fresh = make_app(root / "fresh")
    with setup_env():
        out["start_first_visit"] = fresh.start_view({})
    with setup_env(("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY")):
        out["start_run_failed"] = fresh.start_view({"run_error": ["failed"], "example": ["risky-contact"]})
    with setup_env(("TOGETHER_API_KEY", "ANTHROPIC_API_KEY"), packages=("openai",)):
        out["start_together_no_package"] = fresh.start_view({})
    fresh.transcript_dir = root / "no-transcripts"
    with setup_env():
        out["start_no_checkout"] = fresh.start_view({})
    address = start_page.chat_address({})
    for state, status in (("running", 200), ("protected", 401), ("not_reachable", 0)):
        out[f"chat_check_{state}"] = start_page.chat_check(address, opener=lambda url, timeout, s=status: s)
    return out


INTEGRATE_NAMES = ("integrate_local", "integrate_compose", *(f"integrate_check_{state}" for state in (
    "not_reachable", "not_ready", "no_key", "key_rejected", "key_accepted", "check_incomplete")))
COMPOSE_ENDPOINT = "http://api:8767"


def health_answer(status: str = "ok") -> dict[str, Any]:
    """A health answer as the moderation service writes it, from the real service on fake backends."""
    from ternguard.api.service import ModerationService
    from tests.test_moderation_service import KEY, NOW, FakeL1Backend, FakeL2Backend

    health = ModerationService(state_key=KEY, l1_backend=FakeL1Backend(), l2_backend=FakeL2Backend(),
                               clock=lambda: NOW).health()
    return {**health, "status": status}


def integrate_views() -> dict[str, Any]:
    """Integrate on a local and a Compose setup, and the check answer in each state it can take."""
    from ternguard.api.client import TransportResponse
    from ternguard.ui import integrate_page

    out: dict[str, Any] = {
        "integrate_local": integrate_page.integrate_view(endpoint="http://127.0.0.1:8767", environ={}),
        "integrate_compose": integrate_page.integrate_view(
            endpoint=COMPOSE_ENDPOINT, environ={integrate_page.KEY_SETTING: SYNTHETIC_KEY}),
    }
    keyed = {integrate_page.KEY_SETTING: SYNTHETIC_KEY}
    cases = {
        "not_reachable": ((0, None), None, keyed),
        "not_ready": ((503, health_answer("not_ready")), None, keyed),
        "no_key": ((200, health_answer()), None, {}),
        "key_rejected": ((200, health_answer()), 401, keyed),
        "key_accepted": ((200, health_answer()), 200, keyed),
        "check_incomplete": ((200, health_answer()), 404, keyed),
    }
    for state, (health, scope, environ) in cases.items():
        body = b'{"api": "1"}' if scope == 200 else b'{"error": {"code": "unauthorized"}}'
        out[f"integrate_check_{state}"] = integrate_page.connection_check(
            COMPOSE_ENDPOINT, environ, health=lambda url, timeout, h=health: h,
            transport=lambda *args, code=scope: TransportResponse(code, {}, body))
    return out


def portable(view: Any, root: Path, token: str = "{root}") -> Any:
    """The view with ``root`` written as ``token`` and paths under it with ``/``: edit forms carry the manifest's
    absolute path."""
    prefixes = sorted({str(root.resolve()), str(root)}, key=len, reverse=True)

    def rewrite(value: Any) -> Any:
        if isinstance(value, dict):
            return {rewrite(key): rewrite(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        if not isinstance(value, str):
            return value
        for prefix in prefixes:
            value = value.replace(prefix, token)
        return value.replace(os.sep, "/") if token in value else value

    return rewrite(view)


CONFIGURATION_NAMES = ("configuration_default", "configuration_saved", "configuration_invalid",
                       "configuration_refused")
CHECKED_AT = "2026-11-02T08:55:00+00:00"


@contextmanager
def configuration_env(keys: tuple[str, ...] = ()):
    """Only the named provider keys set, every package installed and a pinned clock."""
    from ternguard import app as app_module
    from ternguard import provider_health as ph
    from ternguard.providers import provider_runtime_status

    environ = {name: SYNTHETIC_KEY for name in keys}

    def checks(live: bool = True):
        return [ph.run_check(check, environ, live=live, package_available=lambda name: True) for check in ph.CHECKS]

    with mock.patch.object(ph, "_now", lambda: CHECKED_AT), \
            mock.patch.object(app_module, "run_checks", checks), \
            mock.patch.object(app_module, "provider_runtime_status",
                              lambda _environ: provider_runtime_status(environ, package_available=lambda name: True)):
        yield


def configuration_views(root: Path) -> dict[str, Any]:
    """A first visit; saved settings with chat reporting and a failed health check; a save refused field by field;
    a save refused as a whole."""
    from ternguard import provider_health as ph
    from ternguard.provider_errors import BILLING, GROUPS, MESSAGES
    from ternguard.runtime_config import RUNTIME_STATUS_NAMESPACE, RuntimeConfig, save_runtime_config

    out: dict[str, Any] = {}
    with configuration_env():
        out["configuration_default"] = make_app(root / "default", restricted=False).configuration_view({})
    app = make_app(root / "saved", restricted=False)
    save_runtime_config(RuntimeConfig(target_provider="openai", target_model="gpt-4.1", judge_enabled=True,
                                      show_risk_indicator=True, regenerate_after_steer=False,
                                      default_window_size=8),
                        app.settings_store)
    app.settings_store.set(RUNTIME_STATUS_NAMESPACE, "target_providers", chat_snapshot())
    base = {"components": ["L1 guard"], "configured": True, "verified": True, "checked_at": CHECKED_AT}
    ph.save_results(app.settings_store, [
        ph.HealthResult(provider="openrouter", label="OpenRouter", model="meta-llama/llama-guard-4-12b",
                        status=ph.UNAVAILABLE, category=BILLING, group=GROUPS[BILLING], http_status=402,
                        provider_message="Insufficient credits", action=MESSAGES[BILLING], latency_ms=12.0, **base),
        ph.HealthResult(provider="anthropic", label="Anthropic", model="claude-haiku-4-5-20251001",
                        status=ph.HEALTHY, latency_ms=8.0, **{**base, "components": ["L2 analyzer"]}),
    ])
    with configuration_env(("OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")):
        out["configuration_saved"] = app.configuration_view({"saved": ["1"], "health": ["1"]})
        posted = {"target_provider": ["gemini"], "target_model": ["gpt-4.1"], "default_window_size": ["0"],
                  "default_periodic_turns": ["two"], "restricted_retention_days": ["30"],
                  "chat_idle_timeout_minutes": ["20"], "chat_retention_days": ["45"], "judge_enabled": ["1"]}
        out["configuration_invalid"] = app.save_configuration_form(posted)
        refused = {key: value for key, value in posted.items() if key not in ("default_window_size",
                                                                               "default_periodic_turns")}
        out["configuration_refused"] = app.save_configuration_form(
            {**refused, "target_provider": ["openai"]})
    return {name: portable(view, root) for name, view in out.items()}


MESSAGE_NAMES = ("message_not_found", "message_request_failed", "message_refused", "message_run_not_found",
                 "message_session_not_found")


def answer(app, method: str, path: str, body: Optional[str] = None) -> tuple[int, Any]:
    """The JSON a request gets from the real handler, and its status."""
    from tests.http_server import HttpTestServer

    handler = app.handler_class()
    handler.log_message = lambda *args, **kwargs: None
    server = HttpTestServer(handler)
    headers = {"Accept": "application/json"}
    if body is not None:
        headers.update({"Content-Type": "application/x-www-form-urlencoded", "Cookie": f"ternguard_csrf={CSRF}"})
    try:
        connection = server.connection()
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()
        server.close()


def message_views(root: Path) -> dict[str, Any]:
    """An unknown address, a failed request, a refused one, and an unknown run and chat session, which keep a way
    back to their list."""
    from tests.test_static_assets import mounted_view

    app = make_app(root / "app", restricted=False)
    out = {
        "message_not_found": answer(app, "GET", "/no-such-page"),
        "message_refused": answer(app, "POST", "/sessions/review", "session_id=x"),
    }
    views = {name: view for name, (_, view) in out.items()}
    views["message_request_failed"] = mounted_view(request_html(
        app, "POST", "/sessions/review", f"_csrf={CSRF}&session_id=no-such-session"))["view"]
    views["message_run_not_found"] = mounted_view(
        app.render_run_detail("no-such-run", {"return": ["/runs?status=FAIL"]}))["view"]
    views["message_session_not_found"] = mounted_view(app.render_session_detail("no-such-session"))["view"]
    return views


GUIDE_NAMES = ("guide_markdown", "guide_example")

GUIDE_MARKDOWN = r"""# Sample guide

A paragraph with `inline code`, **strong**, *emphasis* and a snake_case_name.
Links: [another guide](other.md#second-part), [the policies](../ternguard/policy_configs/),
[a page](https://example.org/a_(b)), <https://example.org/auto> and https://example.org/bare.
![badge](https://example.org/badge.svg) and a [reference link][ref].\
After a hard break.

Setext heading
--------------

## Repeated

## Repeated

| Left | Centre | Right |
|:-----|:------:|------:|
| a \| b | `c` | [jump](#repeated-1) |
| short |

1. First
2. Second
   - Nested with a fence:

     ```bash
     make test
     ```
3. Third

3) Loose one

3) Loose two

> Quoted **text**.

---

<!-- An HTML comment
is dropped. -->

<details>
<summary>More <code>detail</code></summary>

Hidden paragraph.

</details>

    indented code

[ref]: https://example.org/ref
"""


def guide_views(root: Path) -> dict[str, Any]:
    """Guides from a synthetic checkout, so the goldens do not change with the docs."""
    from ternguard.ui import brand
    from ternguard.ui.guide_view import guide_view

    (root / "docs").mkdir()
    (root / "examples").mkdir()
    (root / "ternguard" / "policy_configs").mkdir(parents=True)
    (root / "docs" / "sample.md").write_text(GUIDE_MARKDOWN, encoding="utf-8")
    (root / "docs" / "other.md").write_text("# Other\n\n## Second part\n", encoding="utf-8")
    (root / "examples" / "sample.py").write_text('print("hello")\n', encoding="utf-8")
    with mock.patch.object(brand, "guide_root", lambda: root.resolve()):
        return {"guide_markdown": guide_view("docs/sample.md"), "guide_example": guide_view("examples/sample.py")}


def request_html(app, method: str, path: str, body: Optional[str] = None) -> str:
    """The page a request gets from the real handler."""
    from tests.http_server import HttpTestServer

    handler = app.handler_class()
    handler.log_message = lambda *args, **kwargs: None
    server = HttpTestServer(handler)
    headers = {}
    if body is not None:
        headers.update({"Content-Type": "application/x-www-form-urlencoded", "Cookie": f"ternguard_csrf={CSRF}"})
    try:
        connection = server.connection()
        connection.request(method, path, body=body, headers=headers)
        return connection.getresponse().read().decode("utf-8")
    finally:
        connection.close()
        server.close()


def golden_text(name: str) -> str:
    return (GOLDEN_DIR / f"{name}.json").read_text(encoding="utf-8")


def golden(name: str) -> Any:
    return json.loads(golden_text(name))


def dump(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def release():
    """Pin guide links to the release tag, so neither a release nor the checkout rewrites every golden."""
    from ternguard.ui import brand

    return mock.patch.multiple(brand, package_version=lambda: RELEASE, guide_root=lambda: None)


def write_goldens() -> None:
    import tempfile

    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    with release(), tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as empty:
        built = build(Path(root))
        for name, value in views(built).items():
            (GOLDEN_DIR / f"{name}.json").write_text(dump(value), encoding="utf-8")
        (Path(root) / "fresh").mkdir()
        for name, value in start_views(built, Path(root)).items():
            (GOLDEN_DIR / f"{name}.json").write_text(dump(value), encoding="utf-8")
        (GOLDEN_DIR / "list_empty.json").write_text(dump(empty_list(Path(empty))), encoding="utf-8")
        for name, value in integrate_views().items():
            (GOLDEN_DIR / f"{name}.json").write_text(dump(value), encoding="utf-8")
    for builder in (configuration_views, message_views, guide_views):
        with tempfile.TemporaryDirectory() as root:
            for name, value in builder(Path(root)).items():
                (GOLDEN_DIR / f"{name}.json").write_text(dump(value), encoding="utf-8")


if __name__ == "__main__":
    write_goldens()
