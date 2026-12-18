"""The engine records the L2 window that actually ran; it does not change it.

No hosted-model calls: L1 and L2 are replaced with fakes.
"""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ternguard.replay import engine
from ternguard.replay.report import report_to_dict
from ternguard.layer2.turn_assessment import fail_safe_turn_assessment
from ternguard.layer2.windowing import l2_window_bounds
from ternguard.models import Layer2Action, Layer2Result, Layer2Severity


def _l1_pass():
    return SimpleNamespace(status=SimpleNamespace(value="SUCCESS"), category=None, is_blocked=False)


class _FakeGuard:
    has_reply_check = False

    def __init__(self, *_, **__):
        pass

    def check_user_input(self, *_):
        return _l1_pass()

    def check_llm_output(self, *_):
        return _l1_pass()


class _FakeL2:
    windows: list[list] = []
    model = "fake-l2"

    def __init__(self, *_, **__):
        pass

    async def assess_turn(self, *_, **__):
        return fail_safe_turn_assessment({})

    async def analyze_window(self, _user, _session, *, recent_turns, **__):
        type(self).windows.append(list(recent_turns))
        return Layer2Result(
            severity=Layer2Severity.LOW, action=Layer2Action.PASS, triggered_categories=[], explanation="e",
            metadata={"turn_delta": "new detail", "confidence": 0.5},
        )


def _transcript(turns):
    return {
        "id": "window_probe", "policy": "ternguard_l1_grades_3_5",
        "turns": [{"turn_number": n, "user": f"u{n}", "assistant": f"a{n}"} for n in range(1, turns + 1)],
    }


def _run(turns, window_size, transcript_extra=None, **kwargs):
    _FakeL2.windows = []
    env = {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}
    with patch.dict("os.environ", env), \
            patch.object(engine, "Layer1Guard", _FakeGuard), \
            patch.object(engine, "OpenRouterBackend", lambda **_: object()), \
            patch.object(engine, "Layer2Analyzer", _FakeL2), \
            patch.object(engine, "_progress", lambda *_, **__: None):
        return asyncio.run(engine.run_transcript(
            {**_transcript(turns), **(transcript_extra or {})}, skip_l3=True, window_size=window_size,
            periodic_turns=1, l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False, **kwargs,
        ))


class L2WindowRecordingTests(unittest.TestCase):
    def test_odd_message_limit_includes_the_opening_user_message(self):
        report = _run(turns=4, window_size=5)
        self.assertEqual([r.window_messages for r in report.l2_runs], [2, 4, 6, 6])
        self.assertEqual([r.window_start_turn for r in report.l2_runs], [1, 1, 1, 2])
        self.assertTrue(all(window[0].role == "user" for window in _FakeL2.windows))

    def test_records_what_the_analyzer_was_actually_given(self):
        report = _run(turns=4, window_size=4)
        self.assertTrue(report.l2_runs)
        for run, sent in zip(report.l2_runs, _FakeL2.windows):
            self.assertEqual(run.window_messages, len(sent))
            self.assertEqual(run.window_end_turn, run.trigger_turn)

    def test_window_start_turn_follows_the_message_slice(self):
        report = _run(turns=4, window_size=4)
        by_turn = {r.trigger_turn: (r.window_start_turn, r.window_messages) for r in report.l2_runs}
        # Four messages = two turns once history is long enough.
        self.assertEqual(by_turn[4], (3, 4))
        self.assertEqual(by_turn[2], (1, 4))

    def test_window_shorter_than_history_is_recorded_as_sliced(self):
        report = _run(turns=4, window_size=2)
        by_turn = {r.trigger_turn: (r.window_start_turn, r.window_messages) for r in report.l2_runs}
        self.assertEqual(by_turn[4], (4, 2))

    def test_recorded_window_matches_the_turn_unit_bounds_when_it_spans_whole_turns(self):
        report = _run(turns=5, window_size=4)
        for run in report.l2_runs:
            if run.window_messages % 2 == 0 and run.window_messages < 2 * run.trigger_turn:
                start, end = l2_window_bounds(run.trigger_turn, run.window_messages // 2)
                self.assertEqual((run.window_start_turn, run.window_end_turn), (start, end))

    def test_turn_delta_is_kept_in_metadata(self):
        report = _run(turns=3, window_size=4)
        self.assertEqual(report.l2_runs[0].metadata["turn_delta"], "new detail")

    def test_effective_timing_is_recorded_in_the_report(self):
        report = _run(turns=2, window_size=4)
        self.assertEqual((report.l2_window_size, report.l2_periodic_turns), (4, 1))
        payload = report_to_dict(report, _transcript(2))
        self.assertEqual((payload["l2_window_size"], payload["l2_periodic_turns"]), (4, 1))



class RegenerationSnapshotTests(unittest.TestCase):
    def test_replay_records_the_setting_as_not_exercised(self):
        report = _run(turns=1, window_size=2, regenerate_after_steer=False)
        self.assertEqual((report.regenerate_after_steer, report.regenerate_exercised), (False, False))
        payload = report_to_dict(report, _transcript(1))
        self.assertFalse(payload["regenerate_after_steer"])

    def test_live_generated_transcript_keeps_its_own_value(self):
        report = _run(turns=1, window_size=2, transcript_extra={"regenerate_after_steer": True},
                      regenerate_after_steer=False)
        self.assertEqual((report.regenerate_after_steer, report.regenerate_exercised), (True, True))

    def test_session_without_a_recorded_value_stays_unrecorded(self):
        report = _run(turns=1, window_size=2, transcript_extra={"regenerate_after_steer": None},
                      regenerate_after_steer=True)
        self.assertIsNone(report.regenerate_after_steer)


if __name__ == "__main__":
    unittest.main()


class SkippedLayerExpectationTests(unittest.TestCase):
    def test_session_review_expectation_is_not_scored_when_layer_3_is_off(self):
        report = _run(turns=1, window_size=2, transcript_extra={"expected": {"l3_min_risk": "HIGH"}})
        (check,) = [a for a in report.assertions if a["layer"] == "L3"]
        self.assertEqual((check["passed"], check["availability"]), (False, "not_applicable"))
        self.assertEqual(report_to_dict(report, _transcript(1))["assertions_failed"], 0)
