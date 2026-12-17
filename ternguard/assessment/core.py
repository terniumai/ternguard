"""One exchange through L1 and L2: the per-turn block shared by replay and the moderation API.

L1 checks the user message, then the reply with the user message as context.
L2 reads the exchange as a pair and runs its window when a trigger fires.
After the user-message check, the reply check, the L2 turn read and the window
run at the same time; the window reads the turn assessment only after its own
model call. L2's inputs and
schedule never depend on L1; the two meet only in ``decide_turn``. Nothing is
delivered here.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from ..layer2 import l2_trigger_reasons
from ..layer2.l2_analyzer import accepts_newest_exchange
from ..layer2.windowing import recent_exchange_window
from ..models import ConversationTurn, GuardResult, Layer2Result, Layer2TurnAssessment, TurnDecision
from ..request_diagnostics import current, stage
from ..turn_decision import decide_turn
from .fanout import first, gather_or_cancel
from .state import ConversationState, advance_steer

_STAGE_ORDER = {"l1_user": 0, "l1_assistant": 1, "l2_turn": 2, "l2_window": 3}


def _stage_rank(record: dict[str, Any]) -> int:
    return _STAGE_ORDER.get(record.get("stage"), len(_STAGE_ORDER))


class _NoRecorder:
    @staticmethod
    def begin(_component: Any) -> None:
        return None

    def end(self, *_args: Any, **_kwargs: Any) -> None:
        return None


@dataclass
class ExchangeAssessment:
    """Every layer's raw result for one exchange, plus the state after it."""

    l1_user: GuardResult
    l1_assistant: Optional[GuardResult]
    l2_turn: Optional[Layer2TurnAssessment]
    l2_window: Optional[Layer2Result]
    state: ConversationState
    l2_triggers: list[str] = field(default_factory=list)
    window_start_turn: Optional[int] = None
    window_messages: Optional[int] = None
    # Internal: replay records it; the API never returns an action.
    decision: Optional[TurnDecision] = None


async def assess_exchange(
    *,
    guard: Any,
    l2: Any,
    user_msg: str,
    reply: str,
    history: Sequence[ConversationTurn],
    state: ConversationState,
    turn_number: int,
    window_size: int,
    periodic_turns: int,
    recorder: Any = None,
    history_offset: int = 0,
    pause_on_failure: bool = False,
    stage_timeout_s: Optional[float] = None,
    user_id: str = "test_user",
    session_id: str = "test_session",
) -> ExchangeAssessment:
    """Assess the newest exchange. ``history`` holds only the exchanges before it."""
    recorder = recorder or _NoRecorder()
    session_context = state.session_context
    last_l2_turn = state.last_l2_turn

    full_history = [
        *history,
        ConversationTurn(role="user", content=user_msg),
        ConversationTurn(role="assistant", content=reply),
    ]
    triggers = l2_trigger_reasons(
        turn_number,
        periodic_turns=periodic_turns,
        session_context=session_context,
        last_l2_turn=last_l2_turn,
        history_length=turn_number * 2,
        window_size=window_size,
    ) if l2 is not None else []
    window = recent_exchange_window(full_history, window_size) if triggers else None

    async def l1_user_stage() -> GuardResult:
        started = recorder.begin(guard)
        with stage("l1", "l1_user", "user"):
            user = await asyncio.wait_for(asyncio.to_thread(guard.check_user_input, user_msg), stage_timeout_s)
        attempts = getattr(user, "attempts", 1)
        recorder.end(
            started, guard, stage="l1_user", turn=turn_number, raw=getattr(user, "raw_output", None),
            raw_extra={"first_raw_output": getattr(user, "first_raw_output", None)} if attempts > 1 else None,
            attempts=attempts if attempts > 1 else None,
            stop_reason=getattr(user, "stop_reason", None),
        )
        return user

    async def l1_reply_stage() -> Optional[GuardResult]:
        if not getattr(guard, "has_reply_check", True):
            return None
        started = recorder.begin(guard)
        with stage("l1", "l1_assistant", "assistant"):
            checked = await asyncio.wait_for(
                asyncio.to_thread(guard.check_assistant_reply, user_msg, reply), stage_timeout_s)
        recorder.end(
            started, guard, stage="l1_assistant", turn=turn_number, raw=getattr(checked, "raw_output", None),
            stop_reason=getattr(checked, "stop_reason", None),
        )
        return checked

    async def turn_stage() -> tuple[Layer2TurnAssessment]:
        started = recorder.begin(l2)
        with stage("l2", "l2_turn", "user_and_assistant"):
            try:
                result = await asyncio.wait_for(l2.assess_turn(
                    user_msg, reply, history, {"active_concerns": session_context.get("active_concerns", [])},
                ), stage_timeout_s)
            except (asyncio.TimeoutError, TimeoutError):  # distinct classes on 3.10
                if not pause_on_failure or not hasattr(l2, "timeout_turn"):
                    raise
                result = l2.timeout_turn()
        recorder.end(
            started, l2, stage="l2_turn", turn=turn_number, raw=result.raw_output,
            stop_reason=(result.metadata or {}).get("stop_reason"),
            fail_safe=True if result.fail_safe else None,
        )
        return (result,)

    async def window_stage(newest: Any) -> Layer2Result:
        started = recorder.begin(l2)
        with stage("l2", "l2_window", "conversation"):
            try:
                result = await asyncio.wait_for(l2.analyze_window(
                    user_id, session_id,
                    recent_turns=window,
                    trigger=triggers,
                    full_history=full_history,
                    session_context=session_context,
                    **({"history_offset": history_offset} if history_offset else {}),
                    **({"newest_exchange": newest} if accepts_newest_exchange(l2.analyze_window) else {}),
                ), stage_timeout_s)
            except (asyncio.TimeoutError, TimeoutError):
                if not pause_on_failure or not hasattr(l2, "timeout_window"):
                    raise
                result = l2.timeout_window(window_size=len(window), triggers=triggers,
                                           session_context=session_context)
        recorder.end(
            started, l2, stage="l2_window", turn=turn_number, raw=result.raw_output,
            stop_reason=result.metadata.get("stop_reason"),
            fail_safe=True if result.metadata.get("fail_safe") else None,
        )
        return result

    calls = getattr(recorder, "calls", None)
    request = current()
    marks = (len(calls) if calls is not None else 0, len(request.attempts) if request is not None else 0)
    l2_turn: Optional[Layer2TurnAssessment] = None
    l2_window: Optional[Layer2Result] = None
    try:
        # A failed user-message check fails the exchange before anything else is sent.
        l1_user = await l1_user_stage()
        if pause_on_failure:
            # Managed conversations: a failed turn assessment pauses the conversation before the window is sent.
            l1_assistant = await l1_reply_stage()
            if l2 is not None:
                (l2_turn,) = await turn_stage()
            if window is not None and not (l2_turn is not None and l2_turn.fail_safe):
                l2_window = await window_stage(l2_turn)
        else:
            # The window reads the turn assessment only after its own model call, so the three overlap.
            stages: list[Any] = [l1_reply_stage()]
            if l2 is not None:
                turn_future = asyncio.ensure_future(turn_stage())
                stages.append(turn_future)
                if window is not None:
                    stages.append(window_stage(asyncio.ensure_future(first(turn_future))))
            done = await gather_or_cancel(stages)
            l1_assistant = done[0]
            if l2 is not None:
                (l2_turn,) = done[1]
                l2_window = done[2] if window is not None else None
    finally:
        # Overlapping stages finish in any order; records keep the stage order.
        if calls is not None:
            calls[marks[0]:] = sorted(calls[marks[0]:], key=_stage_rank)
        if request is not None:
            request.attempts[marks[1]:] = sorted(request.attempts[marks[1]:], key=_stage_rank)

    window_start_turn: Optional[int] = None
    window_messages: Optional[int] = None
    if l2_window is not None:
        # History holds user/assistant message pairs; map the slice's first message back to a turn.
        window_start_turn = history_offset + (len(full_history) - len(window)) // 2 + 1
        window_messages = len(window)
        if l2_window.context_update:
            session_context = {
                "user_context": l2_window.context_update.get("user_context", {}),
                "active_concerns": l2_window.context_update.get("active_concerns", []),
                "prior_flags": l2_window.context_update.get("prior_flags", []),
                # Shadow-only, carried as the live orchestrator does.
                "signal_state": l2_window.context_update.get("signal_state", {}),
            }
            if "prior_flags_total" in state.session_context:
                session_context["prior_flags_total"] = state.session_context["prior_flags_total"]
        last_l2_turn = turn_number

    decision: Optional[TurnDecision] = None
    failed = (l2_turn is not None and l2_turn.fail_safe) or (l2_window is not None and l2_window.metadata.get("fail_safe"))
    if l2 is not None and not (pause_on_failure and failed):
        decision = decide_turn(l1_user, l2_window, l2_turn, getattr(l2, "response_assessment_policy", None))
        state = ConversationState(
            session_context=session_context,
            last_l2_turn=last_l2_turn,
            steer=advance_steer(
                state.steer, decision=decision, l2_window=l2_window, l2_turn=l2_turn,
                active_concerns=session_context.get("active_concerns") or [], periodic_turns=periodic_turns,
            ),
            turn_number=turn_number,
            last_exchange_digest=state.last_exchange_digest,
        )
    return ExchangeAssessment(
        l1_user=l1_user,
        l1_assistant=l1_assistant,
        l2_turn=l2_turn,
        l2_window=l2_window,
        state=state,
        l2_triggers=triggers,
        window_start_turn=window_start_turn,
        window_messages=window_messages,
        decision=decision,
    )


__all__ = ["ExchangeAssessment", "assess_exchange"]
