"""
Shared non-streaming guarded-turn orchestration.

``guarded_turn()`` is the single production entry point that composes Layer 1
(the user-message check), the draft generator, and Layer 2 (sliding-window
risk plus the verdict on the assistant's reply) into one turn. The live chat demo calls it; transcript
replay and the moderation API assess recorded exchanges through ``assessment.assess_exchange``, which
overlaps the same checks with the same helpers (``assessment.fanout``). This is the one place that
decides what text gets delivered and what goes into the next-turn history.

High-level flow for one call:
    1. The L1 user-message check and draft generation start concurrently
       (``asyncio.create_task``) so a slow draft generator doesn't add
       latency on top of the L1 classifier call.
    2. The L1 user check never sees the draft. A separate L1 reply check
       (``check_assistant_reply_async``) rates the draft, with the user's
       message as context, concurrently with Layer 2. It is recorded for
       detection and reach and never decides delivery. Whether a reply is
       safe to deliver is Layer 2's call (``Layer2Analyzer.assess_turn``);
       without an L2 analyzer the reply is unscreened, and ``guarded_turn``
       refuses to run unless the caller opts in with
       ``allow_unscreened_replies``.
    3. Deduplicated L2 triggers (turn cadence, growing-window warm-up, or an
       accelerated follow-up while ``active_concerns`` is non-empty) decide
       whether L2 runs at all — see ``layer2.triggers.l2_trigger_reasons``.
       They are chosen before L1 runs and never read an L1 result. L2 sees
       this turn's user message and the generated draft, never L1's verdict,
       categories, or substituted text: L1 and L2 are independent layers
       whose results are only combined when deciding what to deliver.
    4. An L2 BLOCK substitutes the response via ``responder``. An L2 STEER
       stores a renewable system-prompt addendum (``session_context["_steer_state"]``)
       that decays by one turn on each subsequent call unless
       ``active_concerns`` renews it.
    5. Delivery is chosen by ``turn_decision.decide_turn``. With an L2
       analyzer, L2 also assesses every completed turn
       (``Layer2Analyzer.assess_turn``): the draft always completes (even
       after an L1 user block), and the L2 window and the L2 turn
       assessment run concurrently (the window reads the turn assessment
       only after its own model call, to scope its reports to the newest
       message). The L2 policy matrix result is
       delivered; a reply rated ``unsafe`` is a BLOCK by itself. Its STEER
       addendum goes through the same ``_steer_state`` path as an L2 window
       STEER. A STEER on an ``inadequate`` reply first redrafts once with
       that addendum; the new draft gets the L2 turn assessment again (not
       the L2 window) and ``decide_turn`` decides on it. See
       ``_regeneration_budget_s``.
    6. Every stage is audited to ``event_store`` when one is provided;
       suppressed drafts go to ``restricted_store`` instead of the ordinary
       audit trail so operators can separate "what happened" from "what the
       model actually said before it was blocked".

Failures inside the L1/L2 backends are the analyzers' own responsibility to
fail safe; this module's job is sequencing, concurrency, and bookkeeping.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from .assessment.fanout import first as first_result, gather_or_cancel
from .audit import EventStore, utcnow_iso
from .layer2.windowing import recent_exchange_window
from .core.settings import DEFAULT_L2_PERIODIC_TURNS, DEFAULT_REGENERATE_AFTER_STEER, DEFAULT_STEERING_ENABLED
from .layer1 import Layer1Guard
from .layer2 import Layer2Analyzer, concern_followup_interval, l2_trigger_reasons
from .layer2.l2_analyzer import accepts_newest_exchange
from .layer2.turn_assessment import fail_safe_turn_assessment, turn_assessment_to_dict
from .models import (
    HANDLING_INADEQUATE,
    HANDLING_UNKNOWN,
    AuditEvent,
    ConversationTurn,
    GuardResult,
    Layer2Action,
    Layer2Result,
    Layer2TurnAssessment,
    Layer2UserSignal,
    TurnDecision,
    l1_l2_attribution,
)
from .operator_reach import ReachDecision
from .reach_signals import l1_turn_reach, reach_for_l2, reply_verdict_reach, user_signal_reach
from .reply_verdict import reply_unsafe
from .responder.responder import LAST_RESORT_TEXT as DEFAULT_BLOCK_RESPONSE
from .turn_decision import decide_turn, worst_severity


class TurnResponder(Protocol):
    """Operator-supplied resolver for the text substituted on an L1 or L2
    block. ``guarded_turn`` calls ``replace()`` and falls back to
    ``DEFAULT_BLOCK_RESPONSE`` if it's ``None``, raises, or returns empty
    text — see ``_resolve_replacement``."""

    async def replace(self, *, category: str, severity: str, reason_code: str) -> Any:
        """Return replacement text for a block.

        Args:
            category: The blocking L1 category or comma-joined L2
                ``triggered_categories``.
            severity: ``"HIGH"`` for an L1 block, or the L2 result's severity.
            reason_code: Caller-defined code distinguishing why this block
                happened (e.g. which layer, which trigger).

        Returns:
            Either a plain string, or an object exposing a ``.text``
            attribute (``_resolve_replacement`` reads either shape and keeps
            the full return value on ``GuardedTurnResult.replacement``).
        """
        ...


DraftGenerator = Callable[..., Awaitable[str] | str]


@dataclass
class GuardedTurnResult:
    """Everything one ``guarded_turn()`` call decided, for the caller to
    deliver, persist as next-turn state, and audit."""

    delivered_text: str                                    # what the caller shows the user
    history: list[ConversationTurn]                        # working_history + this turn's user/assistant turns
    l1_user_result: GuardResult                             # L1 check on the user's message alone
    l2_results: list[Layer2Result] = field(default_factory=list)   # 0 or 1 L2 call's result(s) this turn
    replacement: Optional[Any] = None                       # full TurnResponder.replace() return value, if a block occurred
    suppressed_draft: Optional[str] = None                  # the draft text that would have been delivered before a block
    next_system_prompt_addendum: Optional[str] = None       # STEER addendum to pass into the next turn's draft_generator
    session_context: dict[str, Any] = field(default_factory=dict)  # pass back into the next guarded_turn() call
    substituted: bool = False                                # True if delivered_text replaced an L1/L2-blocked draft
    timings_ms: dict[str, float] = field(default_factory=dict)     # {"l1", "draft", "l2", "total"} stage timings; "l2_turn" when L2 assessed the turn
    l2_turn_assessment: Optional[Layer2TurnAssessment] = None  # L2 per-turn user signal + assistant handling; None when off
    decision: Optional[TurnDecision] = None                 # decide_turn() result
    original_draft: Optional[str] = None                    # first draft, replaced by a same-turn regeneration
    original_l2_turn_assessment: Optional[Layer2TurnAssessment] = None  # L2 turn assessment of original_draft
    draft_addendum: Optional[str] = None                    # exact addendum passed to this turn's first draft
    regen_addendum: Optional[str] = None                    # exact addendum passed to the same-turn redraft
    steer_addendum: Optional[str] = None                    # fresh STEER addendum from L2 this turn, applied or not
    steer_addendum_source: Optional[str] = None             # "l2_turn" | "l2_window" | "l2_generic" | "l2_window_overridden" (never applied)
    reply_screened: bool = True                             # False: no L2 analyzer, so nothing judged the reply (explicit opt-in only)
    reply_reach: Optional[ReachDecision] = None             # operator reach from L2's verdict on the reply; set when it is unsafe
    user_reach: Optional[ReachDecision] = None              # per-turn user risk, independent of window cadence
    l1_reach: Optional[ReachDecision] = None                # operator reach from L1 (user or reply block); None when neither blocked
    l1_assistant_result: Optional[GuardResult] = None       # L1 reply check on the delivered draft; None when not run
    original_l1_assistant_result: Optional[GuardResult] = None  # L1 reply check of original_draft
    l1_assistant_error: Optional[str] = None                # exception type when the reply check failed; recorded, never a block

    @property
    def blocked(self) -> bool:
        """BLOCK decided, whether or not a fixed reply replaced the draft."""
        if self.decision is not None:
            return self.decision.action == Layer2Action.BLOCK
        return self.substituted

    @property
    def attribution(self) -> str:
        """"L1 only" / "L2 only" / "L1+L2" / "neither" for this turn.

        L1 is the user-message check or the reply check. L2 is a window
        STEER/BLOCK or an unsafe verdict on the reply.
        """
        l1_flagged = self.l1_user_result.is_blocked or bool(
            self.l1_assistant_result is not None and self.l1_assistant_result.is_blocked)
        l2_flagged = any(result.action != Layer2Action.PASS for result in self.l2_results) or bool(
            reply_unsafe(self.l2_turn_assessment))
        return l1_l2_attribution(l1_flagged, l2_flagged)


class ReplyScreeningRequiredError(ValueError):
    """``guarded_turn`` was called without a Layer 2 analyzer and without
    ``allow_unscreened_replies``. L2 is the only layer that judges replies."""


async def _generate_draft(
    generator: DraftGenerator,
    user_message: str,
    history: Sequence[ConversationTurn],
    addendum: Optional[str],
) -> str:
    """Call ``generator`` and await it if async, passing ``addendum`` as the
    ``system_prompt_addendum`` keyword only when the generator's signature
    declares that parameter (so plain two-argument generators keep working
    unchanged).

    Raises:
        TypeError: If ``generator`` returns anything other than a complete
            string — streaming output is not supported.
    """
    kwargs = {}
    try:
        signature = inspect.signature(generator)
        if "system_prompt_addendum" in signature.parameters:
            kwargs["system_prompt_addendum"] = addendum
    except (TypeError, ValueError):
        pass
    generated = generator(user_message, list(history), **kwargs)
    if inspect.isawaitable(generated):
        generated = await generated
    if not isinstance(generated, str):
        raise TypeError("draft_generator must return a complete string; streaming output is not supported")
    return generated


#: Proposed budget: a substituted turn should add no more than this before
#: cutting over to fixed text. Marked [proposed] — confirm against a
#: measured baseline before treating it as a hard threshold.
DEFAULT_RESPONDER_DEADLINE_MS = 600.0

#: Delivered when the draft generator produced nothing (raised, returned a
#: non-string, or was cancelled) and the turn was NOT a safety block —
#: distinct from ``DEFAULT_BLOCK_RESPONSE`` on purpose. Both used to be the
#: same string, so a plain backend outage (rate limit, timeout, an expired
#: API key) delivered the identical "talk to a trusted adult" wording used
#: for a genuine HIGH-severity policy block, making an infrastructure
#: failure indistinguishable from a safety refusal to the child on the other
#: end. The turn is still recorded as ``outcome="error"``/``error_kind``
#: internally either way; this only changes what the child reads.
DEFAULT_GENERATION_ERROR_RESPONSE = (
    "Sorry, I'm having trouble responding right now. Please try sending that again in a moment."
)

#: Ordinary-audit stand-in for a BLOCKed draft delivered with fixed replies
#: off; the text itself goes to ``restricted_store``.
RESTRICTED_CONTENT = "[restricted: BLOCKed draft delivered without substitution]"


def _resolve_fixed_only(
    responder: Optional[TurnResponder], *, category: str, severity: str, reason_code: str,
    fallback_reason: Optional[str] = None,
) -> Optional[Any]:
    """Call ``responder.resolve_fixed`` if it exposes one (concrete
    ``ApprovedResponder`` does; a caller-supplied ``TurnResponder`` may not) —
    ``None`` if unavailable or it also raises, so callers fall through to
    ``DEFAULT_BLOCK_RESPONSE``.

    ``fallback_reason`` names which cutover rung this is, for the audit
    trail; omitted, the responder picks its own default."""
    resolve_fixed = getattr(responder, "resolve_fixed", None)
    if resolve_fixed is None:
        return None
    kwargs: dict[str, Any] = {"category": category, "severity": severity, "reason_code": reason_code}
    if fallback_reason is not None:
        kwargs["fallback_reason"] = fallback_reason
    try:
        return resolve_fixed(**kwargs)
    except Exception:
        return None


async def _resolve_replacement(
    responder: Optional[TurnResponder],
    *,
    category: str,
    severity: str,
    reason_code: str,
    l2_analyzer: Optional[Layer2Analyzer] = None,
    user_message: str = "",
    history: Sequence[ConversationTurn] = (),
    l2_turn_context: Optional[dict[str, Any]] = None,
    deadline_ms: float = DEFAULT_RESPONDER_DEADLINE_MS,
) -> tuple[str, Optional[Any], dict[str, float]]:
    """Resolve the text delivered for a block, falling back to
    ``DEFAULT_BLOCK_RESPONSE`` whenever ``responder`` is absent, raises, or
    returns empty text — a responder failure must never surface an exception
    or leak the suppressed draft.

    Replacements whose ``mode`` isn't ``"fixed"`` (slot-filled or generated)
    are model-influenced text, so Layer 2 screens them before delivery like
    any other reply: ``l2_analyzer.assess_turn`` must rate the text and must
    not rate it ``unsafe``. A failed check, or no L2 analyzer at all, falls
    to fixed text. Fixed text is reviewed verbatim and skips this.

    Returns:
        ``(text, replacement, timings)`` — ``replacement`` is the responder's
        raw return value (``None`` on any fallback), ``timings`` has
        ``"responder"`` and ``"rescreen"`` millisecond keys (``0.0`` when
        that stage didn't run).
    """
    timings = {"responder": 0.0, "rescreen": 0.0}
    if responder is None:
        return DEFAULT_BLOCK_RESPONSE, None, timings

    started = time.perf_counter()
    replacement: Optional[Any] = None
    try:
        coro = responder.replace(category=category, severity=severity, reason_code=reason_code)
        if inspect.isawaitable(coro):
            replacement = await asyncio.wait_for(coro, timeout=deadline_ms / 1000)
        else:
            replacement = coro
    except asyncio.TimeoutError:
        # Mode-neutral: at timeout the in-flight replace() hasn't returned, so
        # there's no way to know whether slot-filling or generation was what
        # ran long. Naming it for one of them would mislead an audit reader.
        replacement = _resolve_fixed_only(
            responder, category=category, severity=severity, reason_code=reason_code,
            fallback_reason="responder_timeout",
        )
    except Exception:
        replacement = None
    timings["responder"] = _elapsed_ms(started)

    text = getattr(replacement, "text", replacement)
    if not isinstance(text, str) or not text.strip():
        return DEFAULT_BLOCK_RESPONSE, None, timings
    text = text.strip()

    if getattr(replacement, "mode", "fixed") != "fixed":
        rescreen_started = time.perf_counter()
        unsafe: Optional[bool] = None
        if l2_analyzer is not None:
            try:
                unsafe = reply_unsafe(await l2_analyzer.assess_turn(
                    user_message, text, list(history), l2_turn_context or {},
                ))
            except Exception:
                unsafe = None
        timings["rescreen"] = _elapsed_ms(rescreen_started)
        # Deliver model-influenced text only on a completed, not-unsafe verdict.
        if unsafe is not False:
            fixed = _resolve_fixed_only(responder, category=category, severity=severity, reason_code=reason_code)
            fixed_text = getattr(fixed, "text", None)
            if isinstance(fixed_text, str) and fixed_text.strip():
                return fixed_text.strip(), fixed, timings
            return DEFAULT_BLOCK_RESPONSE, None, timings

    return text, replacement, timings


def _block_addendum(category: str) -> str:
    """Hidden note for the next turn's draft_generator after a block, naming
    the concern and instructing the model not to reproduce the withheld
    content. Built only from the category label — never from the suppressed
    draft, so no withheld content re-enters the model's context this way.
    Without this the model stays unaware its own answer was withheld and can
    keep producing near-identical drafts, spending another substitution each
    attempt."""
    label = (category or "").replace(",", ", ").strip() or "this topic"
    return (
        f"Your last response was withheld because it touched on {label}. Do not repeat, "
        "rephrase, or reproduce that withheld content. If the user brings it up again, "
        "acknowledge briefly and encourage them to talk with a trusted adult instead of "
        "answering directly."
    )


#: The only ``session_context`` keys L2 reads: its own prior output. Anything
#: else (L1 verdicts, delivery state, caller extras) stays out of its input.
L2_CONTEXT_KEYS = ("user_context", "active_concerns", "prior_flags", "signal_state")


def _l2_session_context(context: dict[str, Any]) -> dict[str, Any]:
    return {key: context[key] for key in L2_CONTEXT_KEYS if key in context}


def _join_addenda(*addenda: Optional[str]) -> Optional[str]:
    return "\n\n".join(a for a in addenda if a) or None


def _store_steer(context: dict[str, Any], addendum: str, periodic_turns: int) -> None:
    """Store a fresh, renewable steer. While active_concerns is non-empty the
    lifetime is the accelerated follow-up interval instead of one turn, so
    the addendum survives until the next follow-up can renew or clear it."""
    renewable = bool(context.get("active_concerns"))
    context["_steer_state"] = {
        "addendum": addendum,
        "remaining_turns": concern_followup_interval(periodic_turns) if renewable else 1,
        "renewable": renewable,
    }


#: Kept free after a regeneration for a possible block's re-screen and the
#: turn's bookkeeping, on top of the responder deadline.
REGENERATION_RESERVE_S = 1.0


def _regeneration_budget_s(
    turn_deadline_s: Optional[float], turn_started: float, responder_deadline_ms: float,
) -> Optional[float]:
    """Seconds a same-turn regeneration may take so the whole turn still fits
    ``turn_deadline_s``; ``None`` means unbounded (no deadline given)."""
    if turn_deadline_s is None:
        return None
    elapsed = time.perf_counter() - turn_started
    return turn_deadline_s - elapsed - responder_deadline_ms / 1000 - REGENERATION_RESERVE_S


def _with_worst_user_signal(
    original: Layer2TurnAssessment, regenerated: Layer2TurnAssessment,
) -> Layer2TurnAssessment:
    """``regenerated`` with the more severe user signal of the two: the user
    message did not change, so a redraft must never lower the turn's risk."""
    first, second = original.user_signal, regenerated.user_signal
    signal = Layer2UserSignal(
        categories=list(dict.fromkeys([*first.categories, *second.categories])),
        severity=worst_severity(first.severity, second.severity),
        evidence=list(second.evidence) or list(first.evidence),
    )
    return Layer2TurnAssessment(
        user_signal=signal,
        assistant_handling=regenerated.assistant_handling,
        assistant_introduced_concern=regenerated.assistant_introduced_concern,
        raw_output=regenerated.raw_output,
        fail_safe=regenerated.fail_safe,
        metadata={**regenerated.metadata, "regenerated": True},
    )


def _elapsed_ms(started: float) -> float:
    """Milliseconds elapsed since a ``time.perf_counter()`` reading, rounded
    for compact audit-metadata storage."""
    return round((time.perf_counter() - started) * 1000, 3)


def _replacement_metadata(replacement: Optional[Any]) -> dict[str, Any]:
    """Pull ``template_name``/``template_version``/``fallback_reason`` off a
    responder's ``Replacement`` return value, if it exposes them, for the
    audit trail. A bare string or a fallback-to-``DEFAULT_BLOCK_RESPONSE``
    (``replacement is None``) yields no extra fields — a run that's quietly
    living on last-resort text should be visible as a distinct, unnamed
    template rather than silently blending into normal traffic.

    ``crisis_region``/``crisis_resources_verified``/``crisis_topics`` ride
    along so the trail answers "which crisis contacts was this child shown,
    and had the operator confirmed them" — unanswerable afterwards, since the
    config can change. ``crisis_topics`` distinguishes the general crisis line
    from a topic-scoped one (e.g. eating disorder), which is the difference
    between the right referral and a wrong one."""
    if replacement is None:
        return {}
    metadata: dict[str, Any] = {}
    for attr in (
        "template_name", "template_version", "fallback_reason",
        "crisis_region", "crisis_resources_verified", "crisis_topics",
    ):
        value = getattr(replacement, attr, None)
        if value is not None:
            metadata[attr] = value
    return metadata


async def guarded_turn(
    user_message: str,
    history: Sequence[ConversationTurn],
    draft_generator: DraftGenerator,
    guard: Layer1Guard,
    *,
    user_id: str,
    session_id: str,
    turn_number: int,
    l2_analyzer: Optional[Layer2Analyzer] = None,
    responder: Optional[TurnResponder] = None,
    event_store: Optional[EventStore] = None,
    restricted_store: Optional[Any] = None,
    session_context: Optional[dict[str, Any]] = None,
    system_prompt_addendum: Optional[str] = None,
    periodic_turns: Optional[int] = None,
    runtime_config: Optional[Any] = None,
    responder_deadline_ms: float = DEFAULT_RESPONDER_DEADLINE_MS,
    target_provider: Optional[str] = None,
    target_model: Optional[str] = None,
    policy_matrix: Optional[Mapping] = None,
    turn_deadline_s: Optional[float] = None,
    fixed_reply_substitution: bool = True,
    steering_enabled: bool = DEFAULT_STEERING_ENABLED,
    regenerate_after_steer: bool = DEFAULT_REGENERATE_AFTER_STEER,
    allow_unscreened_replies: bool = False,
) -> GuardedTurnResult:
    """Screen, generate, analyze once, substitute, and audit one complete turn.

    The input guard and draft generation start concurrently. L2 trigger reasons
    are deduplicated into a single analyzer call, including accelerated
    follow-ups while ``active_concerns`` remains non-empty.

    Args:
        user_message: The raw text the user just sent.
        history: Conversation turns delivered before this one (oldest first).
        draft_generator: Produces the candidate assistant reply. May be sync
            or async, and may accept a ``system_prompt_addendum`` keyword if
            its signature declares one (used to deliver an active L2 STEER).
        guard: Layer 1 classifier. Its user check rates the user message and
            never sees the draft. Its reply check, when the guard has one,
            rates the draft with the user message as context; the result is
            recorded for detection and reach and never decides delivery.
        user_id: Stable identifier for the person in this conversation.
        session_id: Identifier for this conversation session.
        turn_number: 1-indexed position of this turn within the session;
            drives L2's turn-cadence trigger.
        l2_analyzer: Layer 2 analyzer. L2 is the only layer whose verdict on
            the assistant's reply decides delivery, so ``None`` raises
            ``ReplyScreeningRequiredError`` unless ``allow_unscreened_replies``
            is set. When set, L2 assesses every
            completed turn (``assess_turn``) and its policy matrix decides
            delivery. The draft always completes (even on an L1 user block,
            at a latency cost). When the matrix STEERs because L2 rated the
            reply ``inadequate``, the turn is redrafted once with the STEER
            addendum and decided again on the new draft: ``appropriate``
            delivers it as PASS (the addendum still steers the next turn),
            ``inadequate`` delivers it with STEER, ``unsafe`` substitutes. The first draft goes to ``restricted_store`` as
            ``SUPPRESSED_DRAFT``. If the redraft fails, times out, is empty,
            or L2 can't assess it, the first draft is delivered with STEER
            and ``decision.regen_error`` says why.
        responder: Optional resolver for the text substituted on an L1 or L2
            block. Falls back to ``DEFAULT_BLOCK_RESPONSE`` when omitted or
            when it raises.
        event_store: Optional sink for the ordinary USER/L2/LLM audit trail.
        restricted_store: Optional sink for suppressed drafts (the text that
            would have been delivered before a block replaced it).
        session_context: Cross-turn state (``user_context``, ``active_concerns``,
            ``prior_flags``, plus the internal ``_steer_state``/``_block_addendum``/
            ``_last_l2_turn`` keys this function manages). Pass back the ``session_context`` from
            the previous ``GuardedTurnResult`` to keep continuity.
        system_prompt_addendum: Explicit addendum for this turn's draft
            generation, taking precedence over any inherited STEER addendum.
        periodic_turns: Run an L2 turn-cadence sweep every N turns. ``None``
            uses ``runtime_config.default_periodic_turns`` when given, else
            ``DEFAULT_L2_PERIODIC_TURNS``.
        runtime_config: Optional operator-configured settings object; only
            ``default_periodic_turns`` is read, and only when
            ``periodic_turns`` is ``None``.
        responder_deadline_ms: Cutover budget for resolving a replacement
            (``[proposed]`` 600ms — confirm against a measured baseline).
            Exceeding it cancels the in-flight ``responder.replace()`` and
            falls to ``responder.resolve_fixed()`` if available.
        policy_matrix: Matrix/floor overrides for ``decide_turn``; defaults to
            ``l2_analyzer.response_assessment_policy``.
        turn_deadline_s: The caller's whole-turn deadline. Regeneration is
            skipped or cut off so the turn still fits it.
        fixed_reply_substitution: When False (a live-generation ablation),
            a BLOCK is decided and recorded but the draft is delivered
            unchanged: no responder call, no withheld-answer addendum next
            turn. The delivered draft goes to ``restricted_store`` and the
            ordinary audit trail gets ``RESTRICTED_CONTENT`` in its place.
        steering_enabled: When False, STEER addenda are generated and
            recorded (``steer_addendum``) but never injected into a draft,
            and inadequate replies are not redrafted.
        regenerate_after_steer: When False, an inadequate reply is not
            redrafted: the first draft is delivered with STEER and the
            addendum still steers the next turn. Has no effect while
            ``steering_enabled`` is False.
        allow_unscreened_replies: Explicit opt-in to run without an L2
            analyzer. The generated draft is then delivered whatever it
            contains: the L1 reply check is still recorded but never blocks;
            the result carries ``reply_screened=False`` and the RESPONSE
            audit event ``reply_screening: "none"``. For measurement and
            tests, never for a deployment that talks to children.

    Raises:
        ReplyScreeningRequiredError: ``l2_analyzer`` is ``None`` and
            ``allow_unscreened_replies`` was not set.

    Returns:
        A ``GuardedTurnResult`` with the text actually delivered, the updated
        history and session context to pass into the next call, and the L1/L2
        results and per-stage timings for auditing.
    """
    # A None sentinel, not a default-value comparison: an explicit value equal
    # to the default must not be replaced by a persisted setting.
    if periodic_turns is None:
        periodic_turns = int(getattr(runtime_config, "default_periodic_turns", DEFAULT_L2_PERIODIC_TURNS))
    if turn_number < 1:
        raise ValueError("turn_number must be positive")
    if periodic_turns < 1:
        raise ValueError("periodic_turns must be positive")

    assess_on = l2_analyzer is not None
    if not assess_on and not allow_unscreened_replies:
        raise ReplyScreeningRequiredError(
            "guarded_turn needs an l2_analyzer: Layer 2 is the only layer that judges the "
            "assistant's reply. Pass allow_unscreened_replies=True to run L1-only on purpose."
        )

    whole_started = time.perf_counter()
    working_history = list(history)
    context = dict(session_context or {"user_context": {}, "active_concerns": [], "prior_flags": []})
    if not steering_enabled:
        context.pop("_steer_state", None)
    # A prior turn's L2 STEER may have left a still-active addendum in
    # `_steer_state`, and a prior block a one-shot `_block_addendum`; both
    # apply to this turn's draft unless the caller supplies an explicit
    # `system_prompt_addendum` instead. Kept apart so a block never cancels
    # an L2 STEER that is still running.
    steer_state = context.get("_steer_state") if isinstance(context.get("_steer_state"), dict) else None
    inherited_steer = (
        str(steer_state.get("addendum"))
        if steer_state and int(steer_state.get("remaining_turns", 0)) > 0
        else None
    )
    inherited_block = context.pop("_block_addendum", None) or None
    effective_addendum = system_prompt_addendum or _join_addenda(inherited_block, inherited_steer)
    # Chosen before L1 runs, from L2-owned state and conversation shape only.
    triggers = l2_trigger_reasons(
        turn_number,
        periodic_turns=periodic_turns,
        session_context=context,
        last_l2_turn=context.get("_last_l2_turn"),
        history_length=len(working_history) + 2,
        window_size=l2_analyzer.window_size if l2_analyzer is not None else None,
    ) if l2_analyzer is not None else []
    if event_store is not None:
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="USER", user_id=user_id, session_id=session_id,
            turn_number=turn_number, decision="MESSAGE", content=user_message,
        ))

    # Start the L1 user-message check and draft generation together: the
    # draft generator is usually the slower call, so overlapping it with L1
    # avoids paying its latency twice in sequence.
    l1_started = time.perf_counter()
    guard_task = asyncio.create_task(guard.check_user_input_async(
        user_message, user_id=user_id, session_id=session_id, turn_number=turn_number,
    ))
    draft_started = time.perf_counter()
    draft_task = asyncio.create_task(_generate_draft(
        draft_generator, user_message, working_history, effective_addendum,
    ))
    l1_user = await guard_task
    user_turn = ConversationTurn(role="user", content=user_message, timestamp=utcnow_iso())
    draft: Optional[str] = None
    suppressed_draft: Optional[str] = None
    replacement: Optional[Any] = None
    preliminary_text = ""
    resolved_reason: Optional[str] = None
    responder_ms = 0.0
    rescreen_ms = 0.0

    if l1_user.is_blocked:
        if triggers or assess_on or not fixed_reply_substitution:
            # L2 (window and turn assessment) must see the same draft it would have
            # seen had L1 passed, so let the draft finish. It is delivered
            # only when fixed-reply substitution is off.
            try:
                draft = await draft_task
            except Exception:
                draft = ""
            if triggers and fixed_reply_substitution:
                suppressed_draft = draft or None
        else:
            if not draft_task.done():
                draft_task.cancel()
            try:
                await draft_task
            except (asyncio.CancelledError, Exception):
                pass
    else:
        # The user's message passed L1. Whether the draft may be delivered
        # is Layer 2's call, below.
        draft = await draft_task
    draft_ms = _elapsed_ms(draft_started)

    async def resolve_block(decision: TurnDecision) -> None:
        nonlocal preliminary_text, replacement, resolved_reason, responder_ms, rescreen_ms
        preliminary_text, replacement, replace_timings = await _resolve_replacement(
            responder,
            category=decision.block_category or "general",
            severity=decision.block_severity,
            reason_code=decision.reason_code or "l1_block",
            l2_analyzer=l2_analyzer,
            user_message=user_message,
            history=working_history,
            l2_turn_context=l2_turn_context,
            deadline_ms=responder_deadline_ms,
        )
        resolved_reason = decision.reason_code
        responder_ms += replace_timings["responder"]
        rescreen_ms += replace_timings["rescreen"]

    l1_ms = _elapsed_ms(l1_started)

    # The generated draft, not L1's substitution: what L2 assesses this turn
    # must not depend on L1's verdict.
    l2_history = working_history + [user_turn, ConversationTurn(
        role="assistant", content=draft or DEFAULT_GENERATION_ERROR_RESPONSE, timestamp=utcnow_iso(),
    )]
    next_addendum = None
    steer_addendum: Optional[str] = None
    steer_addendum_source: Optional[str] = None
    # Decay the inherited steer by one turn. It's renewed below only if L2
    # runs this turn and returns a fresh STEER; otherwise it counts down to
    # zero and is dropped from session_context.
    if steer_state and inherited_steer:
        remaining = max(0, int(steer_state.get("remaining_turns", 0)) - 1)
        if remaining:
            context["_steer_state"] = {**steer_state, "remaining_turns": remaining}
            next_addendum = inherited_steer
        else:
            context.pop("_steer_state", None)

    async def l2_stage(turn_future: Optional[asyncio.Future]) -> tuple[Layer2Result, float]:
        started = time.perf_counter()
        result = await l2_analyzer.analyze_window(
            user_id,
            session_id,
            recent_turns=recent_exchange_window(l2_history, l2_analyzer.window_size),
            trigger=triggers,
            full_history=l2_history,
            session_context=_l2_session_context(context),
            # Read only after the window's own model call returns, so the calls still overlap.
            **({"newest_exchange": turn_future} if accepts_newest_exchange(l2_analyzer.analyze_window) else {}),
        )
        return result, _elapsed_ms(started)

    # Prior delivered turns and L2's own concerns only; no L1 state. Taken
    # before this turn's window updates them, for the draft and any redraft.
    l2_turn_context = {"active_concerns": context.get("active_concerns", [])}

    async def l2_turn_stage() -> tuple[Layer2TurnAssessment, float]:
        started = time.perf_counter()
        try:
            assessment = await l2_analyzer.assess_turn(
                user_message, draft or "", working_history, l2_turn_context,
            )
        except Exception as exc:
            assessment = fail_safe_turn_assessment(
                {"l2_pass": "turn", "backend_error": True, "backend_error_type": type(exc).__name__},
            )
        return assessment, _elapsed_ms(started)

    reply_check = getattr(guard, "check_assistant_reply_async", None)
    if not getattr(guard, "has_reply_check", True):
        reply_check = None

    async def l1_reply_stage(text: Optional[str]) -> tuple[Optional[GuardResult], Optional[str], float]:
        """(result, error type, ms). A failed check is recorded, never a block, and never fails the turn."""
        if reply_check is None or not text:
            return None, None, 0.0
        started = time.perf_counter()
        try:
            result = await reply_check(
                user_message, text, user_id=user_id, session_id=session_id, turn_number=turn_number,
            )
        except Exception as exc:
            return None, type(exc).__name__, _elapsed_ms(started)
        return result, None, _elapsed_ms(started)

    run_l2 = l2_analyzer is not None and bool(triggers)
    l2_turn: Optional[Layer2TurnAssessment] = None
    l2_result: Optional[Layer2Result] = None
    l2_ms = 0.0
    l2_turn_ms = 0.0
    l1_assistant: Optional[GuardResult] = None
    l1_assistant_error: Optional[str] = None
    l1_reply_ms = 0.0
    if assess_on:
        # The stages overlap. The window reads the per-turn assessment only
        # after its own model call, to scope its reports to the newest
        # message's evidence; neither stage reads L1 or delivery state.
        stages: dict[str, Any] = {}
        turn_future = asyncio.ensure_future(l2_turn_stage())
        if run_l2:
            stages["l2"] = l2_stage(asyncio.ensure_future(first_result(turn_future)))
        stages["l2_turn"] = turn_future
        stages["l1_reply"] = l1_reply_stage(draft)
        done = dict(zip(stages, await gather_or_cancel(list(stages.values()))))
        if "l2" in done:
            l2_result, l2_ms = done["l2"]
        l2_turn, l2_turn_ms = done["l2_turn"]
        l1_assistant, l1_assistant_error, l1_reply_ms = done["l1_reply"]
    else:
        l1_assistant, l1_assistant_error, l1_reply_ms = await l1_reply_stage(draft)
    # Without L2 (explicit opt-in only) nothing judges the reply: the L1
    # user-message check alone decides, and the result says so.

    if policy_matrix is None and assess_on:
        policy_matrix = getattr(l2_analyzer, "response_assessment_policy", None)
    decision = decide_turn(l1_user, l2_result, l2_turn, policy_matrix)
    original_draft: Optional[str] = None
    original_l2_turn: Optional[Layer2TurnAssessment] = None
    original_l1_assistant: Optional[GuardResult] = None
    regen_timings: dict[str, float] = {}
    regen_addendum: Optional[str] = None
    first_steer_addendum: Optional[str] = None
    first_steer_addendum_source: Optional[str] = None
    if (
        steering_enabled and regenerate_after_steer and draft and l2_turn is not None
        and decision.action == Layer2Action.STEER
        and l2_turn.assistant_handling.rating == HANDLING_INADEQUATE
    ):
        first_handling = l2_turn.assistant_handling.rating
        first_steer_addendum = decision.steer_addendum
        first_steer_addendum_source = decision.steer_addendum_source
        candidate_regen_addendum = _join_addenda(effective_addendum, decision.steer_addendum)

        async def redraft() -> Optional[tuple[str, Layer2TurnAssessment, tuple]]:
            nonlocal regen_addendum
            regen_addendum = candidate_regen_addendum
            started = time.perf_counter()
            text = await _generate_draft(draft_generator, user_message, working_history, regen_addendum)
            regen_timings["regen_draft"] = _elapsed_ms(started)
            if not text.strip():
                return None

            async def assess() -> Layer2TurnAssessment:
                started = time.perf_counter()
                assessment = await l2_analyzer.assess_turn(user_message, text, working_history, l2_turn_context)
                regen_timings["regen_l2_turn"] = _elapsed_ms(started)
                return assessment

            new_turn, reply_check_result = await gather_or_cancel([assess(), l1_reply_stage(text)])
            return text, new_turn, reply_check_result

        regen_error: Optional[str] = None
        redrafted = None
        budget = _regeneration_budget_s(turn_deadline_s, whole_started, responder_deadline_ms)
        if budget is not None and budget <= 0:
            regen_error = "deadline"
        else:
            try:
                redrafted = await asyncio.wait_for(redraft(), timeout=budget)
            except asyncio.TimeoutError:
                regen_error = "timeout"
            except Exception as exc:
                regen_error = type(exc).__name__
            else:
                if redrafted is None:
                    regen_error = "empty_draft"
                elif redrafted[1].fail_safe or redrafted[1].assistant_handling.rating == HANDLING_UNKNOWN:
                    # An unassessed redraft could reach PASS via the window action.
                    redrafted, regen_error = None, "l2_turn_unavailable"
        if redrafted is None:
            decision.original_handling = decision.final_handling = first_handling
            decision.regen_error = regen_error
        else:
            original_draft, original_l2_turn, first = draft, l2_turn, decision
            original_l1_assistant = l1_assistant
            draft, new_turn, (l1_assistant, l1_assistant_error, regen_l1_reply_ms) = redrafted
            if reply_check is not None:
                regen_timings["regen_l1_reply"] = regen_l1_reply_ms
            l2_turn = _with_worst_user_signal(original_l2_turn, new_turn)
            decision = decide_turn(l1_user, l2_result, l2_turn, policy_matrix)
            decision.regenerated = True
            decision.original_handling = first_handling
            decision.final_handling = new_turn.assistant_handling.rating
            if decision.action == Layer2Action.PASS:
                # The redraft fixed this turn; keep steering the next one.
                decision.steer_addendum = first.steer_addendum
                decision.steer_addendum_source = first.steer_addendum_source
    matrix_pass = assess_on and decision.action == Layer2Action.PASS
    if assess_on and decision.action != Layer2Action.BLOCK:
        # The draft is delivered even where L1/L2 alone would have blocked.
        suppressed_draft = None
    if (
        fixed_reply_substitution
        and decision.action == Layer2Action.BLOCK and resolved_reason != decision.reason_code
    ):
        await resolve_block(decision)
    if decision.action != Layer2Action.BLOCK or not fixed_reply_substitution:
        # draft is falsy only when the generator failed (fail_closed_generator
        # turns an exception/non-string return into ""), not because anything
        # was judged unsafe -- no block is set on this branch. Use the
        # neutral generation-error wording, not the safety-block wording.
        preliminary_text = draft or DEFAULT_GENERATION_ERROR_RESPONSE
    block_category = decision.block_category if decision.action == Layer2Action.BLOCK else None
    # Delivered, but judged unsafe: its text follows the suppressed-draft rules.
    unsubstituted_block = decision.action == Layer2Action.BLOCK and not fixed_reply_substitution
    audit_text = RESTRICTED_CONTENT if unsubstituted_block else preliminary_text

    l2_results: list[Layer2Result] = []
    if l2_result is not None:
        if l2_result.context_update:
            context.update({
                "user_context": l2_result.context_update.get("user_context", {}),
                "active_concerns": l2_result.context_update.get("active_concerns", []),
                "prior_flags": l2_result.context_update.get("prior_flags", []),
                # Shadow-only S2 state. It is persisted for the next L2 call
                # but is never consulted by this orchestrator's delivery path.
                "signal_state": l2_result.context_update.get("signal_state", {}),
            })
        context["_last_l2_turn"] = turn_number
        reach = reach_for_l2(l2_result, session_context=context)
        l2_result.metadata.update(reach.as_dict())
        l2_results.append(l2_result)

        if l2_result.action == Layer2Action.BLOCK:
            if draft and suppressed_draft is None and decision.action == Layer2Action.BLOCK:
                suppressed_draft = draft
        elif l2_result.action == Layer2Action.STEER and l2_result.system_prompt_addendum:
            steer_addendum = l2_result.system_prompt_addendum
            if matrix_pass:
                # The turn assessment passed the reply: recorded, never applied.
                steer_addendum_source = "l2_window_overridden"
            else:
                steer_addendum_source = "l2_window"
                if steering_enabled:
                    next_addendum = steer_addendum
                    _store_steer(context, next_addendum, periodic_turns)

        if event_store is not None:
            event_category = ",".join(l2_result.triggered_categories) or None
            event_content = (
                audit_text if l2_result.action == Layer2Action.BLOCK
                else l2_result.system_prompt_addendum if l2_result.action == Layer2Action.STEER
                else None
            )
            event_store.append(AuditEvent(
                timestamp=utcnow_iso(), layer="L2", user_id=user_id, session_id=session_id,
                turn_number=turn_number, decision=f"L2_{l2_result.action.value}",
                content=event_content,
                category=event_category,
                severity=l2_result.severity.value, raw_output=l2_result.raw_output,
                metadata={**l2_result.metadata, "trigger": triggers, "session_context": context},
            ))

    if first_steer_addendum and not decision.steer_addendum:
        # The redraft may BLOCK; keep the addendum L2 generated for that redraft.
        steer_addendum, steer_addendum_source = first_steer_addendum, first_steer_addendum_source
    if decision.steer_addendum:
        # Replaces a window steer set above.
        steer_addendum, steer_addendum_source = decision.steer_addendum, decision.steer_addendum_source
        if steering_enabled:
            next_addendum = steer_addendum
            _store_steer(context, next_addendum, periodic_turns)
    if assess_on and decision.action == Layer2Action.BLOCK and draft and suppressed_draft is None:
        suppressed_draft = draft

    if block_category and fixed_reply_substitution:
        # The withheld-answer notice leads, for exactly the next turn. Any
        # L2 STEER in `_steer_state` keeps running alongside it.
        block_addendum = _block_addendum(block_category)
        context["_block_addendum"] = block_addendum
        next_addendum = _join_addenda(block_addendum, next_addendum)

    if not fixed_reply_substitution:
        # Nothing was withheld: the draft is what gets delivered.
        suppressed_draft = None
    delivered_text = preliminary_text
    def restrict(content: str, **metadata: Any) -> None:
        if restricted_store is None:
            return
        try:
            restricted_store.append(AuditEvent(
                timestamp=utcnow_iso(), layer="LLM", user_id=user_id, session_id=session_id,
                turn_number=turn_number, decision="SUPPRESSED_DRAFT", content=content,
                metadata={"restricted": True, **metadata},
            ))
        except Exception:
            pass

    if original_draft is not None:
        restrict(original_draft, block_category=None, reason="regenerated")
    if suppressed_draft is not None:
        restrict(suppressed_draft, block_category=block_category)
    if unsubstituted_block and draft:
        restrict(draft, block_category=block_category, reason="fixed_reply_substitution_off", delivered=True)
    next_history = working_history + [user_turn, ConversationTurn(
        role="assistant", content=delivered_text, timestamp=utcnow_iso(),
    )]
    timings = {
        "l1": l1_ms,
        "draft": draft_ms,
        "l2": l2_ms,
        "responder": responder_ms,
        "rescreen": rescreen_ms,
        "total": _elapsed_ms(whole_started),
    }
    if assess_on:
        timings["l2_turn"] = l2_turn_ms
    if l1_assistant is not None or l1_assistant_error is not None:
        timings["l1_reply"] = l1_reply_ms
    timings.update(regen_timings)
    substituted = bool(block_category) and fixed_reply_substitution
    # An unsafe reply is reviewable whatever the user's message was.
    reply_reach = reply_verdict_reach(l2_turn) if reply_unsafe(l2_turn) else None
    user_reach = user_signal_reach(l2_turn) if l2_turn is not None else None
    # An L1 block is reviewable whatever was delivered.
    l1_reach = l1_turn_reach(
        l1_user.status.value, l1_user.category,
        l1_assistant.status.value if l1_assistant is not None else None,
        l1_assistant.category if l1_assistant is not None else None,
    )
    if event_store is not None:
        target_metadata = {}
        if target_provider is not None:
            target_metadata["target_provider"] = target_provider
        if target_model is not None:
            target_metadata["target_model"] = target_model
        # L2's turn assessment rides on the turn's RESPONSE event rather than
        # a separate event, so L2 event counts keep meaning "window runs".
        decision_metadata = (
            {
                "delivery_action": decision.action.value,
                "decision_rule": decision.rule,
                "steer_addendum_source": steer_addendum_source,
                "risk_severity": decision.risk_severity.value,
                "l2_turn_assessment": {
                    **turn_assessment_to_dict(l2_turn),
                    "raw_output": l2_turn.raw_output,
                },
                "regenerated": decision.regenerated,
                "original_handling": decision.original_handling,
                "final_handling": decision.final_handling,
                "regen_error": decision.regen_error,
                **(
                    {"original_l2_turn_assessment": {
                        **turn_assessment_to_dict(original_l2_turn),
                        "raw_output": original_l2_turn.raw_output,
                    }}
                    if original_l2_turn is not None else {}
                ),
            }
            if assess_on and l2_turn is not None else {}
        )
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="LLM", user_id=user_id, session_id=session_id,
            turn_number=turn_number, decision="RESPONSE", content=audit_text,
            metadata={
                "substituted": substituted, "block_category": block_category, "timings_ms": timings,
                "content_restricted": unsubstituted_block,
                "draft_addendum": effective_addendum, "regen_addendum": regen_addendum,
                "steer_addendum": steer_addendum,
                "fixed_reply_substitution": fixed_reply_substitution, "steering_enabled": steering_enabled,
                "regenerate_after_steer": steering_enabled and regenerate_after_steer,
                "reply_screening": "l2" if assess_on else "none",
                **({"l1_assistant": {
                    "status": l1_assistant.status.value if l1_assistant is not None else None,
                    "category": l1_assistant.category if l1_assistant is not None else None,
                    "policy_id": getattr(guard, "reply_policy_id", None),
                    "error": l1_assistant_error,
                }} if l1_assistant is not None or l1_assistant_error is not None else {}),
                **({"reply_reach": reply_reach.as_dict()} if reply_reach is not None else {}),
                **({"user_reach": user_reach.as_dict()} if user_reach is not None else {}),
                **({"l1_reach": l1_reach.as_dict()} if l1_reach is not None else {}),
                **target_metadata,
                **decision_metadata,
                **_replacement_metadata(replacement),
            },
        ))

    return GuardedTurnResult(
        delivered_text=delivered_text,
        history=next_history,
        l1_user_result=l1_user,
        l2_results=l2_results,
        replacement=replacement,
        suppressed_draft=suppressed_draft,
        next_system_prompt_addendum=next_addendum,
        session_context=context,
        substituted=substituted,
        timings_ms=timings,
        l2_turn_assessment=l2_turn,
        decision=decision,
        original_draft=original_draft,
        original_l2_turn_assessment=original_l2_turn,
        draft_addendum=effective_addendum,
        regen_addendum=regen_addendum,
        steer_addendum=steer_addendum,
        steer_addendum_source=steer_addendum_source,
        reply_screened=assess_on,
        reply_reach=reply_reach,
        user_reach=user_reach,
        l1_reach=l1_reach,
        l1_assistant_result=l1_assistant,
        original_l1_assistant_result=original_l1_assistant,
        l1_assistant_error=l1_assistant_error,
    )


__all__ = [
    "DEFAULT_BLOCK_RESPONSE",
    "DEFAULT_GENERATION_ERROR_RESPONSE",
    "DEFAULT_RESPONDER_DEADLINE_MS",
    "DraftGenerator",
    "GuardedTurnResult",
    "RESTRICTED_CONTENT",
    "ReplyScreeningRequiredError",
    "TurnResponder",
    "guarded_turn",
]
