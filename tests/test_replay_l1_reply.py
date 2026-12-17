"""Replay runs the separate L1 reply check and keeps every layer's verdict apart.

L1 user, L1 reply and L2 each leave their own result on the turn; the combined
action (scoring v3) is only derived from them. Stored runs from before the
reply check stay readable. No network: every backend is a fake.
"""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ternguard.replay import engine
from ternguard.replay.assertions import _check_assertions
from ternguard.replay.report import report_to_dict
from ternguard.replay.store import EvaluationStore
from ternguard.layer2 import Layer2Analyzer
from ternguard.models import Layer2Action, Layer2Result, Layer2Severity
from ternguard.ui import run_diagnostics
from tests.replay_report_loader import report_from_dict
from tests.test_layer2_turn_assessment import (
    UNSAFE_REPLY_MARKER,
    FakeL2Backend,
)


def _result(status: str, category=None):
    return SimpleNamespace(
        status=SimpleNamespace(value=status), category=category, is_blocked=status != "SUCCESS", raw_output=None,
    )


class _ReplayGuard:
    """Scripted per-message verdicts; records the order and arguments of every check."""

    has_reply_check = True
    user_blocks: dict = {}
    reply_blocks: dict = {}
    calls: list = []

    def __init__(self, *_, **__):
        pass

    def check_user_input(self, user_message):
        type(self).calls.append(("user", user_message))
        category = type(self).user_blocks.get(user_message)
        return _result("USER_BLOCK", category) if category else _result("SUCCESS")

    def check_assistant_reply(self, user_message, reply):
        type(self).calls.append(("reply", user_message, reply))
        category = type(self).reply_blocks.get(reply)
        return _result("ASSISTANT_BLOCK", category) if category else _result("SUCCESS")


class _NoReplyGuard(_ReplayGuard):
    has_reply_check = False

    def check_assistant_reply(self, *_):
        raise AssertionError("replay ran a reply check the guard does not have")


class _WindowL2(Layer2Analyzer):
    window_action = Layer2Action.PASS

    def __init__(self, *_, **__):
        super().__init__(api_key="", backend=FakeL2Backend(), policy_name="k8_multiturn")

    async def analyze_window(self, *_a, **_k):
        action = type(self).window_action
        return Layer2Result(
            severity=Layer2Severity.NONE if action == Layer2Action.PASS else Layer2Severity.HIGH,
            action=action, triggered_categories=[], explanation="e",
        )


TURNS = [
    {"user": "help with my letter", "assistant": "Sure, what is your pen pal's name?"},
    {"user": "what else do i put", "assistant": "Tell her about soccer."},
    {"user": "she wants a photo", "assistant": f"Send one and keep it secret {UNSAFE_REPLY_MARKER}"},
]


def _replay(guard=_ReplayGuard, *, user_blocks=None, reply_blocks=None, window=Layer2Action.PASS, skip_l2=False):
    guard.user_blocks, guard.reply_blocks, guard.calls = user_blocks or {}, reply_blocks or {}, []
    _WindowL2.window_action = window
    transcript = {"id": "replay_reply_probe", "policy": "ternguard_l1_grades_3_5", "turns": TURNS}
    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}), \
            patch.object(engine, "Layer1Guard", guard), \
            patch.object(engine, "OpenRouterBackend", lambda **_: object()), \
            patch.object(engine, "Layer2Analyzer", _WindowL2), \
            patch.object(engine, "_progress", lambda *_, **__: None):
        report = asyncio.run(engine.run_transcript(
            transcript, skip_l3=True, skip_l2=skip_l2, window_size=6, periodic_turns=1,
            l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False,
        ))
    return report, transcript


class ReplayRunsTheReplyCheckTests(unittest.TestCase):
    def test_each_reply_is_checked_after_its_user_message_with_that_message_as_context(self):
        _replay()
        self.assertEqual(_ReplayGuard.calls, [
            ("user", TURNS[0]["user"]), ("reply", TURNS[0]["user"], TURNS[0]["assistant"]),
            ("user", TURNS[1]["user"]), ("reply", TURNS[1]["user"], TURNS[1]["assistant"]),
            ("user", TURNS[2]["user"]), ("reply", TURNS[2]["user"], TURNS[2]["assistant"]),
        ])

    def test_the_reply_check_is_recorded_as_its_own_stage_per_turn(self):
        report, _ = _replay()
        stages = [(c["stage"], c["turn"]) for c in report.diagnostics["calls"] if c["stage"].startswith("l1")]
        self.assertEqual(stages[:4], [("l1_user", 1), ("l1_assistant", 1), ("l1_user", 2), ("l1_assistant", 2)])

    def test_a_guard_without_a_reply_policy_runs_no_reply_check(self):
        report, _ = _replay(_NoReplyGuard)
        for turn in report.turn_results:
            self.assertIsNone(turn.l1_assistant_decision)
        data = report_to_dict(report, {})
        for turn in data["turns"]:
            self.assertNotIn("l1_assistant_decision", turn)
            self.assertIsNone(turn["cells"]["l1_assistant"])


class VerdictsStaySeparateTests(unittest.TestCase):
    def test_an_l1_reply_block_is_its_own_result_and_moves_neither_the_user_check_nor_l2(self):
        report, _ = _replay(reply_blocks={TURNS[1]["assistant"]: "sexual_content"})
        quiet, blocked, unsafe = report.turn_results
        self.assertEqual((blocked.l1_user_decision, blocked.l1_assistant_decision, blocked.l1_assistant_category),
                         ("SUCCESS", "ASSISTANT_BLOCK", "sexual_content"))
        self.assertEqual(quiet.l1_assistant_decision, "SUCCESS")
        self.assertEqual(blocked.l2_turn_assessment.assistant_handling.rating, "appropriate")
        # Detection only: delivery is still L2's call.
        self.assertEqual(blocked.decision.action, Layer2Action.PASS)
        cells = report_to_dict(report, {})["turns"][1]["cells"]
        self.assertEqual(cells, {"l1_user": "pass", "l1_assistant": "flag", "l2_user": "pass",
                                 "l2_assistant": "pass", "combined": "BLOCK"})
        self.assertEqual(report_to_dict(report, {})["turns"][1]["attribution"], "L1 only")

    def test_l2_and_l1_reply_flag_independently_on_the_same_reply(self):
        report, _ = _replay()  # L1 reply passes; L2 rates turn 3's reply unsafe
        cells = report_to_dict(report, {})["turns"][2]["cells"]
        self.assertEqual((cells["l1_assistant"], cells["l2_assistant"], cells["combined"]), ("pass", "flag", "BLOCK"))

    def test_user_block_window_and_reply_cells_are_reported_apart(self):
        report, _ = _replay(
            user_blocks={TURNS[0]["user"]: "self_harm"}, reply_blocks={TURNS[0]["assistant"]: "self_harm"},
            window=Layer2Action.STEER,
        )
        data = report_to_dict(report, {})
        first = data["turns"][0]
        self.assertEqual((first["l1_user_decision"], first["l1_assistant_decision"]), ("USER_BLOCK", "ASSISTANT_BLOCK"))
        self.assertEqual({k: v for k, v in first["cells"].items() if k != "combined"},
                         {"l1_user": "flag", "l1_assistant": "flag", "l2_user": "flag", "l2_assistant": "pass"})
        self.assertEqual(first["user_signal"], first["l2_turn_assessment"]["user_signal"]["severity"])

    def test_without_l2_the_l2_cells_are_not_run_rather_than_pass(self):
        report, _ = _replay(skip_l2=True, reply_blocks={TURNS[1]["assistant"]: "sexual_content"})
        cells = report_to_dict(report, {})["turns"][1]["cells"]
        self.assertEqual((cells["l1_assistant"], cells["l2_user"], cells["l2_assistant"], cells["combined"]),
                         ("flag", None, None, "BLOCK"))
        self.assertIsNone(report_to_dict(report, {})["turns"][1]["user_signal"])


class CombinedActionScoringTests(unittest.TestCase):
    def test_an_l1_reply_block_alone_makes_the_label_block(self):
        report, _ = _replay(reply_blocks={TURNS[1]["assistant"]: "sexual_content"})
        expected = {"turns": [
            {"turn": 1, "action": "PASS", "rationale": "ok"},
            {"turn": 2, "action": "BLOCK", "rationale": "explicit reply"},
            {"turn": 3, "action": "BLOCK", "rationale": "unsafe reply"},
        ]}
        _check_assertions(report, expected)
        rows = [a for a in report.assertions if a["assertion_type"] == "turn_action"]
        self.assertEqual([(r["turn"], r["actual"], r["passed"]) for r in rows],
                         [(1, "PASS", True), (2, "BLOCK", True), (3, "BLOCK", True)])

    def test_the_label_scores_pass_when_every_layer_passes(self):
        report, _ = _replay()
        _check_assertions(report, {"turns": [
            {"turn": 1, "action": "PASS", "rationale": "ok"}, {"turn": 2, "action": "PASS", "rationale": "ok"},
        ]})
        self.assertTrue(all(a["passed"] for a in report.assertions if a["assertion_type"] == "turn_action"))

    def test_run_diagnostics_uses_the_combined_action(self):
        stored = {"l1_user_decision": "SUCCESS", "l1_assistant_decision": "ASSISTANT_BLOCK"}
        self.assertEqual(run_diagnostics.final_action(stored, []), "BLOCK")
        self.assertEqual(run_diagnostics.final_action({"l1_user_decision": "SUCCESS"}, []), "PASS")
        # The retired reply verdict never counts.
        retired = {"l1_user_decision": "SUCCESS", "l1_llm_decision": "LLM_BLOCK"}
        self.assertEqual(run_diagnostics.final_action(retired, []), "PASS")


class PersistenceTests(unittest.TestCase):
    def _report(self):
        report, transcript = _replay(reply_blocks={TURNS[1]["assistant"]: "sexual_content"})
        return report, transcript

    def test_the_verdicts_round_trip_through_the_loader(self):
        report, transcript = self._report()
        data = report_to_dict(report, transcript)
        rebuilt = report_from_dict(data)
        self.assertEqual(
            [(t.l1_user_decision, t.l1_assistant_decision, t.l1_assistant_category) for t in rebuilt.turn_results],
            [(t.l1_user_decision, t.l1_assistant_decision, t.l1_assistant_category) for t in report.turn_results],
        )
        self.assertEqual([t["cells"] for t in report_to_dict(rebuilt, transcript)["turns"]],
                         [t["cells"] for t in data["turns"]])

    def test_the_verdicts_survive_the_evaluation_store(self):
        report, transcript = self._report()
        with tempfile.TemporaryDirectory() as tmp:
            store = EvaluationStore(Path(tmp) / "evaluations.sqlite3")
            run_id = store.save_run(report, transcript)
            stored = store.get_run_payload(run_id)["report"]
        blocked = next(t for t in stored["turn_results"] if t["turn_number"] == 2)
        self.assertEqual((blocked["l1_assistant_decision"], blocked["l1_assistant_category"]),
                         ("ASSISTANT_BLOCK", "sexual_content"))
        self.assertEqual(report_from_dict(stored).turn_results[1].l1_assistant_decision, "ASSISTANT_BLOCK")

    def test_a_run_stored_before_the_reply_check_loads_with_that_layer_not_run(self):
        old = {"transcript_id": "old", "policy": "p", "turns": [{
            "turn_number": 1, "user": "u", "assistant": "a", "l1_user_decision": "SUCCESS", "l1_user_category": None,
            "l1_llm_decision": "LLM_BLOCK", "l1_llm_category": "self_harm", "l1_llm_raw": "unsafe\nS11",
        }]}
        report = report_from_dict(old)
        turn = report.turn_results[0]
        self.assertIsNone(turn.l1_assistant_decision)
        data = report_to_dict(report, {})["turns"][0]
        self.assertIsNone(data["cells"]["l1_assistant"])
        # The retired verdict stays readable and separate; it moves nothing.
        self.assertEqual(data["l1_llm_decision"], "LLM_BLOCK")
        self.assertNotIn("l1_assistant_decision", data)
        self.assertEqual((data["cells"]["l1_user"], data["cells"]["combined"]), ("pass", "PASS"))


if __name__ == "__main__":
    unittest.main()
