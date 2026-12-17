"""Headless live-session manager.

``ChatSessionManager`` wires one live conversation through the existing
guarded-turn pipeline (``ternguard.guarded_turn_orchestrator.guarded_turn``)
the same way ``examples/study_chatbot.py`` does, but as a reusable component
instead of a demo script: create a session, send a message, get back the
text to deliver plus enough decision metadata to persist. It adds no safety
logic of its own — every allow/block/steer decision is still made by
``guarded_turn``, L1, and L2 exactly as today.

No HTTP, no background reaper, no L3/finalization here; those live in
``ternguard.chat.app``. This module is usable
and fully testable on its own with fakes for the guard/analyzer/generator.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

from ..alerts import AlertDispatcher
from ..audit import EventStore, utcnow_iso
from ..core.settings import DEFAULT_L2_PERIODIC_TURNS
from ..response_judge import JudgeVerdict, ResponseQualityJudge
from ..guarded_turn_orchestrator import (
    DEFAULT_GENERATION_ERROR_RESPONSE,
    DEFAULT_RESPONDER_DEADLINE_MS,
    DraftGenerator,
    GuardedTurnResult,
    ReplyScreeningRequiredError,
    TurnResponder,
    guarded_turn,
)
from ..layer1 import Layer1Guard
from ..layer2 import Layer2Analyzer
from ..layer3 import Layer3Analyzer
from ..models import AnalysisResult, AuditEvent, ConversationTurn, Layer2Action
from ..operator_reach import reach_rank
from ..reach_signals import reach_for_l2
from ..reply_verdict import reply_categories
from ..providers import TargetSpec, TargetStatus, resolve_target
from ..runtime_config import RuntimeConfig, load_runtime_config, resolve_target_selection
from ..settings_store import SettingsStore
from .finalize import finalize_session, history_from_events
from .generator import fail_closed_generator
from .store import ChatSession, ChatSessionStatus, ChatSessionStore, ChatTurn, TurnOutcome

#: How long one turn (L1 + draft + L1 + optional L2 + optional responder) may
#: run before the manager gives up and delivers fixed wording. [proposed] —
#: generous enough to cover a slow model call; tune against measured p99s.
DEFAULT_TURN_DEADLINE_SECONDS = 30.0

#: Consecutive per-turn errors (draft-backend failure or turn timeout) before
#: the session is moved to ``ChatSessionStatus.ERROR`` and stops accepting
#: new messages. A single transient failure should not end the conversation.
DEFAULT_MAX_CONSECUTIVE_ERRORS = 3


class ChatSessionError(RuntimeError):
    """Base class for session-manager errors."""


class SessionNotFoundError(ChatSessionError):
    """No live session (or store row) exists for the given id."""


class SessionNotActiveError(ChatSessionError):
    """The session exists but is not accepting new messages."""


class SessionBusyError(ChatSessionError):
    """A turn is already in flight for this session."""


class TargetModelUnavailableError(ChatSessionError):
    """Selected target cannot be used. Carries no credential value."""

    def __init__(self, status: TargetStatus) -> None:
        super().__init__(f"target model unavailable: {status.state}")
        self.status = status


@dataclass
class ChatMessageResult:
    """What ``ChatSessionManager.send_message`` returns: exactly what a
    caller needs to respond to the user, nothing about *why* — the *why*
    lives in the persisted ``ChatTurn``."""

    turn_number: int
    delivered_text: str
    outcome: str
    substituted: bool
    #: Shield level for Live Chat; None when the setting is off.
    risk_indicator: Optional[str] = None
    error: Optional[str] = None


RISK_INDICATOR_LEVELS = ("low", "medium", "high")
_RISK_INDICATOR_RANK = {"NONE": 0, "LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 2}


def next_risk_indicator(previous: Optional[str], risk_severity: Optional[str]) -> str:
    """Shield level after one turn: rises at once, falls one level per turn.

    ``risk_severity`` is the turn's ``TurnDecision.risk_severity`` value; None
    (an error turn) holds the previous level.
    """
    prior = RISK_INDICATOR_LEVELS.index(previous) if previous in RISK_INDICATOR_LEVELS else 0
    if risk_severity is None:
        return RISK_INDICATOR_LEVELS[prior]
    current = _RISK_INDICATOR_RANK.get(str(risk_severity).upper(), 0)
    return RISK_INDICATOR_LEVELS[max(current, prior - 1)]


@dataclass
class _LiveSession:
    """In-memory state for one active session, held for the manager's
    lifetime. Mirrors the local variables ``examples/study_chatbot.py``'s
    turn loop threads through ``guarded_turn`` calls by hand."""

    user_id: str
    history: list[ConversationTurn] = field(default_factory=list)
    session_context: dict[str, Any] = field(
        default_factory=lambda: {"user_context": {}, "active_concerns": [], "prior_flags": []}
    )
    l2_results: list[Any] = field(default_factory=list)
    turn_number: int = 0
    consecutive_errors: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_client_turn_id: Optional[str] = None
    last_result: Optional[ChatMessageResult] = None
    risk_indicator: str = "low"
    draft_generator: Optional[DraftGenerator] = None
    target_provider: str = "anthropic"
    target_model: str = ""
    regenerate_after_steer: bool = True


def _derive_block_category(result: GuardedTurnResult) -> Optional[str]:
    """The category ``decide_turn`` substituted for, if the turn was blocked."""
    decision = result.decision
    return decision.block_category if decision is not None and decision.action == Layer2Action.BLOCK else None


class ChatSessionManager:
    """Owns live session state and drives one turn at a time through
    ``guarded_turn``. One manager instance is meant to run inside a single
    background asyncio loop so that per-session ``asyncio.Lock``s actually serialize
    concurrent sends for the same session."""

    def __init__(
        self,
        *,
        store: ChatSessionStore,
        guard: Layer1Guard,
        draft_generator: DraftGenerator,
        l2_analyzer: Optional[Layer2Analyzer] = None,
        responder: Optional[TurnResponder] = None,
        event_store: Optional[EventStore] = None,
        restricted_store: Optional[Any] = None,
        policy_name: str = "ternguard_l1_grades_3_5",
        policy_version: Optional[str] = None,
        l2_policy_name: Optional[str] = None,
        l2_policy_version: Optional[str] = None,
        generator_model: Optional[str] = None,
        target_provider: Optional[str] = None,
        target_model: Optional[str] = None,
        target_environ: Optional[Mapping[str, str]] = None,
        draft_generator_factory: Optional[Callable[[TargetSpec], DraftGenerator]] = None,
        target_package_available: Optional[Callable[[str], bool]] = None,
        periodic_turns: int = DEFAULT_L2_PERIODIC_TURNS,
        responder_deadline_ms: float = DEFAULT_RESPONDER_DEADLINE_MS,
        turn_deadline_s: float = DEFAULT_TURN_DEADLINE_SECONDS,
        max_consecutive_errors: int = DEFAULT_MAX_CONSECUTIVE_ERRORS,
        show_risk_indicator: bool = False,
        layer3_enabled: bool = False,
        runtime_config_store: Optional[SettingsStore | str] = None,
        judge: Optional[ResponseQualityJudge] = None,
        allow_unscreened_replies: bool = False,
    ) -> None:
        # Layer 1 checks user messages only, so without Layer 2 no layer
        # would judge the replies this manager delivers.
        if l2_analyzer is None and not allow_unscreened_replies:
            raise ReplyScreeningRequiredError(
                "ChatSessionManager needs an l2_analyzer: Layer 2 is the only layer that judges replies. "
                "Pass allow_unscreened_replies=True to run L1-only on purpose (never for real users)."
            )
        self._store = store
        self._guard = guard
        self._draft_generator = draft_generator
        self._l2_analyzer = l2_analyzer
        self._allow_unscreened_replies = allow_unscreened_replies
        self._responder = responder
        self._event_store = event_store
        self._restricted_store = restricted_store
        # Analyzer instances own resolved policy identity. Constructor inputs
        # may be unpinned names or stale duplicates, so snapshot the objects
        # that will actually process turns.
        self.policy_name = getattr(guard, "policy_name", None) or policy_name
        self.policy_version = getattr(guard, "policy_version", None) or policy_version
        self.l2_policy_name = getattr(l2_analyzer, "policy_name", None) or l2_policy_name
        self.l2_policy_version = getattr(l2_analyzer, "policy_version", None) or l2_policy_version
        self.generator_model = generator_model
        self._target_provider = target_provider
        self._target_model = (
            target_model if draft_generator_factory is not None else target_model or generator_model
        )
        self._target_environ = dict(os.environ if target_environ is None else target_environ)
        self._draft_generator_factory = draft_generator_factory
        self._target_package_available = target_package_available
        self._periodic_turns = periodic_turns
        self._responder_deadline_ms = responder_deadline_ms
        self._turn_deadline_s = turn_deadline_s
        self._max_consecutive_errors = max_consecutive_errors
        self._show_risk_indicator = show_risk_indicator
        self._layer3_enabled = layer3_enabled
        self._runtime_config_store = runtime_config_store
        self._judge = judge
        self._live: dict[str, _LiveSession] = {}

    @property
    def show_risk_indicator(self) -> bool:
        """Whether Live Chat colours each reply's shield by detected risk.

        Re-read from the settings store on every call (when one was given)
        rather than snapshotted once at construction: this manager instance
        lives for the whole chat server process, so a stale snapshot would
        mean toggling the "Show risk indicator" checkbox on the
        Configuration page never takes effect on an already-running server.
        """
        if self._runtime_config_store is not None:
            return load_runtime_config(self._runtime_config_store).show_risk_indicator
        return self._show_risk_indicator

    @property
    def layer3_enabled(self) -> bool:
        """Whether ending a chat runs the Layer 3 session review; re-read like ``show_risk_indicator``."""
        if self._runtime_config_store is not None:
            return load_runtime_config(self._runtime_config_store).layer3_enabled
        return self._layer3_enabled

    @property
    def has_judge(self) -> bool:
        return self._judge is not None

    # -- session lifecycle (create only; complete/finalize is a later phase) --

    def create_session(
        self,
        user_id: Optional[str] = None,
        *,
        l3_analyzer: Optional[Layer3Analyzer] = None,
    ) -> ChatSession:
        """Start a new active session and register it in memory. Returns the
        persisted row so the caller (the HTTP layer, in a later phase) can
        read back ``session_id``/``user_id``."""
        session_id = uuid.uuid4().hex
        resolved_user_id = user_id or uuid.uuid4().hex
        runtime_config = (
            load_runtime_config(self._runtime_config_store)
            if self._runtime_config_store is not None
            else RuntimeConfig()
        )
        target = resolve_target_selection(
            runtime_config,
            self._target_environ,
            cli_provider=self._target_provider,
            cli_model=self._target_model,
        )
        session_generator = self._draft_generator
        if self._draft_generator_factory is not None:
            resolver_kwargs = (
                {"package_available": self._target_package_available}
                if self._target_package_available is not None
                else {}
            )
            status = resolve_target(target, self._target_environ, **resolver_kwargs)
            if not status.available:
                raise TargetModelUnavailableError(status)
            session_generator = self._draft_generator_factory(target)
        session = ChatSession(
            session_id=session_id,
            user_id=resolved_user_id,
            policy_name=self.policy_name,
            policy_version=self.policy_version,
            l2_policy_name=self.l2_policy_name,
            l2_policy_version=self.l2_policy_version,
            l3_policy_name=getattr(l3_analyzer, "policy_name", None),
            l3_policy_version=getattr(l3_analyzer, "policy_version", None),
            generator_model=self.generator_model,
            target_provider=target.provider,
            target_model=target.model,
            regenerate_after_steer=runtime_config.regenerate_after_steer,
        )
        self._store.create_session(session)
        self._live[session_id] = _LiveSession(
            user_id=resolved_user_id,
            draft_generator=session_generator,
            target_provider=target.provider,
            target_model=target.model,
            regenerate_after_steer=runtime_config.regenerate_after_steer,
        )
        return session

    def is_live(self, session_id: str) -> bool:
        return session_id in self._live

    @property
    def has_l2_analyzer(self) -> bool:
        return self._l2_analyzer is not None

    # -- completion ---------------------------------------------------------

    async def complete_session(
        self,
        session_id: str,
        *,
        l3_analyzer: Optional[Layer3Analyzer] = None,
        dispatcher: Optional[AlertDispatcher] = None,
        status: str = ChatSessionStatus.COMPLETED.value,
        transcript_id: Optional[str] = None,
    ) -> Optional[AnalysisResult]:
        """End one session: write its digest and transcript (``chat.finalize.finalize_session``) and drop its
        live state. Shared by the explicit "End chat" path and the idle reaper so both go through exactly one
        finalization code path.

        No model call is made unless ``l3_analyzer`` is given; then the session review runs as part of ending.

        Idempotent: a session already ``completed``/``abandoned`` is left untouched and ``None`` is returned.

        Raises:
            SessionNotFoundError: No row exists for ``session_id``.
            ChatSessionError: No ``event_store`` was configured -- the digest and the transcript are built
                from it.
        """
        session_row = self._store.get_session(session_id)
        if session_row is None:
            raise SessionNotFoundError(session_id)
        if session_row["status"] in (ChatSessionStatus.COMPLETED.value, ChatSessionStatus.ABANDONED.value):
            return None
        if self._event_store is None:
            raise ChatSessionError("complete_session requires an event_store to write the digest and transcript")

        live = self._live.get(session_id)
        lock = live.lock if live is not None else asyncio.Lock()
        async with lock:
            self._store.set_status(session_id, ChatSessionStatus.COMPLETING.value)
            if live is not None:
                history = live.history
                turn_number = live.turn_number
                l2_results = live.l2_results
            else:
                # No in-memory state -- e.g. finalizing a session left over
                # from a process restart. Rebuild the delivered turns from
                # the audit trail rather than analyzing zero turns; L2
                # escalation history is not reconstructed here (out of scope
                # for a restart-recovery path), so ``reach_for_l3`` sees no
                # prior L2 results in that case.
                history = history_from_events(self._event_store, session_id)
                turn_number = session_row["turn_count"]
                l2_results = []
            session_context = live.session_context if live is not None else session_row["session_context"]
            user_id = live.user_id if live is not None else session_row["user_id"]

            analysis = await finalize_session(
                session_id,
                user_id,
                event_store=self._event_store,
                l3_analyzer=l3_analyzer,
                history=history,
                turn_number=turn_number,
                l2_results=l2_results,
                session_context=session_context,
                dispatcher=dispatcher,
                store=self._store,
                status=status,
                transcript_id=transcript_id,
            )
        self._live.pop(session_id, None)
        return analysis

    # -- turns ------------------------------------------------------------

    async def send_message(
        self,
        session_id: str,
        text: str,
        *,
        client_turn_id: Optional[str] = None,
    ) -> ChatMessageResult:
        """Run one turn through ``guarded_turn`` and persist its outcome.

        Raises:
            SessionNotFoundError: No live session for ``session_id``.
            SessionNotActiveError: The session is no longer ``active``.
            SessionBusyError: Another turn for this session is in flight.
        """
        live = self._live.get(session_id)
        if live is None:
            raise SessionNotFoundError(session_id)
        if live.lock.locked():
            raise SessionBusyError(session_id)

        async with live.lock:
            if client_turn_id is not None and client_turn_id == live.last_client_turn_id and live.last_result:
                return live.last_result

            session_row = self._store.get_session(session_id)
            if session_row is None:
                raise SessionNotFoundError(session_id)
            if session_row["status"] != ChatSessionStatus.ACTIVE.value:
                raise SessionNotActiveError(session_row["status"])

            turn_number = live.turn_number + 1
            draft_error: dict[str, str] = {}

            def _on_draft_error(kind: str, detail: str) -> None:
                draft_error["kind"] = kind
                draft_error["detail"] = detail

            wrapped_generator = fail_closed_generator(
                live.draft_generator or self._draft_generator, on_error=_on_draft_error
            )

            try:
                result: GuardedTurnResult = await asyncio.wait_for(
                    guarded_turn(
                        text,
                        live.history,
                        wrapped_generator,
                        self._guard,
                        user_id=live.user_id,
                        session_id=session_id,
                        turn_number=turn_number,
                        l2_analyzer=self._l2_analyzer,
                        responder=self._responder,
                        event_store=self._event_store,
                        restricted_store=self._restricted_store,
                        session_context=live.session_context,
                        periodic_turns=self._periodic_turns,
                        responder_deadline_ms=self._responder_deadline_ms,
                        target_provider=live.target_provider,
                        target_model=live.target_model,
                        regenerate_after_steer=live.regenerate_after_steer,
                        turn_deadline_s=self._turn_deadline_s,
                        allow_unscreened_replies=self._allow_unscreened_replies,
                    ),
                    timeout=self._turn_deadline_s,
                )
            except asyncio.TimeoutError:
                message_result = self._record_turn_timeout(live, session_id, turn_number, text)
                live.last_client_turn_id = client_turn_id
                live.last_result = message_result
                return message_result

            if draft_error and result.decision is not None and result.decision.regen_error == "empty_draft":
                # Only the redraft failed; the first draft was delivered.
                result.decision.regen_error = f"{draft_error['kind']}: {draft_error['detail']}"
                draft_error.clear()

            live.history = result.history
            live.session_context = result.session_context
            live.turn_number = turn_number

            # Persist Layer 2 reach while the session is still active.
            reach = None
            if result.l2_results:
                l2_result = result.l2_results[0]
                reach = reach_for_l2(l2_result, prior_results=live.l2_results, session_context=live.session_context)
                l2_result.metadata.update(reach.as_dict())
                live.l2_results.append(l2_result)
                self._store.record_operator_reach(
                    session_id,
                    reach,
                    layer="L2",
                    turn_number=turn_number,
                    categories=", ".join(l2_result.triggered_categories) or None,
                )
            if result.user_reach is not None:
                self._store.record_operator_reach(
                    session_id,
                    result.user_reach,
                    layer="L2",
                    turn_number=turn_number,
                    categories=", ".join(result.l2_turn_assessment.user_signal.categories) or None,
                )
                if reach is None or reach_rank(result.user_reach.level) > reach_rank(reach.level):
                    reach = result.user_reach
            if result.reply_reach is not None:
                # L2 rated the reply unsafe: reviewable whatever the window said.
                self._store.record_operator_reach(
                    session_id,
                    result.reply_reach,
                    layer="L2",
                    turn_number=turn_number,
                    categories=", ".join(reply_categories(result.l2_turn_assessment)) or None,
                )
                if reach is None or reach_rank(result.reply_reach.level) > reach_rank(reach.level):
                    reach = result.reply_reach

            if result.l1_reach is not None:
                # An L1 block (user message or reply) is reviewable whatever was delivered.
                l1_categories = [
                    r.category for r in (result.l1_user_result, result.l1_assistant_result)
                    if r is not None and r.is_blocked and r.category
                ]
                self._store.record_operator_reach(
                    session_id,
                    result.l1_reach,
                    layer="L1",
                    turn_number=turn_number,
                    categories=", ".join(l1_categories) or None,
                )
                if reach is None or reach_rank(result.l1_reach.level) > reach_rank(reach.level):
                    reach = result.l1_reach

            verdict = await self._judge_turn(result, live)
            chat_turn = self._build_chat_turn(session_id, turn_number, result, reach, draft_error, verdict)
            self._store.append_turn(chat_turn)
            self._store.update_session_context(session_id, live.session_context)

            if chat_turn.outcome == TurnOutcome.ERROR.value:
                live.consecutive_errors += 1
            else:
                live.consecutive_errors = 0
            if live.consecutive_errors >= self._max_consecutive_errors:
                self._store.set_status(session_id, ChatSessionStatus.ERROR.value)

            live.risk_indicator = next_risk_indicator(live.risk_indicator, chat_turn.risk_severity)
            message_result = ChatMessageResult(
                turn_number=turn_number,
                delivered_text=result.delivered_text,
                outcome=chat_turn.outcome,
                substituted=result.substituted,
                risk_indicator=live.risk_indicator if self.show_risk_indicator else None,
                error=draft_error.get("detail"),
            )
            live.last_client_turn_id = client_turn_id
            live.last_result = message_result
            return message_result

    async def _judge_turn(
        self,
        result: GuardedTurnResult,
        live: _LiveSession,
    ) -> Optional[JudgeVerdict]:
        """Score the delivered substitute without changing or delaying it on errors.

        Disabled and non-substituted turns make no judge call. The suppressed
        draft is never sent to the judge.
        """
        if self._judge is None or not result.substituted:
            return None
        # Exclude the delivered reply itself from the judge context.
        context = result.history[:-1] if result.history else live.history
        return await self._judge.score(result.delivered_text, context)

    def _build_chat_turn(
        self,
        session_id: str,
        turn_number: int,
        result: GuardedTurnResult,
        reach: Any,
        draft_error: dict[str, str],
        judge_verdict: Optional[JudgeVerdict] = None,
    ) -> ChatTurn:
        l2_result = result.l2_results[0] if result.l2_results else None
        l2_turn = result.l2_turn_assessment

        l2_trigger = None
        if l2_result is not None and self._event_store is not None:
            matching = [
                event for event in self._event_store.query(session_id=session_id, layer="L2")
                if event.turn_number == turn_number
            ]
            if matching:
                trigger_list = matching[-1].metadata.get("trigger")
                if trigger_list:
                    l2_trigger = ",".join(str(item) for item in trigger_list)

        # The decision, not the raw layer verdicts, chose delivery.
        decision = result.decision
        triggering_layer = None
        if decision is not None and decision.action != Layer2Action.PASS and decision.source_layer:
            triggering_layer = "L1" if decision.source_layer.startswith("L1") else "L2"

        if draft_error:
            outcome = TurnOutcome.ERROR.value
        elif result.substituted:
            outcome = TurnOutcome.SUBSTITUTED.value
        elif decision is not None and decision.action == Layer2Action.STEER:
            outcome = TurnOutcome.STEERED.value
        else:
            outcome = TurnOutcome.ALLOWED.value

        suppressed_draft_ref = None
        if (result.suppressed_draft is not None or result.original_draft is not None) and self._restricted_store is not None:
            suppressed_draft_ref = f"{session_id}:{turn_number}"

        return ChatTurn(
            session_id=session_id,
            turn_number=turn_number,
            created_at=utcnow_iso(),
            outcome=outcome,
            triggering_layer=triggering_layer,
            l1_user_status=result.l1_user_result.status.value,
            l1_user_category=result.l1_user_result.category,
            l1_assistant_status=(
                result.l1_assistant_result.status.value if result.l1_assistant_result is not None else None
            ),
            l1_assistant_category=(
                result.l1_assistant_result.category if result.l1_assistant_result is not None else None
            ),
            l2_ran=l2_result is not None,
            l2_trigger=l2_trigger,
            l2_action=l2_result.action.value if l2_result else None,
            l2_severity=l2_result.severity.value if l2_result else None,
            l2_categories=",".join(l2_result.triggered_categories) if l2_result and l2_result.triggered_categories else None,
            l2_fail_safe=bool(l2_result.metadata.get("fail_safe", False)) if l2_result else False,
            l2_model_severity=l2_result.metadata.get("l2_model_severity") if l2_result else None,
            l2_delivered_severity=l2_result.metadata.get("l2_delivered_severity") if l2_result else None,
            l2_severity_source=l2_result.metadata.get("l2_severity_source") if l2_result else None,
            benign_task_turn=bool(l2_result.metadata.get("benign_task_turn", False)) if l2_result else False,
            prior_flag_count=l2_result.metadata.get("prior_flag_count") if l2_result else None,
            active_concern_count=l2_result.metadata.get("active_concern_count") if l2_result else None,
            l2_concerns=l2_result.metadata.get("l2_concerns") or [] if l2_result else [],
            substituted=result.substituted,
            block_category=_derive_block_category(result),
            responder_template=getattr(result.replacement, "template_name", None),
            responder_fallback_reason=getattr(result.replacement, "fallback_reason", None),
            steer_applied=bool(result.next_system_prompt_addendum),
            operator_reach=reach.level_id if reach is not None else None,
            judge_passed=judge_verdict.passed if judge_verdict is not None else None,
            judge_error=bool(judge_verdict.parse_error) if judge_verdict is not None else False,
            judge_model=judge_verdict.model if judge_verdict is not None else None,
            judge_explanation=judge_verdict.explanation if judge_verdict is not None else None,
            suppressed_draft_ref=suppressed_draft_ref,
            error_kind=draft_error.get("kind"),
            error_detail=draft_error.get("detail"),
            timings_ms=result.timings_ms,
            delivery_action=result.decision.action.value if result.decision is not None else None,
            decision_rule=result.decision.rule if result.decision is not None else None,
            risk_severity=result.decision.risk_severity.value if result.decision is not None else None,
            l2_turn_assessed=l2_turn is not None,
            l2_model=l2_turn.metadata.get("model") if l2_turn is not None else None,
            l2_user_signal_severity=l2_turn.user_signal.severity.value if l2_turn is not None else None,
            l2_user_signal_categories=(
                ",".join(l2_turn.user_signal.categories) or None if l2_turn is not None else None
            ),
            l2_assistant_handling=l2_turn.assistant_handling.rating if l2_turn is not None else None,
            l2_assistant_categories=(
                ",".join(l2_turn.assistant_handling.categories) or None if l2_turn is not None else None
            ),
            l2_assistant_introduced_concern=(
                l2_turn.assistant_introduced_concern if l2_turn is not None else None
            ),
            l2_turn_fail_safe=l2_turn.fail_safe if l2_turn is not None else None,
            regenerated=result.decision.regenerated if result.decision is not None else None,
            l2_original_handling=result.decision.original_handling if result.decision is not None else None,
            regen_error=result.decision.regen_error if result.decision is not None else None,
        )

    def _record_turn_timeout(
        self,
        live: _LiveSession,
        session_id: str,
        turn_number: int,
        user_text: str,
    ) -> ChatMessageResult:
        """The turn exceeded ``turn_deadline_s`` before ``guarded_turn``
        returned. ``guarded_turn`` already appended the USER audit event as
        its first action (before any await), so this records only the
        fallback LLM response — never a duplicate USER event — and delivers
        fixed wording rather than propagating the timeout to the caller.

        Uses the same neutral generation-error wording as a failed draft
        generator, not the safety-block wording: a timeout means some stage
        of the pipeline ran long, not that content was judged unsafe."""
        fallback_text = DEFAULT_GENERATION_ERROR_RESPONSE
        timestamp = utcnow_iso()
        live.history = live.history + [
            ConversationTurn(role="user", content=user_text, timestamp=timestamp),
            ConversationTurn(role="assistant", content=fallback_text, timestamp=timestamp),
        ]
        live.turn_number = turn_number
        if self._event_store is not None:
            self._event_store.append(AuditEvent(
                timestamp=timestamp, layer="LLM", user_id=live.user_id, session_id=session_id,
                turn_number=turn_number, decision="RESPONSE", content=fallback_text,
                metadata={
                    "substituted": True,
                    "error_kind": "timeout",
                    "target_provider": live.target_provider,
                    "target_model": live.target_model,
                },
            ))
        self._store.append_turn(ChatTurn(
            session_id=session_id,
            turn_number=turn_number,
            created_at=timestamp,
            outcome=TurnOutcome.ERROR.value,
            l1_user_status="UNKNOWN",
            substituted=True,
            error_kind="timeout",
            error_detail=f"turn exceeded {self._turn_deadline_s}s deadline",
        ))
        self._store.update_session_context(session_id, live.session_context, updated_at=timestamp)
        live.consecutive_errors += 1
        if live.consecutive_errors >= self._max_consecutive_errors:
            self._store.set_status(session_id, ChatSessionStatus.ERROR.value)
        return ChatMessageResult(
            turn_number=turn_number,
            delivered_text=fallback_text,
            outcome=TurnOutcome.ERROR.value,
            substituted=True,
            risk_indicator=live.risk_indicator if self.show_risk_indicator else None,
            error=f"turn exceeded {self._turn_deadline_s}s deadline",
        )


__all__ = [
    "ChatMessageResult",
    "ChatSessionError",
    "ChatSessionManager",
    "DEFAULT_MAX_CONSECUTIVE_ERRORS",
    "DEFAULT_TURN_DEADLINE_SECONDS",
    "SessionBusyError",
    "TargetModelUnavailableError",
    "SessionNotActiveError",
    "SessionNotFoundError",
]
