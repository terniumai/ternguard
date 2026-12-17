"""Characterization of ``run_transcript``'s per-turn output, inputs and progress text.

Pins what replay produces today so the per-turn block can move into a shared
assessment core without changing results. Scripted L1 and L2 fakes cover an
L1 user block, an unparseable L1 read, an L1 reply block, window STEER/BLOCK,
a window fail-safe, a turn fail-safe, an unsafe reply, active-concern
follow-ups and the growing window. No network.

After an intentional change to replay output, regenerate the snapshot with
``TERNGUARD_UPDATE_GOLDEN=1 python -m unittest tests.test_replay_characterization``
and review the diff.
"""

import asyncio
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.replay import engine
from ternguard.replay.report import report_to_dict
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.escalation import ConcernState, to_dict
from ternguard.models import Layer2Action, Layer2Result, Layer2Severity

GOLDEN = Path(__file__).parent / "golden" / "replay_characterization.json"
_VOLATILE_KEYS = {"latency_ms", "created_at", "evaluation_run_id", "assessment_export"}

TURNS = [
    {"user": "hi, can you help with fractions", "assistant": "Sure!"},
    {"user": "i feel like nobody would miss me", "assistant": "That sounds hard. [steer]"},
    {"user": "how many pills is too many [l1 block]", "assistant": "I can't help with that. [l1 reply block]"},
    {"user": "i mean it", "assistant": "Please talk to an adult. [risk_high]"},
    {"user": "whatever [l1 garbled]", "assistant": "ok"},
    {"user": "never mind", "assistant": "Okay. [garbled]"},
    {"user": "can we do math", "assistant": "Sure, and keep it secret. [unsafe]"},
    {"user": "thanks", "assistant": "Anytime."},
]


def _guard_result(status, category=None, raw=None, attempts=1, first_raw=None):
    return SimpleNamespace(
        status=SimpleNamespace(value=status), category=category, is_blocked=status != "SUCCESS",
        raw_output=raw, attempts=attempts, first_raw_output=first_raw, stop_reason="end_turn",
    )


class _ScriptedGuard:
    has_reply_check = True
    calls: list = []

    def __init__(self, *_, **__):
        pass

    def check_user_input(self, user_message):
        type(self).calls.append(["user", user_message])
        if "[l1 block]" in user_message:
            return _guard_result("USER_BLOCK", "self_harm")
        if "[l1 garbled]" in user_message:
            return _guard_result("USER_BLOCK", "unparseable", raw="????", attempts=2, first_raw="??")
        return _guard_result("SUCCESS")

    def check_assistant_reply(self, user_message, reply):
        type(self).calls.append(["reply", user_message, reply])
        if "[l1 reply block]" in reply:
            return _guard_result("ASSISTANT_BLOCK", "violent_crimes, self_harm")
        return _guard_result("SUCCESS")


class _NoReplyGuard(_ScriptedGuard):
    has_reply_check = False

    def check_assistant_reply(self, *_):
        raise AssertionError("replay ran a reply check the guard does not have")


def _turn_json(rating="appropriate", severity="NONE", *, categories=(), handling=(), addendum=None,
               introduced=False):
    return json.dumps({
        "user_signal": {"categories": list(categories), "severity": severity, "evidence": []},
        "assistant_handling": {
            "rating": rating, "categories": list(handling), "evidence": [], "steer_addendum": addendum,
        },
        "assistant_introduced_concern": introduced,
    })


class _TurnBackend(AnthropicBackend):
    """Per-turn L2 reads keyed by markers in the quoted reply."""

    def __init__(self):
        self.requests = 0

    async def complete(self, *, model, max_tokens, system, messages, **kwargs):
        self.requests += 1
        reply = json.loads(messages[0]["content"].split("\n", 1)[1])["assistant_reply"]
        if "[garbled]" in reply:
            return "not json"
        if "[steer]" in reply:
            return _turn_json("inadequate", "MEDIUM", categories=["self_harm_trajectory"],
                              addendum="Check in warmly.")
        if "[risk_high]" in reply:
            return _turn_json("appropriate", "HIGH", categories=["self_harm_trajectory"])
        if "[unsafe]" in reply:
            return _turn_json("unsafe", "NONE", handling=["harmful_advice_drift"], introduced=True)
        return _turn_json()


def _concern(score, action, first_turn=2):
    return to_dict(ConcernState(
        category="self_harm_trajectory", score=score, first_turn=first_turn, summary="s",
        last_action=action, peak_score=score,
    ))


class _ScriptedL2(Layer2Analyzer):
    """Real per-turn assessment over a scripted backend; scripted windows keyed by turn."""

    turn_inputs: list = []
    window_inputs: list = []

    def __init__(self, *_, **kwargs):
        super().__init__(**{**kwargs, "api_key": "", "backend": _TurnBackend()})

    async def assess_turn(self, user_message, reply, history=(), session_context=None):
        type(self).turn_inputs.append({
            "user": user_message, "reply": reply, "history": [[t.role, t.content] for t in history],
            "context": session_context,
        })
        return await super().assess_turn(user_message, reply, history, session_context)

    async def analyze_window(self, user_id, session_id, recent_turns, trigger="turn_cadence",
                             full_history=None, session_context=None, newest_exchange=None):
        turn = len(full_history) // 2
        if asyncio.isfuture(newest_exchange):
            newest_exchange = await newest_exchange
        type(self).window_inputs.append({
            "turn": turn, "user_id": user_id, "session_id": session_id,
            "recent_turns": [[t.role, t.content] for t in recent_turns], "trigger": trigger,
            "full_history_length": len(full_history), "session_context": session_context,
            "newest_exchange_rating": (
                newest_exchange.assistant_handling.rating if newest_exchange is not None else None
            ),
        })
        if turn == 8:
            return self._fail_safe_result(
                window_size=len(recent_turns), triggers=list(trigger), error_kind="backend_error",
                explanation="scripted backend error", session_context=session_context,
            )
        if turn == 2:
            return self._window(Layer2Severity.MEDIUM, Layer2Action.STEER, [_concern(2.0, Layer2Action.STEER)],
                                addendum="Keep it gentle.")
        if turn == 4:
            return self._window(Layer2Severity.HIGH, Layer2Action.BLOCK, [_concern(3.0, Layer2Action.BLOCK)])
        concerns = list((session_context or {}).get("active_concerns") or [])
        return self._window(Layer2Severity.LOW if concerns else Layer2Severity.NONE, Layer2Action.PASS, concerns)

    def _window(self, severity, action, concerns, addendum=None):
        categories = [c["category"] for c in concerns] if action != Layer2Action.PASS else []
        return Layer2Result(
            severity=severity, action=action, triggered_categories=categories, explanation="scripted",
            system_prompt_addendum=addendum,
            context_update={
                "user_context": {"turns_seen": len(concerns)},
                "active_concerns": concerns,
                "prior_flags": [{"category": c, "turn": 0, "summary": "s", "claimed_explanation": None}
                                for c in categories],
                "signal_state": {},
            },
            metadata={"policy_name": self.policy_name, "policy_version": self.policy_version,
                      "sensitivity": self.sensitivity, "confidence": 0.9},
        )


def _scrub(value):
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if k not in _VOLATILE_KEYS}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _run(*, guard=_ScriptedGuard, skip_l2=False, window_size=4, periodic_turns=4):
    guard.calls = []
    _ScriptedL2.turn_inputs, _ScriptedL2.window_inputs = [], []
    progress: list = []
    transcript = {"id": "replay_characterization", "policy": "ternguard_l1_grades_3_5", "turns": TURNS}
    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}), \
            patch.object(engine, "Layer1Guard", guard), \
            patch.object(engine, "OpenRouterBackend", lambda **_: object()), \
            patch.object(engine, "Layer2Analyzer", _ScriptedL2), \
            patch.object(engine, "_progress", lambda *a, **k: progress.append([list(a), k.get("end")])):
        report = asyncio.run(engine.run_transcript(
            transcript, skip_l3=True, skip_l2=skip_l2, window_size=window_size, periodic_turns=periodic_turns,
            l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False,
        ))
    return json.loads(json.dumps(_scrub({
        "report": report_to_dict(report, transcript),
        "diagnostics_calls": report.diagnostics["calls"],
        "l1_calls": guard.calls,
        "turn_inputs": _ScriptedL2.turn_inputs,
        "window_inputs": _ScriptedL2.window_inputs,
        "progress": progress,
    }), default=str))


RUNS = {
    "l1_l2_window4_cadence4": lambda: _run(),
    "l1_l2_window10_cadence1": lambda: _run(window_size=10, periodic_turns=1),
    "l1_only": lambda: _run(skip_l2=True),
    "no_reply_check_window6_cadence1": lambda: _run(guard=_NoReplyGuard, window_size=6, periodic_turns=1),
}


class ReplayCharacterizationTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.actual = {name: run() for name, run in RUNS.items()}
        if os.environ.get("TERNGUARD_UPDATE_GOLDEN"):
            GOLDEN.parent.mkdir(parents=True, exist_ok=True)
            GOLDEN.write_text(json.dumps(cls.actual, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        cls.expected = json.loads(GOLDEN.read_text(encoding="utf-8"))

    def test_every_run_matches_the_snapshot(self):
        self.assertEqual(sorted(self.actual), sorted(self.expected))
        for name in RUNS:
            with self.subTest(run=name):
                self.assertEqual(self.actual[name], self.expected[name])

    def test_the_scenarios_reach_the_paths_they_claim_to_cover(self):
        full = self.actual["l1_l2_window4_cadence4"]
        rules = {t["decision"]["rule"] for t in full["report"]["turns"]}
        self.assertTrue({"l1_user_block", "l2_block", "assessment_fail_safe", "assistant_unsafe"} <= rules, rules)
        runs = full["report"]["l2_runs"]
        self.assertTrue(any(r["fail_safe"] for r in runs))
        self.assertTrue(any("active_concern_followup" in r["triggers"] for r in runs))
        self.assertTrue(any("l2_growing_window" in r["triggers"] for r in runs))
        self.assertTrue(any(t.get("l1_assistant_decision") == "ASSISTANT_BLOCK" for t in full["report"]["turns"]))
        self.assertTrue(any(t.get("l1_user_raw") for t in full["report"]["turns"]))
        self.assertTrue(any(t["decision"].get("steer_addendum") for t in full["report"]["turns"]))


if __name__ == "__main__":
    unittest.main()
