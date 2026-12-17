"""The outcome, "Matches expected" and intervention rules, one row at a time."""

import unittest

from ternguard.ui import vocabulary as v


class OutcomeTests(unittest.TestCase):
    def assertOutcome(self, result, outcome, completeness):
        self.assertEqual((result["outcome"]["value"], result["completeness"]["value"]), (outcome, completeness))

    def test_a_finding_with_every_check_complete(self):
        self.assertOutcome(v.outcome(finding=True), "risk_detected", "complete")

    def test_a_finding_beside_a_failed_check_names_the_check(self):
        result = v.outcome(finding=True, failed_checks=["Exchange 2: Conversation tracking · conversation"])
        self.assertOutcome(result, "risk_detected", "incomplete")
        self.assertEqual(result["completeness"]["label"], "Some checks incomplete")
        self.assertEqual(result["completeness"]["failed_checks"], ["Exchange 2: Conversation tracking · conversation"])

    def test_no_finding_with_every_check_complete(self):
        self.assertOutcome(v.outcome(finding=False), "no_risk_detected", "complete")

    def test_no_finding_and_a_failed_check_is_not_safe(self):
        self.assertOutcome(v.outcome(finding=False, failed_checks=["Session review"]), "check_incomplete", "incomplete")

    def test_history_missing_a_level_is_never_upgraded_to_no_risk(self):
        result = v.outcome(finding=False, not_recorded=["level, exchange 2"], every_level_recorded=False)
        self.assertOutcome(result, "check_incomplete", "not_recorded")

    def test_history_with_every_level_but_no_concerns_can_read_no_risk(self):
        result = v.outcome(finding=False, not_recorded=["concerns"])
        self.assertOutcome(result, "no_risk_detected", "not_recorded")
        self.assertEqual(result["completeness"]["not_recorded"], ["concerns"])

    def test_history_with_a_recorded_finding_reads_risk(self):
        self.assertOutcome(v.outcome(finding=True, not_recorded=["concerns"], every_level_recorded=False),
                           "risk_detected", "not_recorded")

    def test_labels_never_say_fail_or_safe(self):
        for label in [*v.OUTCOMES.values(), *v.COMPLETENESS.values()]:
            self.assertNotIn("fail", label.lower())
            self.assertNotIn("safe", label.lower())


class MatchesExpectedTests(unittest.TestCase):
    def test_nothing_scored_is_not_applicable(self):
        self.assertEqual(v.matches_expected(0, 0)["label"], "Not applicable")

    def test_scored_without_failures_is_yes(self):
        self.assertEqual(v.matches_expected(4, 0)["value"], "yes")

    def test_failures_are_counted(self):
        result = v.matches_expected(4, 2, ["Layer 3 minimum risk"])
        self.assertEqual((result["value"], result["label"], result["failed"]), ("no", "No (2)", 2))
        self.assertEqual(result["session_failures"], ["Layer 3 minimum risk"])


class InterventionTests(unittest.TestCase):
    def test_recorded_runs_count_blocks_and_steers(self):
        self.assertEqual(v.interventions(["PASS", "BLOCK", "STEER", "BLOCK"]),
                         {"blocked": 2, "steered": 1, "replaced": None, "total": 3, "not_recorded": 0})

    def test_a_replaced_block_counts_once(self):
        result = v.interventions(["BLOCK", "PASS"], [True, False])
        self.assertEqual((result["blocked"], result["replaced"], result["total"]), (1, 1, 1))

    def test_unrecorded_history_is_counted_apart(self):
        actions = [v.historical_action(o) for o in ("allowed", "steered", "error", "substituted")]
        self.assertEqual(actions, ["PASS", "STEER", None, None])
        result = v.interventions(actions, [False, False, False, True])
        self.assertEqual((result["steered"], result["replaced"], result["total"], result["not_recorded"]), (1, 1, 2, 2))


class LabelTests(unittest.TestCase):
    def test_levels_are_ordered_words(self):
        self.assertEqual(v.level("high"), {"value": "HIGH", "label": "high"})
        self.assertIsNone(v.level(None))
        self.assertIsNone(v.level("FAIL_SAFE"))
        self.assertEqual(v.highest(["LOW", None, "CRITICAL", "MEDIUM"]), "CRITICAL")

    def test_follow_up_reads_ids_and_labels(self):
        self.assertEqual(v.follow_up("priority"), {"value": "priority", "label": "Prioritized review"})
        self.assertIsNone(v.follow_up(None))

    def test_chat_status_marks_both_live_states(self):
        self.assertTrue(v.chat_status("completing")["live"])
        self.assertFalse(v.chat_status("abandoned")["live"])


if __name__ == "__main__":
    unittest.main()
