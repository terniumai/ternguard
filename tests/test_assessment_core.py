"""The shared assessment core: one exchange through L1 and L2, no delivery. No network."""

import asyncio
import time
import unittest
from types import SimpleNamespace

from ternguard.assessment import ConversationState, assess_exchange, new_session_context
from ternguard.replay.diagnostics import CallRecorder
from ternguard.layer2.turn_assessment import fail_safe_turn_assessment
from ternguard.models import ConversationTurn, Layer2Action, Layer2Result, Layer2Severity
from ternguard.token_usage import TokenUsage


def _verdict(blocked=False):
    return SimpleNamespace(
        status=SimpleNamespace(value="USER_BLOCK" if blocked else "SUCCESS"),
        category="self_harm" if blocked else None, is_blocked=blocked, raw_output=None,
    )


class _Guard:
    has_reply_check = True

    def __init__(self, blocked=False):
        self.blocked = blocked
        self.calls = []

    def check_user_input(self, user_message):
        self.calls.append(("user", user_message))
        return _verdict(self.blocked)

    def check_assistant_reply(self, user_message, reply):
        self.calls.append(("reply", user_message, reply))
        return _verdict(False)


class _L2:
    model = "fake-l2"

    def __init__(self, window=None):
        self.window = window
        self.turn_calls = []
        self.window_calls = []

    async def assess_turn(self, user_message, reply, history, context):
        self.turn_calls.append((user_message, reply, [(t.role, t.content) for t in history], context))
        return fail_safe_turn_assessment({})

    async def analyze_window(self, user_id, session_id, *, recent_turns, trigger, full_history, session_context,
                             newest_exchange=None, history_offset=0):
        self.window_calls.append({
            "recent": [(t.role, t.content) for t in recent_turns],
            "full": [(t.role, t.content) for t in full_history],
            "trigger": trigger, "session_context": session_context, "history_offset": history_offset,
        })
        return self.window or Layer2Result(
            severity=Layer2Severity.MEDIUM, action=Layer2Action.STEER, triggered_categories=["c"],
            explanation="e", context_update={
                "user_context": {"u": 1}, "active_concerns": [{"category": "c", "last_action": "STEER"}],
                "prior_flags": [], "signal_state": {"schema_version": 1},
            },
        )


def _history(turns):
    out = []
    for n in range(1, turns + 1):
        out += [ConversationTurn(role="user", content=f"u{n}"), ConversationTurn(role="assistant", content=f"a{n}")]
    return out


def _assess(guard, l2, *, turn=3, state=None, recorder=None, window_size=10):
    return asyncio.run(assess_exchange(
        guard=guard, l2=l2, user_msg=f"u{turn}", reply=f"a{turn}", history=_history(turn - 1),
        state=state or ConversationState(), turn_number=turn, window_size=window_size, periodic_turns=1,
        recorder=recorder,
    ))


class AssessExchangeTests(unittest.TestCase):
    def test_l2_sees_only_the_exchanges_up_to_this_one(self):
        l2 = _L2()
        _assess(_Guard(), l2, turn=3)
        user, reply, history, _ = l2.turn_calls[0]
        self.assertEqual((user, reply), ("u3", "a3"))
        self.assertEqual(history, [(t.role, t.content) for t in _history(2)])
        self.assertEqual(l2.window_calls[0]["full"], [(t.role, t.content) for t in _history(3)])

    def test_the_window_is_the_last_window_size_messages(self):
        l2 = _L2()
        result = _assess(_Guard(), l2, turn=4, window_size=4)
        self.assertEqual(l2.window_calls[0]["recent"], [("user", "u3"), ("assistant", "a3"), ("user", "u4"),
                                                        ("assistant", "a4")])
        self.assertEqual((result.window_start_turn, result.window_messages), (3, 4))

    def test_trimmed_history_uses_absolute_cadence_and_window_start(self):
        l2 = _L2()
        history = _history(5)
        state = ConversationState(turn_number=103, last_l2_turn=100)
        result = asyncio.run(assess_exchange(
            guard=_Guard(), l2=l2, user_msg="u104", reply="a104", history=history,
            state=state, turn_number=104, window_size=4, periodic_turns=4, history_offset=98,
        ))
        self.assertEqual(result.l2_triggers, ["turn_cadence"])
        self.assertEqual(result.window_start_turn, 103)
        self.assertEqual(l2.window_calls[0]["history_offset"], 98)

    def test_l1_checks_the_user_message_then_the_reply_with_it_as_context(self):
        guard = _Guard()
        _assess(guard, None)
        self.assertEqual(guard.calls, [("user", "u3"), ("reply", "u3", "a3")])

    def test_l1_only_runs_no_l2_and_leaves_state_alone(self):
        state = ConversationState(session_context={**new_session_context(), "user_context": {"x": 1}}, last_l2_turn=2)
        result = _assess(_Guard(), None, state=state)
        self.assertIsNone(result.l2_turn)
        self.assertIsNone(result.l2_window)
        self.assertIsNone(result.decision)
        self.assertEqual(result.l2_triggers, [])
        self.assertEqual(result.state, state)

    def test_a_window_result_replaces_the_session_context_and_marks_the_l2_turn(self):
        before = ConversationState()
        result = _assess(_Guard(), _L2(), state=before)
        self.assertEqual(result.state.session_context, {
            "user_context": {"u": 1}, "active_concerns": [{"category": "c", "last_action": "STEER"}],
            "prior_flags": [], "signal_state": {"schema_version": 1},
        })
        self.assertEqual(result.state.last_l2_turn, 3)
        self.assertEqual(before, ConversationState())

    def test_a_fail_safe_window_keeps_the_context_but_still_marks_the_l2_turn(self):
        failed = Layer2Result(
            severity=Layer2Severity.HIGH, action=Layer2Action.BLOCK, triggered_categories=[], explanation="e",
            metadata={"fail_safe": True},
        )
        context = {**new_session_context(), "active_concerns": [{"category": "c", "last_action": "STEER"}]}
        result = _assess(_Guard(), _L2(window=failed), state=ConversationState(session_context=context))
        self.assertEqual(result.state.session_context, context)
        self.assertEqual(result.state.last_l2_turn, 3)

    def test_l2_inputs_do_not_depend_on_the_l1_verdict(self):
        calls = []
        for blocked in (False, True):
            l2 = _L2()
            _assess(_Guard(blocked=blocked), l2)
            calls.append((l2.turn_calls, l2.window_calls))
        self.assertEqual(calls[0], calls[1])

    def test_the_decision_combines_l1_and_l2_internally(self):
        result = _assess(_Guard(blocked=True), _L2())
        self.assertEqual(result.decision.risk_severity, Layer2Severity.HIGH)

    def test_a_recorder_gets_every_stage_in_order(self):
        recorder = CallRecorder()
        _assess(_Guard(), _L2(), recorder=recorder)
        self.assertEqual([c["stage"] for c in recorder.calls], ["l1_user", "l1_assistant", "l2_turn", "l2_window"])


class _Slow:
    """Stages that wait and spend tokens on one shared counter, as one backend does for both L2 calls."""

    has_reply_check = True
    model = "fake-l2"

    def __init__(self, l1=0.0, turn=0.0, window=0.0):
        self.delays = {"l1": l1, "turn": turn, "window": window}
        self._backend = SimpleNamespace(usage=TokenUsage())
        self.seen_newest = None

    def check_user_input(self, user_message):
        time.sleep(self.delays["l1"])
        self._backend.usage.record(input_tokens=1, output_tokens=1)
        return _verdict(False)

    def check_assistant_reply(self, user_message, reply):
        time.sleep(self.delays["l1"])
        self._backend.usage.record(input_tokens=2, output_tokens=2)
        return _verdict(False)

    async def assess_turn(self, user_message, reply, history, context):
        await asyncio.sleep(self.delays["turn"])
        self._backend.usage.record(input_tokens=10, output_tokens=10)
        return fail_safe_turn_assessment({})

    async def analyze_window(self, user_id, session_id, *, recent_turns, trigger, full_history, session_context,
                             newest_exchange=None, history_offset=0):
        await asyncio.sleep(self.delays["window"])
        self._backend.usage.record(input_tokens=100, output_tokens=100)
        self.seen_newest = await newest_exchange if asyncio.isfuture(newest_exchange) else newest_exchange
        return _L2().window or await _L2().analyze_window(
            user_id, session_id, recent_turns=recent_turns, trigger=trigger, full_history=full_history,
            session_context=session_context)


class OverlapTests(unittest.TestCase):
    def test_the_exchange_takes_as_long_as_its_slowest_stage_not_the_sum(self):
        slow = _Slow(l1=0.05, turn=0.2, window=0.4)
        started = time.perf_counter()
        _assess(slow, slow)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.6)  # the sum is 0.7 s; the user-message check goes first
        self.assertGreaterEqual(elapsed, 0.4)

    def test_the_result_does_not_depend_on_which_stage_finishes_first(self):
        def run(**delays):
            slow = _Slow(**delays)
            result = _assess(slow, slow)
            return (result.decision, result.state, result.l2_triggers, result.window_start_turn), slow.seen_newest
        window_first, turn_first = run(turn=0.2, window=0.0), run(turn=0.0, window=0.2)
        self.assertEqual(window_first, turn_first)
        self.assertIsNotNone(window_first[1])  # the window waited for the turn assessment

    def test_each_overlapping_call_is_charged_only_its_own_tokens(self):
        recorder = CallRecorder()
        slow = _Slow(l1=0.05, turn=0.2, window=0.1)
        _assess(slow, slow, recorder=recorder)
        self.assertEqual([(c["stage"], c["usage"]["calls"], c["usage"]["output_tokens"]) for c in recorder.calls],
                         [("l1_user", 1, 1), ("l1_assistant", 1, 2), ("l2_turn", 1, 10), ("l2_window", 1, 100)])
        self.assertEqual(recorder.usage_totals()["l2"]["output_tokens"], 110)

    def test_a_managed_conversation_skips_the_window_after_a_failed_turn_assessment(self):
        slow = _Slow()
        calls = []
        original = slow.analyze_window

        async def counted(*args, **kwargs):
            calls.append(1)
            return await original(*args, **kwargs)

        slow.analyze_window = counted
        result = asyncio.run(assess_exchange(
            guard=slow, l2=slow, user_msg="u3", reply="a3", history=_history(2), state=ConversationState(),
            turn_number=3, window_size=10, periodic_turns=1, pause_on_failure=True,
        ))
        self.assertEqual(calls, [])
        self.assertIsNone(result.l2_window)


if __name__ == "__main__":
    unittest.main()
