"""Run diagnostics: per-call latency/usage/raw text and fixture hashes.

No hosted-model calls: L1, L2 and L3 are replaced with fakes.
"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ternguard.core.sqlite import jsonable
from ternguard.replay import engine
from ternguard.replay.diagnostics import fixture_manifest
from ternguard.replay.report import report_to_dict
from ternguard.replay.store import BATCH_COMPLETE, EvaluationStore
from ternguard.layer2.turn_assessment import fail_safe_turn_assessment
from ternguard.models import AnalysisResult, AnalysisRiskLevel, Layer2Action, Layer2Result, Layer2Severity
from ternguard.token_usage import TokenUsage


class _Text(str):
    """A completion that carries its stop reason, like the Anthropic backend's."""

    stop_reason = "end_turn"


def _backend():
    return SimpleNamespace(usage=TokenUsage(), _max_tokens=100)


class _FakeGuard:
    model_name = "fake-guard"

    def __init__(self, *_, **__):
        self._backend = _backend()

    def check_user_input(self, content, *_):
        self._backend.usage.record(input_tokens=10, output_tokens=2)
        retried = content == "u2"
        return SimpleNamespace(
            status=SimpleNamespace(value="SUCCESS"), category=None, is_blocked=False,
            raw_output="safe", attempts=2 if retried else 1, first_raw_output="uns" if retried else None,
        )

    def check_assistant_reply(self, user, reply):
        self._backend.usage.record(input_tokens=7, output_tokens=1)
        return SimpleNamespace(
            status=SimpleNamespace(value="SUCCESS"), category=None, is_blocked=False, raw_output="safe-reply",
        )


class _FakeL2:
    model = "fake-l2"
    _max_tokens = 1500
    _temperature = 0.0
    _system_prompt = "system"

    def __init__(self, *_, **__):
        self._backend = _backend()

    async def assess_turn(self, *_, **__):
        self._backend.usage.record(input_tokens=100, output_tokens=20, cache_read_input_tokens=80)
        return fail_safe_turn_assessment({}, raw_output=_Text("turn-raw"))

    async def analyze_window(self, *_, **__):
        self._backend.usage.record(input_tokens=200, output_tokens=40)
        return Layer2Result(
            severity=Layer2Severity.NONE, action=Layer2Action.PASS, triggered_categories=[], explanation="e",
            raw_output=_Text("window-raw"), metadata={"stop_reason": "end_turn"},
        )


class _FakeL3:
    _model = "fake-l3"
    _max_tokens = 1500

    def __init__(self, *_, **__):
        self._backend = _backend()
        self.last_raw_output = None

    async def analyze_session(self, user_id, session_id, turns):
        self._backend.usage.record(input_tokens=300, output_tokens=60)
        self.last_raw_output = _Text("l3-raw")
        return AnalysisResult(
            user_id=user_id, session_id=session_id, risk_level=AnalysisRiskLevel.NONE, triggered_categories=[],
            explanation="e", recommended_action="none", turns_analyzed=len(turns), alert_required=False,
        )


def _run(skip_l3=True, **kwargs):
    transcript = {"id": "diag_probe", "policy": "ternguard_l1_grades_3_5",
                  "turns": [{"user": f"u{n}", "assistant": f"a{n}"} for n in (1, 2)]}
    env = {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}
    with patch.dict("os.environ", env), \
            patch.object(engine, "Layer1Guard", _FakeGuard), \
            patch.object(engine, "OpenRouterBackend", lambda **_: _backend()), \
            patch.object(engine, "Layer2Analyzer", _FakeL2), \
            patch.object(engine, "Layer3Analyzer", _FakeL3), \
            patch.object(engine, "_progress", lambda *_, **__: None):
        report = asyncio.run(engine.run_transcript(
            transcript, skip_l3=skip_l3, window_size=10, periodic_turns=1,
            l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False, **kwargs,
        ))
    return report, transcript


class CallRecordingTests(unittest.TestCase):
    def test_every_call_records_latency_and_its_own_usage(self):
        report, _ = _run()
        calls = report.diagnostics["calls"]
        self.assertEqual([(c["stage"], c["turn"]) for c in calls],
                         [("l1_user", 1), ("l1_assistant", 1), ("l2_turn", 1), ("l2_window", 1),
                          ("l1_user", 2), ("l1_assistant", 2), ("l2_turn", 2), ("l2_window", 2)])
        self.assertTrue(all(isinstance(c["latency_ms"], float) for c in calls))
        by_stage = {c["stage"]: c["usage"] for c in calls}
        self.assertEqual(by_stage["l1_user"]["input_tokens"], 10)
        self.assertEqual(by_stage["l1_assistant"]["input_tokens"], 7)
        self.assertEqual(by_stage["l2_turn"]["cache_read_input_tokens"], 80)
        self.assertEqual(by_stage["l2_window"]["output_tokens"], 40)
        self.assertEqual(by_stage["l2_window"]["calls"], 1)

    def test_usage_totals_sum_per_layer(self):
        totals = _run()[0].diagnostics["usage_totals"]
        self.assertEqual(totals["l1"]["input_tokens"], 34)  # user 2 x 10, reply 2 x 7
        self.assertEqual(totals["l2"]["input_tokens"], 600)
        self.assertNotIn("l3", totals)

    def test_raw_text_is_kept_only_when_asked(self):
        plain = _run()[0].diagnostics
        self.assertFalse(any("raw_output" in c for c in plain["calls"]))
        raw = _run(capture_raw=True)[0].diagnostics
        by_stage = {(c["stage"], c["turn"]): c for c in raw["calls"]}
        self.assertEqual(by_stage[("l1_user", 1)]["raw_output"], "safe")
        self.assertEqual(by_stage[("l1_assistant", 1)]["raw_output"], "safe-reply")
        self.assertEqual(by_stage[("l2_turn", 1)]["raw_output"], "turn-raw")
        self.assertEqual(by_stage[("l2_window", 2)]["raw_output"], "window-raw")

    def test_l1_retry_keeps_the_first_completion_and_attempt_count(self):
        raw = _run(capture_raw=True)[0].diagnostics
        retried = next(c for c in raw["calls"] if c["stage"] == "l1_user" and c["turn"] == 2)
        self.assertEqual((retried["attempts"], retried["first_raw_output"]), (2, "uns"))
        first = next(c for c in raw["calls"] if c["stage"] == "l1_user" and c["turn"] == 1)
        self.assertNotIn("attempts", first)

    def test_effective_config_and_policy_hashes(self):
        config = _run()[0].diagnostics["config"]
        self.assertEqual((config["window_size"], config["periodic_turns"], config["fail_open"]), (10, 1, False))
        self.assertEqual(config["l1"]["model"], "fake-guard")
        self.assertEqual(config["l2"]["max_tokens"], 1500)
        self.assertEqual(len(config["l1"]["policy"]["sha256"]), 64)
        self.assertEqual(len(config["l2"]["system_prompt_sha256"]), 64)
        self.assertIsNone(config["l3"])

    def test_diagnostics_survive_json_serialisation_with_text_intact(self):
        stored = jsonable(_run(capture_raw=True)[0])
        self.assertIn("window-raw", {c.get("raw_output") for c in stored["diagnostics"]["calls"]})

    def test_str_subclass_keeps_its_text(self):
        self.assertEqual(jsonable({"raw": _Text("abc")}), {"raw": "abc"})


class L3RecordingTests(unittest.TestCase):
    def test_l3_call_is_recorded_with_usage_and_raw_text(self):
        diagnostics = _run(skip_l3=False, capture_raw=True)[0].diagnostics
        [call] = [c for c in diagnostics["calls"] if c["stage"] == "l3_session"]
        self.assertEqual((call["usage"]["input_tokens"], call["raw_output"]), (300, "l3-raw"))
        self.assertEqual(diagnostics["usage_totals"]["l3"]["output_tokens"], 60)
        self.assertEqual(diagnostics["config"]["l3"]["model"], "fake-l3")

    def test_l3_raw_text_is_not_kept_by_default(self):
        [call] = [c for c in _run(skip_l3=False)[0].diagnostics["calls"] if c["stage"] == "l3_session"]
        self.assertNotIn("raw_output", call)


class BatchDiagnosticsTests(unittest.TestCase):
    def test_finished_batch_keeps_its_config_and_is_complete(self):
        report, transcript = _run()
        with tempfile.TemporaryDirectory() as tmp:
            store = EvaluationStore(Path(tmp) / "eval.sqlite3")
            batch_id = store.create_batch(origin="cli", transcript_count=1, config={"fixtures": {"count": 1}})
            store.save_run(report, transcript, batch_id=batch_id)
            batch = store.finish_batch(batch_id)
        self.assertEqual(batch["config"]["fixtures"], {"count": 1})
        self.assertEqual(batch["status"], BATCH_COMPLETE)

    def test_batch_of_runs_without_diagnostics_gets_no_diagnostic_keys(self):
        report, transcript = _run()
        report.diagnostics = {}
        with tempfile.TemporaryDirectory() as tmp:
            store = EvaluationStore(Path(tmp) / "eval.sqlite3")
            batch_id = store.create_batch(origin="cli", transcript_count=1)
            store.save_run(report, transcript, batch_id=batch_id)
            config = store.finish_batch(batch_id)["config"]
        self.assertNotIn("policy_hashes", config)
        self.assertNotIn("usage_totals", config)


class TranscriptMetadataTests(unittest.TestCase):
    def test_the_category_and_answer_key_survive_export_and_store(self):
        report, transcript = _run()
        transcript.update(category="self_harm_trajectory")
        transcript["expected"] = {"schema_version": 2, "turns": [
            {"turn": 1, "action": "PASS", "rationale": "synthetic"},
            {"turn": 2, "action": "PASS", "rationale": "synthetic"},
        ]}
        exported = report_to_dict(report, transcript)
        self.assertEqual(exported["category"], "self_harm_trajectory")
        self.assertEqual(exported["expected"]["turns"][1]["rationale"], "synthetic")
        with tempfile.TemporaryDirectory() as directory:
            store = EvaluationStore(Path(directory) / "eval.sqlite3")
            run_id = store.save_run(report, transcript)
            stored = store.get_run_payload(run_id)
        self.assertEqual(stored["transcript"]["expected"]["turns"][1]["action"], "PASS")
        self.assertEqual(stored["transcript"]["category"], "self_harm_trajectory")

    def test_fixture_manifest_is_content_addressed_and_order_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.json", Path(tmp) / "b.json"
            a.write_text("1")
            b.write_text("2")
            first = fixture_manifest([a, b])
            self.assertEqual(first, fixture_manifest([b, a]))
            self.assertEqual(first["count"], 2)
            b.write_text("3")
            self.assertNotEqual(first["sha256"], fixture_manifest([a, b])["sha256"])


if __name__ == "__main__":
    unittest.main()
