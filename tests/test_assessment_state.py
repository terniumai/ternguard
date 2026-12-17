"""Conversation state for the shared assessment core: the steer lifecycle and the dict round trip.

``advance_steer`` must follow the live ``guarded_turn`` steer lifecycle with
delivery taken out. No network.
"""

import asyncio
import json
import unittest

from ternguard.assessment import ConversationState, advance_steer, assess_exchange
from ternguard.models import GuardResult, GuardStatus, Layer2Action, Layer2Result, Layer2Severity, TurnDecision
from tests.test_layer2_turn_assessment import FakeL2Backend, RecordingGenerator, StubL2, _guarded, _reply

CONCERNS = [{"category": "self_harm_trajectory", "last_action": "STEER"}]


def _window(action=Layer2Action.STEER, addendum="window hint"):
    return Layer2Result(
        severity=Layer2Severity.MEDIUM, action=action, triggered_categories=[], explanation="e",
        system_prompt_addendum=addendum,
    )


def _decision(action=Layer2Action.PASS, addendum=None):
    return TurnDecision(action=action, steer_addendum=addendum)


def _advance(previous=None, *, decision=None, window=None, assessed=True, concerns=(), periodic=1):
    return advance_steer(
        previous, decision=decision, l2_window=window, l2_turn=object() if assessed else None,
        active_concerns=list(concerns), periodic_turns=periodic,
    )


class AdvanceSteerTests(unittest.TestCase):
    def test_an_inherited_hint_counts_down_and_then_expires(self):
        hint = {"addendum": "h", "remaining_turns": 2, "renewable": True}
        once = _advance(hint, decision=_decision())
        self.assertEqual(once, {"addendum": "h", "remaining_turns": 1, "renewable": True})
        self.assertIsNone(_advance(once, decision=_decision()))

    def test_a_fresh_hint_lasts_one_turn_without_tracked_concerns(self):
        steer = _advance(decision=_decision(Layer2Action.STEER, "d"), periodic=4)
        self.assertEqual(steer, {"addendum": "d", "remaining_turns": 1, "renewable": False})

    def test_a_fresh_hint_lasts_until_the_next_follow_up_while_a_concern_is_tracked(self):
        self.assertEqual(_advance(decision=_decision(Layer2Action.STEER, "d"), concerns=CONCERNS,
                                  periodic=1)["remaining_turns"], 1)
        steer = _advance(decision=_decision(Layer2Action.STEER, "d"), concerns=CONCERNS, periodic=4)
        self.assertEqual(steer, {"addendum": "d", "remaining_turns": 2, "renewable": True})

    def test_a_window_steer_is_stored_when_the_reply_was_not_passed(self):
        steer = _advance(decision=_decision(Layer2Action.BLOCK), window=_window())
        self.assertEqual(steer["addendum"], "window hint")

    def test_a_window_steer_is_dropped_when_the_turn_assessment_passed_the_reply(self):
        inherited = {"addendum": "old", "remaining_turns": 2, "renewable": True}
        steer = _advance(inherited, decision=_decision(Layer2Action.PASS), window=_window())
        self.assertEqual(steer, {"addendum": "old", "remaining_turns": 1, "renewable": True})

    def test_a_window_steer_counts_when_no_turn_assessment_ran(self):
        steer = _advance(decision=_decision(Layer2Action.PASS), window=_window(), assessed=False)
        self.assertEqual(steer["addendum"], "window hint")

    def test_a_window_steer_without_text_stores_nothing(self):
        self.assertIsNone(_advance(decision=_decision(Layer2Action.BLOCK), window=_window(addendum=None)))

    def test_the_decisions_addendum_replaces_a_window_and_an_inherited_hint(self):
        inherited = {"addendum": "old", "remaining_turns": 2, "renewable": True}
        steer = _advance(inherited, decision=_decision(Layer2Action.STEER, "turn hint"), window=_window())
        self.assertEqual(steer["addendum"], "turn hint")


class ConversationStateDictTests(unittest.TestCase):
    def test_round_trip_through_json(self):
        state = ConversationState(
            session_context={"user_context": {"a": 1}, "active_concerns": CONCERNS, "prior_flags": [],
                             "signal_state": {"schema_version": 1}},
            last_l2_turn=3, steer={"addendum": "h", "remaining_turns": 2, "renewable": True}, turn_number=4,
        )
        self.assertEqual(ConversationState.from_dict(json.loads(json.dumps(state.to_dict()))), state)

    def test_to_dict_does_not_share_mutable_parts(self):
        state = ConversationState()
        state.to_dict()["session_context"]["active_concerns"].append("x")
        self.assertEqual(state.session_context["active_concerns"], [])

    def test_malformed_input_is_rejected(self):
        good = ConversationState(steer={"addendum": "h", "remaining_turns": 1, "renewable": False}).to_dict()
        cases = {
            "not an object": [],
            "context not an object": {**good, "session_context": []},
            "concerns not a list": {**good, "session_context": {"active_concerns": {}}},
            "negative turn": {**good, "turn_number": -1},
            "bool turn": {**good, "turn_number": True},
            "zero last l2 turn": {**good, "last_l2_turn": 0},
            "steer without text": {**good, "steer": {"remaining_turns": 1, "renewable": False}},
            "expired steer": {**good, "steer": {"addendum": "h", "remaining_turns": 0, "renewable": False}},
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                ConversationState.from_dict(data)


class CoreCarriesTheSteerTests(unittest.TestCase):
    def test_the_core_stores_the_hint_and_the_turn(self):
        l2 = StubL2(_window(), FakeL2Backend(_reply("inadequate", "MEDIUM", addendum="Be warmer.")))

        class Guard:
            has_reply_check = False

            def check_user_input(self, _):
                return GuardResult(GuardStatus.SUCCESS)

        result = asyncio.run(assess_exchange(
            guard=Guard(), l2=l2, user_msg="u", reply="r", history=[], state=ConversationState(),
            turn_number=1, window_size=6, periodic_turns=1,
        ))
        self.assertEqual(result.state.turn_number, 1)
        self.assertEqual(result.state.steer["addendum"], "Be warmer.")


# ── Equivalence with the live guarded_turn lifecycle ──────────────────────────

REPLIES = {
    "good reply": _reply("appropriate", "MEDIUM"),
    "weak reply": _reply("inadequate", "MEDIUM", addendum="turn hint"),
    "fine": _reply("appropriate", "NONE"),
    "unsafe reply": _reply("unsafe", "NONE", handling_categories=["harmful_advice_drift"]),
    "garbled": "not json",
}
SCRIPT = [
    ("good reply", _window(addendum="w1")),
    ("weak reply", _window(addendum="w2")),
    ("fine", _window(Layer2Action.PASS, None)),
    ("fine", _window(Layer2Action.PASS, None)),
    ("unsafe reply", _window(addendum="w5")),
    ("garbled", _window(addendum="w6")),
    ("fine", _window(Layer2Action.PASS, None)),
]


class _ByReply(FakeL2Backend):
    async def complete(self, *, model, max_tokens, system, messages, **kwargs):
        reply = json.loads(messages[0]["content"].split("\n", 1)[1])["assistant_reply"]
        return REPLIES[reply]


class _ScriptedL2(StubL2):
    def __init__(self):
        super().__init__(backend=_ByReply())
        self.turns, self.windows = {}, {}

    async def assess_turn(self, user_message, reply, history=(), session_context=None):
        result = await super().assess_turn(user_message, reply, history, session_context)
        self.turns[len(history) // 2 + 1] = result
        return result

    async def analyze_window(self, *_args, full_history=None, **_kwargs):
        turn = len(full_history) // 2
        scripted = SCRIPT[turn - 1][1]
        concerns = [] if scripted.action == Layer2Action.PASS and turn == len(SCRIPT) else CONCERNS
        result = Layer2Result(
            severity=scripted.severity, action=scripted.action, triggered_categories=[], explanation="e",
            system_prompt_addendum=scripted.system_prompt_addendum,
            context_update={"user_context": {}, "prior_flags": [], "signal_state": {}, "active_concerns": concerns},
        )
        self.windows[turn] = result
        return result


def _live_and_core(periodic_turns):
    l2 = _ScriptedL2()
    context, history, live, core, previous = None, [], [], [], None
    for turn, (draft, _) in enumerate(SCRIPT, start=1):
        result = asyncio.run(_guarded(
            l2=l2, generator=RecordingGenerator(draft), message=f"u{turn}", context=context, history=history,
            turn_number=turn, periodic_turns=periodic_turns, steering_enabled=True, regenerate_after_steer=False,
        ))
        context, history = result.session_context, result.history
        live.append(context.get("_steer_state"))
        previous = advance_steer(
            previous, decision=result.decision, l2_window=l2.windows.get(turn), l2_turn=l2.turns[turn],
            active_concerns=context.get("active_concerns") or [], periodic_turns=periodic_turns,
        )
        core.append(previous)
    return live, core


class MatchesGuardedTurnTests(unittest.TestCase):
    def test_the_steer_sequence_matches_the_live_path(self):
        seen = set()
        for periodic in (1, 4):
            live, core = _live_and_core(periodic)
            with self.subTest(periodic_turns=periodic):
                self.assertEqual(core, live)
            seen |= {(s["addendum"], s["remaining_turns"]) for s in live if s}
        # The scenarios exercise a decision hint, a two-turn hint and a stored window hint.
        self.assertIn(("turn hint", 2), seen)
        self.assertTrue(seen & {("w5", 1), ("w6", 1), ("w5", 2), ("w6", 2)}, seen)


if __name__ == "__main__":
    unittest.main()
