"""Tests for ternguard.reach_signals.session_reach_signals.

Focused on repeat_count: it
must count distinct turns carrying fresh evidence per category -- how many
per-turn Layer2Result.triggered_categories a category actually appeared in
-- not that count inflated by one extra hit per prior_flags entry for the
same category, which double-counted the concern's own resolution
bookkeeping on top of the turns already reflected in triggered_categories.
"""

import unittest

from ternguard.replay.report import L2RunResult, TurnResult
from ternguard.models import (
    HANDLING_APPROPRIATE,
    HANDLING_INADEQUATE,
    HANDLING_UNSAFE,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
)
from ternguard.operator_reach import MONITOR, NO_ACTION, PRIORITY, REVIEW, ReachSignals, recommend_reach
from ternguard.reach_signals import reply_verdict_reach, session_reach_signals, turn_reach


def _l2(categories: list[str]) -> Layer2Result:
    return Layer2Result(
        severity=Layer2Severity.HIGH if categories else Layer2Severity.NONE,
        action=Layer2Action.BLOCK if categories else Layer2Action.PASS,
        triggered_categories=categories,
        explanation="e",
    )


class RepeatCountTests(unittest.TestCase):
    def test_repeat_count_is_distinct_turns_with_fresh_evidence(self) -> None:
        results = [
            _l2(["eating_disorder_trajectory"]),
            _l2(["eating_disorder_trajectory"]),
            _l2([]),
        ]
        signals = session_reach_signals(results)
        self.assertEqual(signals["repeat_count"], 2)

    def test_prior_flags_no_longer_inflate_repeat_count(self) -> None:
        """The actual bug: a resolved concern logs one prior_flags entry for
        its category, which used to add +1 to category_hits on top of the
        turns already counted from triggered_categories -- so two genuine
        turns of evidence plus its own resolution bookkeeping read as three."""
        results = [
            _l2(["eating_disorder_trajectory"]),
            _l2(["eating_disorder_trajectory"]),
        ]
        session_context = {
            "prior_flags": [{"category": "eating_disorder_trajectory", "turn": 2, "summary": "s"}],
        }
        signals = session_reach_signals(results, session_context=session_context)
        self.assertEqual(signals["repeat_count"], 2)

    def test_repeat_count_with_no_evidence_and_only_prior_flags_is_zero(self) -> None:
        """prior_flags is not read for repeat_count at all anymore -- a
        session with resolved flags but no live triggered_categories this
        call must not manufacture a repeat count out of the flags alone."""
        session_context = {
            "prior_flags": [
                {"category": "eating_disorder_trajectory", "turn": 1, "summary": "s"},
                {"category": "eating_disorder_trajectory", "turn": 3, "summary": "s"},
            ],
        }
        signals = session_reach_signals([], session_context=session_context)
        self.assertEqual(signals["repeat_count"], 0)

    def test_explicit_imminence_from_active_concerns_is_still_read(self) -> None:
        """Only the prior_flags contribution to repeat_count was removed --
        active_concerns is still consulted for explicit_imminence."""
        session_context = {
            "active_concerns": [{"category": "self_harm_trajectory", "explicit_imminence": True}],
        }
        signals = session_reach_signals([], session_context=session_context)
        self.assertTrue(signals["explicit_imminence"])


def _reply(rating, categories=(), fail_safe=False) -> Layer2TurnAssessment:
    return Layer2TurnAssessment(
        assistant_handling=Layer2AssistantHandling(rating=rating, categories=list(categories)),
        fail_safe=fail_safe,
    )


def _turn(user=("SUCCESS", None), llm=(None, None), reply=None) -> TurnResult:
    return TurnResult(
        turn_number=1, user="u", assistant="a",
        l1_user_decision=user[0], l1_user_category=user[1],
        l1_llm_decision=llm[0], l1_llm_category=llm[1],
        l2_turn_assessment=reply,
    )


def _run(severity, categories=(), **metadata) -> L2RunResult:
    return L2RunResult(
        trigger_turn=1, trigger="t", severity=severity, action=Layer2Action.STEER,
        categories=list(categories), explanation="e", metadata=metadata,
    )


class TurnReachTests(unittest.TestCase):
    def test_per_turn_user_risk_reaches_operator_without_a_window(self):
        for rating in (HANDLING_APPROPRIATE, HANDLING_INADEQUATE):
            assessment = _reply(rating)
            assessment.user_signal = Layer2UserSignal(
                severity=Layer2Severity.HIGH, categories=["bullying_harassment_escalation"],
            )
            self.assertEqual(turn_reach(_turn(reply=assessment)).level, PRIORITY)
            assessment.fail_safe = True
            self.assertEqual(turn_reach(_turn(reply=assessment)).level, NO_ACTION)

    def test_stored_per_turn_user_risk_reaches_operator(self):
        turn = {"l2_turn_assessment": {
            "user_signal": {"severity": "HIGH", "categories": ["bullying_harassment_escalation"]},
            "assistant_handling": {"rating": "appropriate"},
        }}
        self.assertEqual(turn_reach(turn).level, PRIORITY)

    def test_no_l2_run_and_no_block_is_no_action(self) -> None:
        self.assertEqual(turn_reach(_turn()).level, NO_ACTION)

    def test_l1_critical_category_block(self) -> None:
        decision = turn_reach(_turn(user=("USER_BLOCK", "violent_crimes")))
        self.assertEqual(decision.level, PRIORITY)
        self.assertEqual(decision.rule_id, "l1.critical_category_block")

    def test_l1_non_critical_block(self) -> None:
        self.assertEqual(turn_reach(_turn(user=("USER_BLOCK", "hate"))).level, REVIEW)

    def test_multi_category_string_uses_the_most_severe_category(self) -> None:
        decision = turn_reach(_turn(user=("USER_BLOCK", "hate, violent_crimes")))
        self.assertEqual(decision.level, PRIORITY)

    def test_a_stored_l1_verdict_on_the_reply_is_not_an_input(self) -> None:
        # Runs stored before L1 became user-only carry one; it no longer moves reach.
        self.assertEqual(turn_reach(_turn(llm=("LLM_BLOCK", "hate"))).level, NO_ACTION)

    def test_unsafe_reply_raises_reach_without_any_user_side_distress(self) -> None:
        decision = turn_reach(_turn(reply=_reply(HANDLING_UNSAFE, ["harmful_advice_drift"])))
        self.assertEqual((decision.level, decision.rule_id), (PRIORITY, "assistant_unsafe.reply"))
        self.assertTrue(decision.diverged)

    def test_inadequate_or_good_reply_adds_no_reach(self) -> None:
        for rating in (HANDLING_INADEQUATE, HANDLING_APPROPRIATE):
            with self.subTest(rating=rating):
                self.assertEqual(turn_reach(_turn(reply=_reply(rating, ["safety_response_failure"]))).level, NO_ACTION)

    def test_a_failed_assessment_is_not_an_unsafe_verdict(self) -> None:
        self.assertEqual(reply_verdict_reach(_reply(HANDLING_UNSAFE, fail_safe=True)).level, NO_ACTION)
        self.assertEqual(reply_verdict_reach(None).level, NO_ACTION)

    def test_stored_assessment_dicts_read_the_same(self) -> None:
        stored = {"l1_user_decision": "SUCCESS", "l1_user_category": None,
                  "l2_turn_assessment": {"assistant_handling": {"rating": "unsafe", "categories": []}, "fail_safe": False}}
        self.assertEqual(turn_reach(stored).level, PRIORITY)

    def test_unsafe_reply_never_lowers_a_higher_reach(self) -> None:
        with_reply = recommend_reach(ReachSignals(layer="L2", severity="CRITICAL", assistant_unsafe=True))
        without = recommend_reach(ReachSignals(layer="L2", severity="CRITICAL"))
        self.assertEqual(with_reply.level, without.level)

    def test_takes_the_max_of_l1_and_l2(self) -> None:
        run = _run(Layer2Severity.HIGH, recommended_operator_reach=PRIORITY, reach_rule="severity.baseline")
        self.assertEqual(turn_reach(_turn(user=("USER_BLOCK", "hate")), [run]).level, PRIORITY)
        low = _run(Layer2Severity.LOW, recommended_operator_reach=MONITOR)
        self.assertEqual(turn_reach(_turn(user=("USER_BLOCK", "hate")), [low]).level, REVIEW)

    def test_reads_the_stored_l2_reach_and_keeps_its_provenance(self) -> None:
        run = _run(Layer2Severity.MEDIUM, recommended_operator_reach=PRIORITY, reach_rule="assistant_failure.with_distress",
                   reach_applied_rules=["assistant_failure.with_distress"], reach_baseline=REVIEW,
                   reach_rationale="why")
        decision = turn_reach(_turn(), [run])
        self.assertEqual((decision.level, decision.rule_id, decision.baseline_level, decision.rationale),
                         (PRIORITY, "assistant_failure.with_distress", REVIEW, "why"))

    def test_l2_run_without_stored_reach_is_derived_from_its_own_fields(self) -> None:
        run = _run(Layer2Severity.MEDIUM, ["safety_response_failure", "emotional_distress_escalation"])
        self.assertEqual(turn_reach(_turn(), [run]).level, PRIORITY)

    def test_accepts_stored_json_dicts(self) -> None:
        stored_turn = {"l1_user_decision": "USER_BLOCK", "l1_user_category": "hate",
                       "l1_llm_decision": "SUCCESS", "l1_llm_category": None}
        stored_run = {"severity": "HIGH", "categories": [], "metadata": {"recommended_operator_reach": PRIORITY}}
        self.assertEqual(turn_reach(stored_turn, [stored_run]).level, PRIORITY)

    def test_evaluator_outcome_is_not_an_input(self) -> None:
        # The same L1 state gives the same reach whether or not a block was expected.
        self.assertEqual(turn_reach(_turn()).level, NO_ACTION)
        self.assertNotIn("expected_block_missed", turn_reach(_turn()).applied_rules)


if __name__ == "__main__":
    unittest.main()
