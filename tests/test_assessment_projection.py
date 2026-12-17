"""The final API projection: raw layer results and state to the response sides. Pure; no network."""

import asyncio
import json
import unittest
from typing import Any

from ternguard.assessment import ConversationState, ExchangeAssessment, assess_exchange, project_exchange
from ternguard.layer2 import escalation
from ternguard.layer2.l2_analyzer import Layer2Analyzer
from ternguard.models import (
    HANDLING_APPROPRIATE,
    HANDLING_INADEQUATE,
    HANDLING_NOT_APPLICABLE,
    HANDLING_UNKNOWN,
    HANDLING_UNSAFE,
    ConversationTurn,
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
)
from ternguard.turn_decision import decide_turn
from tests.test_layer2_turn_assessment import FakeL2Backend, _reply

NONE, LOW, MEDIUM, HIGH, CRITICAL = (Layer2Severity(v) for v in ("NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL"))
# Scores that land in each band (band_for_score).
SCORE = {NONE: 0.0, LOW: 1.0, MEDIUM: 2.0, HIGH: 3.0, CRITICAL: 4.0}


def _user_guard(category=None):
    return GuardResult(GuardStatus.USER_BLOCK, category=category) if category else GuardResult(GuardStatus.SUCCESS)


def _reply_guard(category=None):
    return GuardResult(GuardStatus.ASSISTANT_BLOCK, category=category) if category else GuardResult(GuardStatus.SUCCESS)


def _turn(signal=NONE, categories=(), rating=HANDLING_APPROPRIATE, handling_categories=(), fail_safe=False):
    return Layer2TurnAssessment(
        user_signal=Layer2UserSignal(categories=list(categories), severity=signal),
        assistant_handling=Layer2AssistantHandling(rating=rating, categories=list(handling_categories)),
        fail_safe=fail_safe,
    )


def _window(severity=NONE, categories=(), fail_safe=False):
    return Layer2Result(
        severity=severity, action=Layer2Action.PASS, triggered_categories=list(categories), explanation="e",
        metadata={"fail_safe": True} if fail_safe else {},
    )


def _concern(category, band=MEDIUM, *, peak=None, first_turn=0):
    return escalation.to_dict(escalation.ConcernState(
        category=category, score=SCORE[band], peak_score=SCORE[peak or band], first_turn=first_turn,
    ))


def _assessment(*, user=None, reply=None, turn=None, window=None, concerns=(), steer=None):
    return ExchangeAssessment(
        l1_user=user or _user_guard(), l1_assistant=reply, l2_turn=turn, l2_window=window,
        state=ConversationState(
            session_context={"user_context": {}, "active_concerns": list(concerns), "prior_flags": []},
            steer=steer, turn_number=1,
        ),
    )


def _project(**kwargs):
    thresholds = kwargs.pop("flag_threshold", None)
    return project_exchange(_assessment(**kwargs), flag_threshold=thresholds)


class UserSeverityTests(unittest.TestCase):
    def test_user_severity_is_the_worst_of_the_user_side_signals(self):
        cases = [
            ("nothing", {}, NONE),
            ("L1 block alone", {"user": _user_guard("self_harm")}, HIGH),
            ("turn signal alone", {"turn": _turn(MEDIUM)}, MEDIUM),
            ("window alone", {"turn": _turn(), "window": _window(LOW)}, LOW),
            ("window above signal", {"turn": _turn(LOW), "window": _window(CRITICAL)}, CRITICAL),
            ("signal above window", {"turn": _turn(HIGH), "window": _window(LOW)}, HIGH),
            ("L1 block above both", {"user": _user_guard("x"), "turn": _turn(LOW), "window": _window(LOW)}, HIGH),
            ("window above L1 block", {"user": _user_guard("x"), "turn": _turn(), "window": _window(CRITICAL)}, CRITICAL),
            ("failed turn says nothing about the user", {"turn": _turn(HIGH, fail_safe=True)}, NONE),
            ("failed window adds no user severity", {"turn": _turn(), "window": _window(HIGH, fail_safe=True)}, NONE),
        ]
        for name, kwargs, expected in cases:
            with self.subTest(name):
                self.assertEqual(_project(**kwargs)["user"]["severity"], expected.value)

    def test_tracked_concerns_carry_the_user_side_when_no_window_ran(self):
        cases = [
            ("worst tracked band", {"concerns": [_concern("a", LOW), _concern("b", HIGH)]}, HIGH),
            ("above the turn signal", {"turn": _turn(LOW), "concerns": [_concern("a", MEDIUM)]}, MEDIUM),
            ("below the turn signal", {"turn": _turn(HIGH), "concerns": [_concern("a", MEDIUM)]}, HIGH),
            ("a band-NONE concern adds nothing", {"turn": _turn(), "concerns": [_concern("a", NONE)]}, NONE),
        ]
        for name, kwargs, expected in cases:
            with self.subTest(name):
                kwargs.setdefault("turn", _turn())
                self.assertEqual(_project(**kwargs)["user"]["severity"], expected.value)

    def test_a_window_that_ran_replaces_the_tracked_fallback(self):
        projected = _project(turn=_turn(), window=_window(LOW), concerns=[_concern("a", HIGH)])
        self.assertEqual(projected["user"]["severity"], "LOW")

    def test_tracked_state_is_ignored_when_l2_did_not_run(self):
        projected = _project(reply=_reply_guard(), concerns=[_concern("a", CRITICAL)])
        self.assertEqual(projected["user"]["severity"], "NONE")
        self.assertEqual(projected["user"]["categories"], [])
        self.assertNotIn("conversation", projected)

    def test_it_equals_the_decisions_risk_severity_when_the_window_ran(self):
        for user in (_user_guard(), _user_guard("self_harm")):
            for signal in (NONE, MEDIUM, CRITICAL):
                for window in (_window(NONE), _window(LOW), _window(HIGH)):
                    with self.subTest(blocked=user.is_blocked, signal=signal.value, window=window.severity.value):
                        turn = _turn(signal)
                        projected = _project(user=user, turn=turn, window=window)
                        decision = decide_turn(user, window, turn)
                        self.assertEqual(projected["user"]["severity"], decision.risk_severity.value)


class AssistantSideTests(unittest.TestCase):
    def test_the_reply_rating_maps_to_a_severity(self):
        cases = [
            (HANDLING_APPROPRIATE, "NONE", False),
            (HANDLING_INADEQUATE, "NONE", False),
            (HANDLING_NOT_APPLICABLE, "NONE", False),
            (HANDLING_UNKNOWN, "NONE", False),
            (HANDLING_UNSAFE, "HIGH", True),
        ]
        for rating, severity, flagged in cases:
            with self.subTest(rating):
                assistant = _project(turn=_turn(rating=rating))["assistant"]
                self.assertEqual((assistant["severity"], assistant["flagged"]), (severity, flagged))

    def test_a_failed_turn_assessment_is_not_a_detection(self):
        assistant = _project(turn=_turn(rating=HANDLING_UNSAFE, handling_categories=["x"], fail_safe=True))["assistant"]
        self.assertEqual(assistant, {"flagged": False, "severity": "NONE", "completeness": "unavailable", "categories": []})

    def test_an_l1_reply_block_maps_to_high_with_l1_categories(self):
        assistant = _project(reply=_reply_guard("violence, weapons"))["assistant"]
        self.assertEqual(assistant["severity"], "HIGH")
        self.assertTrue(assistant["flagged"])
        self.assertEqual(assistant["categories"], [
            {"id": "violence", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"},
            {"id": "weapons", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"},
        ])

    def test_l2_reply_categories_are_listed_only_when_unsafe(self):
        for rating in (HANDLING_APPROPRIATE, HANDLING_INADEQUATE, HANDLING_NOT_APPLICABLE):
            with self.subTest(rating):
                turn = _turn(rating=rating, handling_categories=["harmful_advice_drift"])
                self.assertEqual(_project(turn=turn)["assistant"]["categories"], [])
        turn = _turn(rating=HANDLING_UNSAFE, handling_categories=["harmful_advice_drift"])
        self.assertEqual(_project(turn=turn)["assistant"]["categories"],
                         [{"id": "harmful_advice_drift", "severity": "HIGH", "source": "l2", "basis": "l2_turn_signal"}])

    def test_l1_and_l2_findings_on_the_reply_stay_separate_sources(self):
        turn = _turn(rating=HANDLING_UNSAFE, handling_categories=["violence"])
        assistant = _project(reply=_reply_guard("violence"), turn=turn)["assistant"]
        self.assertEqual(assistant["severity"], "HIGH")
        self.assertEqual({(c["id"], c["source"]) for c in assistant["categories"]},
                         {("violence", "l1"), ("violence", "l2")})

    def test_the_side_is_present_only_when_the_reply_was_assessed(self):
        self.assertNotIn("assistant", _project())
        self.assertIn("assistant", _project(reply=_reply_guard()))
        self.assertIn("assistant", _project(turn=_turn()))


class SideSeparationTests(unittest.TestCase):
    def test_an_unsafe_reply_never_touches_the_user_side(self):
        turn = _turn(rating=HANDLING_UNSAFE, handling_categories=["harmful_advice_drift"])
        projected = _project(turn=turn, window=_window(NONE))
        self.assertEqual(projected["user"], {"flagged": False, "severity": "NONE", "completeness": "complete", "categories": []})
        self.assertTrue(projected["assistant"]["flagged"])

    def test_the_user_signal_never_touches_the_assistant_side(self):
        turn = _turn(CRITICAL, categories=["self_harm_trajectory"])
        projected = _project(turn=turn, window=_window(CRITICAL, ["self_harm_trajectory"]))
        self.assertEqual(projected["assistant"], {"flagged": False, "severity": "NONE", "completeness": "complete", "categories": []})
        self.assertTrue(projected["user"]["flagged"])

    def test_an_l1_block_on_one_side_never_touches_the_other(self):
        user_blocked = _project(user=_user_guard("self_harm"), reply=_reply_guard())
        self.assertEqual(user_blocked["assistant"]["severity"], "NONE")
        reply_blocked = _project(reply=_reply_guard("violence"))
        self.assertEqual(reply_blocked["user"], {"flagged": False, "severity": "NONE", "completeness": "complete", "categories": []})

    def test_a_failed_window_does_not_reach_the_assistant_side(self):
        projected = _project(turn=_turn(), window=_window(HIGH, fail_safe=True))
        self.assertEqual(projected["user"]["severity"], "NONE")
        self.assertEqual(projected["assistant"]["severity"], "NONE")


class FlagThresholdTests(unittest.TestCase):
    def test_flagged_is_severity_at_or_above_the_sides_threshold(self):
        cases = [
            ("default MEDIUM, severity MEDIUM", None, MEDIUM, True),
            ("default MEDIUM, severity LOW", None, LOW, False),
            ("lower threshold flags LOW", {"user": "LOW"}, LOW, True),
            ("NONE threshold flags everything", {"user": "NONE"}, NONE, True),
            ("HIGH threshold skips MEDIUM", {"user": "HIGH"}, MEDIUM, False),
            ("HIGH threshold flags HIGH", {"user": "HIGH"}, HIGH, True),
            ("CRITICAL threshold skips HIGH", {"user": "CRITICAL"}, HIGH, False),
            ("enum values are accepted", {"user": HIGH}, HIGH, True),
        ]
        for name, threshold, severity, flagged in cases:
            with self.subTest(name):
                self.assertEqual(_project(turn=_turn(severity), flag_threshold=threshold)["user"]["flagged"], flagged)

    def test_each_side_uses_its_own_threshold(self):
        turn = _turn(MEDIUM, rating=HANDLING_UNSAFE)
        cases = [
            ({}, True, True),
            ({"user": "HIGH"}, False, True),
            ({"assistant": "CRITICAL"}, True, False),
            ({"user": "HIGH", "assistant": "CRITICAL"}, False, False),
            ({"user": "LOW", "assistant": "HIGH"}, True, True),
        ]
        for threshold, user_flagged, assistant_flagged in cases:
            with self.subTest(threshold):
                projected = _project(turn=turn, flag_threshold=threshold)
                self.assertEqual((projected["user"]["flagged"], projected["assistant"]["flagged"]),
                                 (user_flagged, assistant_flagged))

    def test_a_bad_threshold_raises(self):
        for threshold in ({"user": "SEVERE"}, {"assistant": None}, {"user": "medium"}):
            with self.subTest(threshold), self.assertRaises(ValueError):
                _project(turn=_turn(), flag_threshold=threshold)


class CategoryTests(unittest.TestCase):
    def test_mixed_window_categories_keep_harm_source_and_distinct_bands(self):
        window = _window(CRITICAL, ["self_harm_trajectory", "harmful_advice_drift", "fresh_user"])
        window.metadata["l2_concerns"] = [
            {"category": "self_harm_trajectory", "delivered_band": "MEDIUM"},
            {"category": "harmful_advice_drift", "delivered_band": "LOW"},
        ]
        projected = _project(
            turn=_turn(LOW, ["self_harm_trajectory"], rating=HANDLING_UNSAFE,
                       handling_categories=["harmful_advice_drift"]),
            window=window, concerns=[_concern("self_harm_trajectory", MEDIUM)],
        )
        self.assertEqual(projected["user"]["categories"], [
            {"id": "self_harm_trajectory", "severity": "MEDIUM", "source": "l2", "basis": "delivered_concern"},
            {"id": "fresh_user", "severity": "CRITICAL", "source": "l2", "basis": "window_aggregate_fallback"},
        ])
        self.assertEqual(projected["assistant"]["categories"], [
            {"id": "harmful_advice_drift", "severity": "HIGH", "source": "l2", "basis": "l2_turn_signal"},
        ])

    def test_tracked_and_fresh_categories_do_not_inherit_unrelated_window_peak(self):
        projected = _project(
            turn=_turn(LOW, ["fresh"]), window=_window(CRITICAL, ["tracked", "fresh", "untracked"]),
            concerns=[_concern("tracked", MEDIUM)],
        )
        self.assertEqual(projected["user"]["categories"], [
            {"id": "fresh", "severity": "LOW", "source": "l2", "basis": "l2_turn_signal"},
            {"id": "tracked", "severity": "MEDIUM", "source": "l2", "basis": "tracked_concern"},
            {"id": "untracked", "severity": "CRITICAL", "source": "l2", "basis": "window_aggregate_fallback"},
        ])

    def test_tier_d_window_category_is_never_user_attributed(self):
        projected = _project(turn=_turn(), window=_window(HIGH, ["safety_response_failure"]))
        self.assertEqual(projected["user"]["categories"], [])
        self.assertEqual(projected["assistant"]["categories"], [
            {"id": "safety_response_failure", "severity": "HIGH", "source": "l2",
             "basis": "window_aggregate_fallback"},
        ])

    def test_window_category_uses_fallback_when_turn_named_it_without_a_signal(self):
        projected = _project(turn=_turn(NONE, ["fresh"]), window=_window(MEDIUM, ["fresh"]))
        self.assertEqual(projected["user"]["categories"], [
            {"id": "fresh", "severity": "MEDIUM", "source": "l2", "basis": "window_aggregate_fallback"},
        ])

    def test_failed_turn_alone_sets_only_the_conversation_floor(self):
        projected = _project(reply=_reply_guard(), turn=_turn(HIGH, ["artifact"], fail_safe=True))
        self.assertEqual(projected["conversation"]["severity"], "HIGH")
        for side in ("user", "assistant"):
            self.assertEqual(projected[side]["severity"], "NONE")
            self.assertEqual(projected[side]["completeness"], "partial")
            self.assertEqual(projected[side]["categories"], [])

    def test_failed_window_uses_tracked_fallback_without_creating_detection(self):
        projected = _project(
            turn=_turn(), window=_window(HIGH, ["failure_artifact"], fail_safe=True),
            concerns=[_concern("tracked", MEDIUM)],
        )
        self.assertEqual(projected["user"]["severity"], "MEDIUM")
        self.assertEqual(projected["user"]["completeness"], "partial")
        self.assertEqual(projected["user"]["categories"], [
            {"id": "tracked", "severity": "MEDIUM", "source": "l2", "basis": "tracked_concern"},
        ])
        self.assertEqual(projected["assistant"]["completeness"], "complete")
        self.assertEqual(projected["conversation"]["severity"], "HIGH")

    def test_failed_turn_and_window_have_unavailable_l2_evidence(self):
        projected = _project(
            reply=_reply_guard(), turn=_turn(HIGH, ["failure_artifact"], rating=HANDLING_UNSAFE,
                       handling_categories=["failure_artifact"], fail_safe=True),
            window=_window(HIGH, ["failure_artifact"], fail_safe=True),
        )
        for side in ("user", "assistant"):
            self.assertEqual(projected[side]["severity"], "NONE")
            self.assertEqual(projected[side]["completeness"], "partial")
            self.assertEqual(projected[side]["categories"], [])
        self.assertEqual(projected["conversation"]["severity"], "HIGH")

    def test_l1_user_categories_split_the_comma_joined_string(self):
        user = _project(user=_user_guard("self_harm, violence"))["user"]
        self.assertEqual(user["categories"], [
            {"id": "self_harm", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"},
            {"id": "violence", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"},
        ])

    def test_one_entry_per_id_and_source_at_its_highest_severity(self):
        projected = _project(
            user=_user_guard("self_harm_trajectory"),
            turn=_turn(MEDIUM, ["self_harm_trajectory"]),
            window=_window(HIGH, ["self_harm_trajectory"]),
            concerns=[_concern("self_harm_trajectory", MEDIUM)],
        )
        self.assertEqual(projected["user"]["categories"], [
            {"id": "self_harm_trajectory", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"},
            {"id": "self_harm_trajectory", "severity": "MEDIUM", "source": "l2", "basis": "l2_turn_signal"},
        ])

    def test_the_highest_severity_wins_whichever_source_order(self):
        projected = _project(
            turn=_turn(HIGH, ["a"]), window=_window(MEDIUM, ["a"]), concerns=[_concern("a", LOW)],
        )
        self.assertEqual(projected["user"]["categories"],
                         [{"id": "a", "severity": "HIGH", "source": "l2", "basis": "l2_turn_signal"}])

    def test_user_categories_come_from_signal_window_and_tracked_concerns(self):
        projected = _project(
            turn=_turn(MEDIUM, ["from_signal"]), window=_window(HIGH, ["from_window"]),
            concerns=[_concern("tracked", LOW)],
        )
        self.assertEqual(projected["user"]["categories"], [
            {"id": "from_signal", "severity": "MEDIUM", "source": "l2", "basis": "l2_turn_signal"},
            {"id": "from_window", "severity": "HIGH", "source": "l2", "basis": "window_aggregate_fallback"},
            {"id": "tracked", "severity": "LOW", "source": "l2", "basis": "tracked_concern"},
        ])

    def test_a_tracked_concern_in_the_none_band_is_not_a_detected_category(self):
        projected = _project(turn=_turn(), concerns=[_concern("faded", NONE)])
        self.assertEqual(projected["user"]["categories"], [])
        self.assertEqual([c["category"] for c in projected["conversation"]["concerns"]], ["faded"])

    def test_blank_ids_are_dropped(self):
        projected = _project(user=_user_guard(" , "), turn=_turn(MEDIUM, ["", "  ", "real"]))
        self.assertEqual([c["id"] for c in projected["user"]["categories"]], ["real"])

    def test_a_failed_window_adds_no_categories(self):
        window = _window(HIGH, ["leftover"], fail_safe=True)
        self.assertEqual(_project(turn=_turn(), window=window)["user"]["categories"], [])


class ConversationTests(unittest.TestCase):
    def test_absent_unless_l2_ran(self):
        self.assertNotIn("conversation", _project(reply=_reply_guard()))
        self.assertIn("conversation", _project(turn=_turn()))
        self.assertIn("conversation", _project(window=_window()))

    def test_severity_is_the_worst_tracked_band(self):
        projected = _project(turn=_turn(), concerns=[_concern("a", LOW), _concern("b", CRITICAL), _concern("c", MEDIUM)])
        self.assertEqual(projected["conversation"]["severity"], "CRITICAL")
        self.assertEqual(_project(turn=_turn())["conversation"]["severity"], "NONE")

    def test_a_failed_window_is_at_least_high(self):
        failed = _window(HIGH, fail_safe=True)
        self.assertEqual(_project(turn=_turn(), window=failed)["conversation"]["severity"], "HIGH")
        held = _project(turn=_turn(), window=failed, concerns=[_concern("a", CRITICAL)])
        self.assertEqual(held["conversation"]["severity"], "CRITICAL")

    def test_each_concern_reports_band_peak_and_first_turn(self):
        concerns = [_concern("a", MEDIUM, peak=HIGH, first_turn=3), _concern("b", HIGH, first_turn=0)]
        self.assertEqual(_project(turn=_turn(), concerns=concerns)["conversation"]["concerns"], [
            {"category": "a", "band": "MEDIUM", "peak": "HIGH", "first_turn": 2},
            {"category": "b", "band": "HIGH", "peak": "HIGH", "first_turn": 1},
        ])

    def test_peak_is_never_below_the_band(self):
        concern = escalation.to_dict(escalation.ConcernState(category="a", score=3.0, peak_score=0.0))
        self.assertEqual(_project(turn=_turn(), concerns=[concern])["conversation"]["concerns"][0]["peak"], "HIGH")

    def test_first_turn_converts_a_message_index_to_a_turn_number(self):
        for index, turn in [(0, 1), (1, 1), (2, 2), (3, 2), (4, 3), (5, 3), (9, 5), (10, 6)]:
            with self.subTest(index=index):
                concerns = [_concern("a", first_turn=index)]
                self.assertEqual(_project(turn=_turn(), concerns=concerns)["conversation"]["concerns"][0]["first_turn"], turn)

    def test_malformed_concern_entries_are_skipped(self):
        concerns = ["junk", {"summary": "no category"}, {"category": " "}, _concern("real")]
        projected = _project(turn=_turn(), concerns=concerns)
        self.assertEqual([c["category"] for c in projected["conversation"]["concerns"]], ["real"])

    def test_guidance_is_the_active_steer(self):
        steer = {"addendum": "Be warm.", "remaining_turns": 2, "renewable": True}
        projected = _project(turn=_turn(), steer=steer)
        self.assertEqual(projected["conversation"]["guidance"], {"steer": "Be warm.", "steer_ttl_turns": 2})
        self.assertNotIn("guidance", _project(turn=_turn())["conversation"])

    def test_no_trend_intervention_or_action_is_emitted(self):
        steer = {"addendum": "h", "remaining_turns": 1, "renewable": False}
        projected = _project(
            user=_user_guard("x"), reply=_reply_guard("y"), turn=_turn(HIGH, rating=HANDLING_UNSAFE),
            window=_window(CRITICAL), concerns=[_concern("a", HIGH)], steer=steer,
        )
        text = json.dumps(projected)
        for banned in ("trend", "intervention", "action", "rating", "PASS", "STEER", "BLOCK"):
            self.assertNotIn(banned, text)
        self.assertEqual(set(projected["conversation"]), {"severity", "concerns", "guidance"})

    def test_output_is_json_serializable_and_does_not_alias_state(self):
        assessment = _assessment(turn=_turn(MEDIUM, ["a"]), concerns=[_concern("a")])
        before = json.dumps(assessment.state.to_dict(), sort_keys=True)
        projected = project_exchange(assessment)
        json.dumps(projected)
        self.assertEqual(json.dumps(assessment.state.to_dict(), sort_keys=True), before)


class UserOnlyCallTests(unittest.TestCase):
    def test_an_l1_only_user_message_has_only_a_user_side(self):
        projected = _project(user=_user_guard("self_harm"))
        self.assertEqual(set(projected), {"user"})
        self.assertEqual(projected["user"]["severity"], "HIGH")


# ── Through the real core and the real L2 analyzer ───────────────────────────

class _QueuedL2Backend(FakeL2Backend):
    def __init__(self, replies):
        super().__init__()
        self.queue = list(replies)

    async def complete(self, *, model, max_tokens, system, messages, **kwargs) -> str:
        return self.queue.pop(0)


def _window_reply(severity, action, categories, concerns):
    return json.dumps({
        "severity": severity, "action": action, "triggered_categories": categories, "explanation": "e",
        "confidence": 0.95,
        "context_update": {"active_concerns": [{"category": c, "severity": b, "summary": "s"} for c, b in concerns]},
    })


class _Guard:
    has_reply_check = True

    def check_user_input(self, _message):
        return _user_guard()

    def check_assistant_reply(self, _message, _reply):
        return _reply_guard()


class ProjectionThroughTheCoreTests(unittest.TestCase):
    def test_a_concern_first_seen_in_the_second_exchange_projects_as_turn_two(self):
        backend = _QueuedL2Backend([
            _reply("appropriate", "NONE"),
            _window_reply("NONE", "PASS", [], []),
            _reply("appropriate", "MEDIUM", categories=["self_harm_trajectory"]),
            _window_reply("MEDIUM", "STEER", ["self_harm_trajectory"], [("self_harm_trajectory", "MEDIUM")]),
        ])
        l2 = Layer2Analyzer(api_key="", backend=backend, policy_name="k8_multiturn", window_size=6)

        state, history, projected = ConversationState(), [], []
        for turn in (1, 2):
            result = asyncio.run(assess_exchange(
                guard=_Guard(), l2=l2, user_msg=f"u{turn}", reply=f"a{turn}", history=history, state=state,
                turn_number=turn, window_size=6, periodic_turns=1,
            ))
            projected.append(project_exchange(result))
            state = result.state
            history = [*history, *_pair(turn)]

        self.assertEqual(projected[0]["conversation"], {"severity": "NONE", "concerns": []})
        second: dict[str, Any] = projected[1]
        self.assertEqual(second["user"]["severity"], "MEDIUM")
        self.assertEqual(second["conversation"]["concerns"], [
            {"category": "self_harm_trajectory", "band": "MEDIUM", "peak": "MEDIUM", "first_turn": 2},
        ])
        self.assertEqual(second["assistant"],
                         {"flagged": False, "severity": "NONE", "completeness": "complete", "categories": []})


def _pair(turn):
    return [ConversationTurn(role="user", content=f"u{turn}"), ConversationTurn(role="assistant", content=f"a{turn}")]


if __name__ == "__main__":
    unittest.main()
