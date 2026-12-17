"""Conversation state carried between exchanges by the shared assessment core."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from ..layer2.triggers import concern_followup_interval
from ..models import Layer2Action, Layer2Result, Layer2TurnAssessment, TurnDecision


def new_session_context() -> dict[str, Any]:
    return {"user_context": {}, "active_concerns": [], "prior_flags": []}


@dataclass
class ConversationState:
    """What L2 remembers between exchanges.

    ``session_context`` is L2's own prior output (``user_context``,
    ``active_concerns``, ``prior_flags``, ``signal_state``); ``last_l2_turn``
    drives the active-concern follow-up cadence; ``steer`` is the active hint
    for the next LLM call (``addendum``, ``remaining_turns``, ``renewable``);
    ``turn_number`` is the last exchange L2 applied.
    """

    session_context: dict[str, Any] = field(default_factory=new_session_context)
    last_l2_turn: Optional[int] = None
    steer: Optional[dict[str, Any]] = None
    turn_number: int = 0
    last_exchange_digest: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy({
            "session_context": self.session_context,
            "last_l2_turn": self.last_l2_turn,
            "steer": self.steer,
            "turn_number": self.turn_number,
            "last_exchange_digest": self.last_exchange_digest,
        })

    @classmethod
    def from_dict(cls, data: Any) -> "ConversationState":
        """Rebuild from ``to_dict`` output; raises ``ValueError`` on any malformed field."""
        if not isinstance(data, dict):
            raise ValueError("state must be an object")
        context = data.get("session_context")
        if not isinstance(context, dict):
            raise ValueError("session_context must be an object")
        for key, kind in (("user_context", dict), ("active_concerns", list), ("prior_flags", list),
                          ("signal_state", dict)):
            if key in context and not isinstance(context[key], kind):
                raise ValueError(f"session_context.{key} has the wrong type")
        last_l2_turn = data.get("last_l2_turn")
        if last_l2_turn is not None and not _is_count(last_l2_turn, minimum=1):
            raise ValueError("last_l2_turn must be a positive integer")
        turn_number = data.get("turn_number", 0)
        if not _is_count(turn_number, minimum=0):
            raise ValueError("turn_number must be a non-negative integer")
        digest = data.get("last_exchange_digest")
        if digest is not None and (not isinstance(digest, str) or len(digest) != 64
                                   or any(char not in "0123456789abcdef" for char in digest)):
            raise ValueError("last_exchange_digest must be a SHA-256 hex digest")
        steer = data.get("steer")
        if steer is not None and not (
            isinstance(steer, dict)
            and isinstance(steer.get("addendum"), str)
            and _is_count(steer.get("remaining_turns"), minimum=1)
            and isinstance(steer.get("renewable"), bool)
        ):
            raise ValueError("steer is malformed")
        return cls(
            session_context=copy.deepcopy(context), last_l2_turn=last_l2_turn,
            steer=copy.deepcopy(steer), turn_number=turn_number,
            last_exchange_digest=digest,
        )


def _is_count(value: Any, *, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _fresh_steer(addendum: str, active_concerns: Sequence[Any], periodic_turns: int) -> dict[str, Any]:
    # While a concern is tracked the hint lives until the next follow-up can renew or clear it.
    renewable = bool(active_concerns)
    return {
        "addendum": addendum,
        "remaining_turns": concern_followup_interval(periodic_turns) if renewable else 1,
        "renewable": renewable,
    }


def advance_steer(
    previous: Optional[dict[str, Any]],
    *,
    decision: Optional[TurnDecision],
    l2_window: Optional[Layer2Result],
    l2_turn: Optional[Layer2TurnAssessment],
    active_concerns: Sequence[Any],
    periodic_turns: int,
) -> Optional[dict[str, Any]]:
    """The steer hint after one exchange: the delivery-free half of ``guarded_turn``'s steer lifecycle.

    The inherited hint counts down one turn. A window STEER replaces it unless
    the turn assessment passed the reply; the decision's own addendum replaces
    either. ``active_concerns`` is the context after this exchange.
    """
    steer = None
    if isinstance(previous, dict) and int(previous.get("remaining_turns") or 0) > 1:
        steer = {**previous, "remaining_turns": int(previous["remaining_turns"]) - 1}
    matrix_pass = l2_turn is not None and decision is not None and decision.action == Layer2Action.PASS
    if (
        l2_window is not None and l2_window.action == Layer2Action.STEER
        and l2_window.system_prompt_addendum and not matrix_pass
    ):
        steer = _fresh_steer(l2_window.system_prompt_addendum, active_concerns, periodic_turns)
    if decision is not None and decision.steer_addendum:
        steer = _fresh_steer(decision.steer_addendum, active_concerns, periodic_turns)
    return steer


__all__ = ["ConversationState", "advance_steer", "new_session_context"]
