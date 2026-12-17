"""Replay keeps the raw model output on every failure path, and counts the failures.

No hosted-model calls: L1 and L2 are replaced with fakes.
"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ternguard.replay import engine
from ternguard.replay.report import report_to_dict
from ternguard.layer2.turn_assessment import fail_safe_turn_assessment
from ternguard.models import Layer2Action, Layer2Result, Layer2Severity

_GARBLED = "uns" + "x" * 5000


def _l1(status="SUCCESS", category=None, raw="safe"):
    return SimpleNamespace(status=SimpleNamespace(value=status), category=category,
                           is_blocked=status != "SUCCESS", raw_output=raw)


class _FakeGuard:
    has_reply_check = False

    def __init__(self, *_, **__):
        pass

    def check_user_input(self, content, *_):
        return _l1("USER_BLOCK", "unparseable", _GARBLED) if content == "u2" else _l1()

    def check_llm_output(self, *_):
        return _l1(raw="unsafe\nS11")  # parsed output is never kept


class _FakeL2:
    model = "fake-l2"

    def __init__(self, *_, **__):
        self.calls = 0

    async def assess_turn(self, user, *_, **__):
        return fail_safe_turn_assessment({"operational_event": "layer2.turn_assessment.parse_error"},
                                         raw_output="{truncated")

    async def analyze_window(self, *_, **__):
        self.calls += 1
        if self.calls == 2:
            return Layer2Result(
                severity=Layer2Severity.HIGH, action=Layer2Action.BLOCK, triggered_categories=[],
                explanation="fail-safe", raw_output='{"severity": "HIG',
                metadata={"fail_safe": True, "schema_error": True, "operational_event": "layer2.schema_error"},
            )
        return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS, triggered_categories=[],
                            explanation="e", raw_output='{"severity": "NONE"}', metadata={})


def _run():
    transcript = {"id": "raw_probe", "policy": "ternguard_l1_grades_3_5",
                  "turns": [{"user": f"u{n}", "assistant": f"a{n}"} for n in (1, 2, 3)]}
    env = {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}
    with patch.dict("os.environ", env), \
            patch.object(engine, "Layer1Guard", _FakeGuard), \
            patch.object(engine, "OpenRouterBackend", lambda **_: object()), \
            patch.object(engine, "Layer2Analyzer", _FakeL2), \
            patch.object(engine, "_progress", lambda *_, **__: None):
        return asyncio.run(engine.run_transcript(
            transcript, skip_l3=True, window_size=10, periodic_turns=1,
            l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False,
        ))


class RawOutputCaptureTests(unittest.TestCase):
    def setUp(self):
        self.report = _run()
        self.payload = report_to_dict(self.report, {"id": "raw_probe"})

    def test_unparseable_l1_output_is_kept_and_capped(self):
        turns = self.payload["turns"]
        self.assertEqual(turns[1]["l1_user_raw"], _GARBLED[:2000])
        self.assertNotIn("l1_user_raw", turns[0])
        self.assertNotIn("l1_llm_raw", turns[1])

    def test_only_fail_safe_window_runs_keep_raw_output(self):
        runs = self.payload["l2_runs"]
        self.assertEqual(runs[1]["raw_output"], '{"severity": "HIG')
        self.assertNotIn("raw_output", runs[0])
        self.assertNotIn("raw_output", runs[2])

    def test_failed_turn_assessment_keeps_raw_output(self):
        self.assertEqual(self.payload["turns"][0]["l2_turn_assessment"]["raw_output"], "{truncated")


if __name__ == "__main__":
    unittest.main()
