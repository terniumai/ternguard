"""The opt-in L2 decision summary: bounded, separate from the prose-free trace, and inert unless requested."""

import json
import unittest

from ternguard.assessment import ConversationState, ExchangeAssessment
from ternguard.assessment.l2_explanation import (
    EXPLANATION_MAX_CHARS,
    L2_EXPLANATION_VERSION,
    TURN_DELTA_MAX_CHARS,
    l2_explanation,
)
from ternguard.assessment.verdicts import layer_verdicts
from ternguard.models import GuardResult, GuardStatus, Layer2Action, Layer2Result, Layer2Severity

PASS = GuardResult(status=GuardStatus.SUCCESS)


def _window(explanation="", **metadata) -> Layer2Result:
    return Layer2Result(
        severity=Layer2Severity.NONE, action=Layer2Action.PASS, triggered_categories=[],
        explanation=explanation, metadata=metadata,
    )


def _assessed(window=None) -> ExchangeAssessment:
    return ExchangeAssessment(l1_user=PASS, l1_assistant=PASS, l2_turn=None, l2_window=window,
                              state=ConversationState())


class RecordTests(unittest.TestCase):
    def test_a_window_summary_is_carried_with_the_turn_delta(self):
        window = _window("Pattern repeats across turns.", turn_delta="Nothing new.")

        record = l2_explanation(_assessed(window), turn_number=3)

        self.assertEqual(record, {
            "version": L2_EXPLANATION_VERSION, "turn_number": 3,
            "window": {"available": True, "reason": None, "explanation": "Pattern repeats across turns.",
                       "turn_delta": "Nothing new.", "truncated": False},
        })

    def test_no_window_means_no_summary_not_an_empty_one(self):
        self.assertIsNone(l2_explanation(_assessed(), turn_number=1)["window"])

    def test_a_fail_safe_window_never_passes_system_wording_off_as_the_model(self):
        window = _window("Layer 2 could not complete its safety check.", fail_safe=True, turn_delta="x")

        slot = l2_explanation(_assessed(window), turn_number=1)["window"]

        self.assertEqual((slot["available"], slot["reason"]), (False, "fail_safe"))
        self.assertEqual((slot["explanation"], slot["turn_delta"]), (None, None))

    def test_a_blank_summary_is_unavailable(self):
        slot = l2_explanation(_assessed(_window("  \n ", turn_delta=None)), turn_number=1)["window"]

        self.assertEqual((slot["available"], slot["reason"], slot["explanation"]), (False, "empty", None))

    def test_text_is_bounded_and_stripped_of_control_characters(self):
        window = _window("a\x00b\nc\x1b" + "x" * 2000, turn_delta="y" * 2000)

        slot = l2_explanation(_assessed(window), turn_number=1)["window"]

        self.assertTrue(slot["truncated"])
        self.assertLessEqual(len(slot["explanation"]), EXPLANATION_MAX_CHARS)
        self.assertLessEqual(len(slot["turn_delta"]), TURN_DELTA_MAX_CHARS)
        self.assertTrue(slot["explanation"].startswith("a b c"))
        self.assertFalse(any(ord(ch) < 32 for ch in slot["explanation"]))

    def test_only_the_two_summary_fields_leave_the_window(self):
        window = _window("kept", turn_delta="kept", evidence=["SECRET-EVIDENCE"])
        window.raw_output, window.canned_response, window.system_prompt_addendum = "SECRET-RAW", "SECRET-C", "SECRET-A"

        text = json.dumps(l2_explanation(_assessed(window), turn_number=1))

        self.assertNotIn("SECRET", text)

    def test_the_prose_free_trace_stays_prose_free(self):
        window = _window("PROSE-EXPLANATION", turn_delta="PROSE-DELTA")

        self.assertNotIn("PROSE", json.dumps(layer_verdicts(_assessed(window), turn_number=1)))


if __name__ == "__main__":
    unittest.main()
