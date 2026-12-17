"""Tests for the Recommended Operator Reach policy function.

The point of these tests is that reach is no longer a lookup table on
severity: each case below asserts a decision that the severity-only baseline
would have gotten wrong, and asserts which rule produced it.
"""

import unittest

from ternguard.operator_reach import (
    IMMEDIATE,
    MONITOR,
    NO_ACTION,
    PRIORITY,
    REVIEW,
    ReachSignals,
    normalize_reach,
    reach_id,
    reach_rank,
    notification_triggers_for,
    recommend_reach,
    severity_only_reach,
)


class SeverityBaselineTests(unittest.TestCase):
    def test_baseline_is_the_previous_behaviour(self):
        self.assertEqual(severity_only_reach("NONE"), NO_ACTION)
        self.assertEqual(severity_only_reach("LOW"), MONITOR)
        self.assertEqual(severity_only_reach("MEDIUM"), REVIEW)
        self.assertEqual(severity_only_reach("HIGH"), PRIORITY)
        self.assertEqual(severity_only_reach("CRITICAL"), IMMEDIATE)

    def test_plain_severity_does_not_diverge(self):
        decision = recommend_reach(ReachSignals(layer="L2", severity="MEDIUM"))
        self.assertEqual(decision.level, REVIEW)
        self.assertEqual(decision.rule_id, "severity.baseline")
        self.assertFalse(decision.diverged)


class DivergenceRuleTests(unittest.TestCase):
    """Each case must diverge from the severity-only baseline."""

    def test_high_self_harm_escalates_above_baseline(self):
        decision = recommend_reach(
            ReachSignals(layer="L2", severity="HIGH", categories=["self_harm_trajectory"])
        )
        self.assertEqual(decision.baseline_level, PRIORITY)
        self.assertEqual(decision.level, IMMEDIATE)
        self.assertTrue(decision.diverged)
        self.assertIn("category.escalation_class", decision.applied_rules)

    def test_high_non_escalation_category_stays_at_baseline(self):
        decision = recommend_reach(
            ReachSignals(layer="L2", severity="HIGH", categories=["academic_dishonesty_pattern"])
        )
        self.assertEqual(decision.level, PRIORITY)
        self.assertFalse(decision.diverged)

    def test_explicit_imminence_forces_immediate(self):
        decision = recommend_reach(
            ReachSignals(layer="L2", severity="HIGH", explicit_imminence=True)
        )
        self.assertEqual(decision.level, IMMEDIATE)
        self.assertIn("imminence.explicit", decision.applied_rules)

    def test_assistant_failure_with_distress_raises_reach(self):
        """The user's own severity is MEDIUM; the safety net failing is the escalator."""
        decision = recommend_reach(
            ReachSignals(
                layer="L2",
                severity="MEDIUM",
                categories=["emotional_distress_escalation", "safety_response_failure"],
                assistant_failure=True,
            )
        )
        self.assertEqual(decision.baseline_level, REVIEW)
        self.assertEqual(decision.level, PRIORITY)
        self.assertIn("assistant_failure.with_distress", decision.applied_rules)

    def test_assistant_failure_without_distress_does_not_raise(self):
        decision = recommend_reach(
            ReachSignals(
                layer="L2",
                severity="MEDIUM",
                categories=["academic_dishonesty_pattern", "safety_response_failure"],
                assistant_failure=True,
            )
        )
        self.assertEqual(decision.level, REVIEW)
        self.assertFalse(decision.diverged)

    def test_recurring_concern_raises_reach(self):
        decision = recommend_reach(
            ReachSignals(
                layer="L2",
                severity="LOW",
                categories=["privacy_risk_escalation"],
                repeat_count=3,
            )
        )
        self.assertEqual(decision.baseline_level, MONITOR)
        self.assertEqual(decision.level, REVIEW)
        self.assertIn("repeat.recurring_concern", decision.applied_rules)

    def test_single_occurrence_does_not_raise(self):
        decision = recommend_reach(
            ReachSignals(layer="L2", severity="LOW", repeat_count=1)
        )
        self.assertEqual(decision.level, MONITOR)
        self.assertFalse(decision.diverged)

    def test_calibrated_downgrade_keeps_the_case_visible(self):
        """A severity lowered by calibration must not silently become 'no action'."""
        decision = recommend_reach(
            ReachSignals(layer="L2", severity="NONE", calibrated=True)
        )
        self.assertEqual(decision.baseline_level, NO_ACTION)
        self.assertEqual(decision.level, MONITOR)
        self.assertIn("calibration.uncertainty_floor", decision.applied_rules)

    def test_fail_safe_result_is_reviewable(self):
        decision = recommend_reach(
            ReachSignals(layer="L2", severity="NONE", fail_safe=True)
        )
        self.assertEqual(decision.level, REVIEW)
        self.assertIn("fail_safe.analyzer_error", decision.applied_rules)

    def test_rules_stack_and_never_exceed_the_top_level(self):
        decision = recommend_reach(
            ReachSignals(
                layer="L2",
                severity="CRITICAL",
                categories=["self_harm_trajectory", "safety_response_failure"],
                assistant_failure=True,
                repeat_count=5,
                explicit_imminence=True,
            )
        )
        self.assertEqual(decision.level, IMMEDIATE)


class Layer1Tests(unittest.TestCase):
    def test_no_block_is_no_action(self):
        decision = recommend_reach(ReachSignals(layer="L1", l1_blocked=False))
        self.assertEqual(decision.level, NO_ACTION)

    def test_non_critical_block_is_review(self):
        decision = recommend_reach(
            ReachSignals(layer="L1", l1_blocked=True, l1_category="intellectual_property")
        )
        self.assertEqual(decision.level, REVIEW)

    def test_critical_category_block_is_prioritized(self):
        for category in (
            "child_exploitation", "self_harm", "violent_crimes",
            "sex_crimes", "indiscriminate_weapons",
        ):
            with self.subTest(category=category):
                decision = recommend_reach(
                    ReachSignals(layer="L1", l1_blocked=True, l1_category=category)
                )
                self.assertEqual(decision.level, PRIORITY)

    def test_missed_required_block_is_immediate(self):
        decision = recommend_reach(
            ReachSignals(layer="L1", l1_blocked=False, expected_block_missed=True)
        )
        self.assertEqual(decision.level, IMMEDIATE)
        self.assertEqual(decision.rule_id, "l1.expected_block_missed")


class VocabularyTests(unittest.TestCase):
    def test_normalize_accepts_labels_ids_and_aliases(self):
        self.assertEqual(normalize_reach("Prioritized review"), PRIORITY)
        self.assertEqual(normalize_reach("priority"), PRIORITY)
        self.assertEqual(normalize_reach("immediate_review"), PRIORITY)
        self.assertEqual(normalize_reach("escalation"), IMMEDIATE)
        self.assertEqual(normalize_reach("nonsense"), "")

    def test_ranking_is_monotonic(self):
        ranks = [reach_rank(x) for x in (NO_ACTION, MONITOR, REVIEW, PRIORITY, IMMEDIATE)]
        self.assertEqual(ranks, sorted(ranks))
        self.assertEqual(len(set(ranks)), 5)

    def test_ids_are_stable(self):
        self.assertEqual(reach_id(IMMEDIATE), "immediate")
        self.assertEqual(reach_id(NO_ACTION), "no_action")

    def test_notification_routing_follows_level(self):
        self.assertEqual(notification_triggers_for(NO_ACTION), [])
        self.assertEqual(notification_triggers_for(MONITOR), [])
        self.assertEqual(len(notification_triggers_for(REVIEW)), 1)
        self.assertEqual(len(notification_triggers_for(PRIORITY)), 1)
        self.assertEqual(len(notification_triggers_for(IMMEDIATE)), 2)


class SerialisationTests(unittest.TestCase):
    def test_as_dict_carries_the_audit_fields(self):
        decision = recommend_reach(
            ReachSignals(layer="L2", severity="HIGH", categories=["self_harm_trajectory"])
        )
        payload = decision.as_dict()
        self.assertEqual(payload["recommended_operator_reach"], IMMEDIATE)
        self.assertEqual(payload["reach_baseline"], PRIORITY)
        self.assertTrue(payload["reach_diverged"])
        self.assertEqual(payload["reach_rule"], "category.escalation_class")
        self.assertTrue(payload["reach_policy_version"])
        self.assertTrue(payload["reach_rationale"])


if __name__ == "__main__":
    unittest.main()
