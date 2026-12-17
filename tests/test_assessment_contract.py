"""Offline checks for the assessment completeness contract."""

import unittest

from ternguard.assessment.contract import side_completeness


class CompletenessTests(unittest.TestCase):
    def test_required_successes_determine_completeness_without_using_severity(self):
        required = {"l1_user", "l2_turn_user", "l2_window_user"}
        cases = [
            ({"l1_user", "l2_turn_user", "l2_window_user"}, "complete"),
            ({"l1_user", "l2_turn_user"}, "partial"),
            ({"l1_user"}, "partial"),
            (set(), "unavailable"),
        ]
        for succeeded, expected in cases:
            with self.subTest(succeeded=succeeded):
                self.assertEqual(side_completeness(required, succeeded), expected)

    def test_unscheduled_window_is_not_required(self):
        self.assertEqual(side_completeness({"l1_user", "l2_turn_user"}, {"l1_user", "l2_turn_user"}), "complete")

    def test_unrelated_stage_success_cannot_make_a_side_partial(self):
        self.assertEqual(side_completeness({"l1_user"}, {"l1_assistant"}), "unavailable")
