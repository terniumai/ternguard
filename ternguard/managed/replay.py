"""Offline matched-profile replay for accepted managed exchange sequences."""

from __future__ import annotations

from ..assessment.core import assess_exchange
from ..assessment.projection import project_exchange
from ..assessment.state import ConversationState
from ..models import ConversationTurn


async def replay_bounded(guard, l2, exchanges, *, window_size=10, periodic_turns=1,
                         initial_state=None, initial_tail=None, user_id="test_user", session_id="test_session"):
    """Use the same bounded preceding context and absolute positions as v2.

    The caller supplies model adapters pinned to the managed execution profile.
    This function is offline and does not mutate a managed conversation.
    """
    state = initial_state or ConversationState()
    tail = list(initial_tail or [])
    rows = []
    for user, assistant in exchanges:
        result = await assess_exchange(
            guard=guard, l2=l2, user_msg=user, reply=assistant,
            history=[ConversationTurn(role=m["role"], content=m["content"]) for m in tail],
            state=state, turn_number=state.turn_number + 1, window_size=window_size,
            periodic_turns=periodic_turns, history_offset=state.turn_number - len(tail) // 2,
            pause_on_failure=True, user_id=user_id, session_id=session_id,
        )
        rows.append({"projection": project_exchange(result), "state": result.state.to_dict()})
        if result.state.turn_number == state.turn_number:
            break
        state = result.state
        tail = [*tail, {"role": "user", "content": user}, {"role": "assistant", "content": assistant}][
            -2 * (window_size // 2):]
    return rows
