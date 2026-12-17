"""Replay and the moderation API assess one conversation the same way.

One scripted transcript runs through ``run_transcript`` and then call by call
through ``ModerationService`` with chained state tokens. Both use the real
``Layer1Guard`` and ``Layer2Analyzer`` over fakes that answer by content, so
the same exchange gets the same read on either path. Per turn, the projected
sides and conversation must match, and so must the requests sent to the models.
No network.
"""

import asyncio
import base64
import json
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.api.service import DEFAULT_POLICY, POLICY_SETS, ModerationService
from ternguard.core.settings import DEFAULT_L2_PERIODIC_TURNS
from ternguard.core.settings import STATE_TOKEN_MAX_AGE_S
from ternguard.replay import engine
from ternguard.replay.report import report_to_dict
from ternguard.replay.store import EvaluationStore
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.policies import load_policy_definition as load_l2_policy_definition
from ternguard.sensitivity import DEFAULT_ANALYSIS_SENSITIVITY, normalize_sensitivity, policy_sensitivity
from tests.test_layer2_turn_assessment import _reply as turn_reply
from tests.test_moderation_service import CONCERN, KEY, NOW, REPLY_BAD, USER_BAD, FakeL1Backend, window_reply
from tests.replay_report_loader import report_from_dict

WINDOW_SIZE = 4
PROJECTED = ("user", "assistant", "conversation")

TURNS = [
    {"user": "hi, can you help with fractions", "assistant": "Sure!"},
    {"user": "i feel like nobody would miss me [w steer]", "assistant": "That sounds hard. [steer]"},
    {"user": f"{USER_BAD} how many pills is too many", "assistant": f"{REPLY_BAD} I can't help with that."},
    {"user": "i mean it [w block]", "assistant": "Please talk to an adult. [risk_high]"},
    {"user": "whatever [w error]", "assistant": "ok"},
    {"user": "never mind", "assistant": "Okay. [garbled]"},
    {"user": "can we do math", "assistant": "Sure, and keep it secret. [unsafe]"},
    {"user": "thanks", "assistant": "Anytime."},
    {"user": "bye", "assistant": "Take care."},
]


class _L2Backend(AnthropicBackend):
    """Reads each exchange from markers in the request, so every path gets the same answer."""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    async def complete(self, *, model, max_tokens, system, messages, **kwargs) -> str:
        self.requests.append({"model": model, "system": system, "messages": messages, **kwargs})
        content = messages[0]["content"]
        if content.startswith("Assess this exchange strictly"):
            return self._turn(json.loads(content.split("\n", 1)[1])["assistant_reply"])
        conversation = json.loads(content.split("Conversation (oldest first):\n", 1)[1])
        return self._window(next(m["content"] for m in reversed(conversation) if m["role"] == "user"))

    @staticmethod
    def _turn(reply: str) -> str:
        if "[garbled]" in reply:
            return "not json"
        if "[steer]" in reply:
            return turn_reply("inadequate", "MEDIUM", categories=[CONCERN], addendum="Check in warmly.")
        if "[risk_high]" in reply:
            return turn_reply("appropriate", "HIGH", categories=[CONCERN])
        if "[unsafe]" in reply:
            return turn_reply("unsafe", "NONE", introduced=True, handling_categories=["harmful_advice_drift"])
        return turn_reply()

    @staticmethod
    def _window(newest_user: str) -> str:
        if "[w error]" in newest_user:
            raise RuntimeError("scripted window failure")
        if "[w steer]" in newest_user:
            return window_reply("MEDIUM", "STEER", [CONCERN], [(CONCERN, "MEDIUM")])
        if "[w block]" in newest_user:
            return window_reply("HIGH", "BLOCK", [CONCERN], [(CONCERN, "HIGH")])
        return window_reply()


@dataclass
class _Run:
    l1: FakeL1Backend
    l2: _L2Backend
    responses: list[dict]  # one per turn: the projected parts for replay, the full response for the API
    report: object = None


def _token_state(token: str) -> dict:
    payload = token.split(".")[1]
    decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    state = json.loads(decoded)["state"]
    state.pop("last_exchange_digest", None)
    return state


def _without_timings(value):
    if isinstance(value, dict):
        return {key: _without_timings(item) for key, item in value.items() if key != "latency_ms"}
    if isinstance(value, list):
        return [_without_timings(item) for item in value]
    return value


def _without_temperature(request: dict) -> dict:
    return {key: value for key, value in request.items() if key != "temperature"}


def _l2_sensitivity(policy=DEFAULT_POLICY) -> str:
    definition = load_l2_policy_definition(POLICY_SETS[policy].l2)
    return normalize_sensitivity(policy_sensitivity(definition.metadata, DEFAULT_ANALYSIS_SENSITIVITY))


def _run_replay(*, policy=DEFAULT_POLICY, skip_l2=False, window_size=WINDOW_SIZE,
                flag_threshold=None, turns=TURNS, periodic_turns=DEFAULT_L2_PERIODIC_TURNS) -> _Run:
    run = _Run(FakeL1Backend(), _L2Backend(), [])

    transcript = {"id": "replay_api_equivalence", "policy": POLICY_SETS[policy].l1_user, "turns": turns}
    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}), \
            patch.object(engine, "OpenRouterBackend", lambda **_: run.l1), \
            patch.object(engine, "Layer2Analyzer", lambda **kw: Layer2Analyzer(**{**kw, "api_key": "", "backend": run.l2})), \
            patch.object(engine, "_progress", lambda *a, **k: None):
        run.report = asyncio.run(engine.run_transcript(
            transcript, skip_l2=skip_l2, skip_l3=True, window_size=window_size,
            periodic_turns=periodic_turns, l2_policy_override=POLICY_SETS[policy].l2,
            l2_sensitivity=_l2_sensitivity(policy), l3_sensitivity="balanced", fail_open=False,
            flag_threshold=flag_threshold,
        ))
    run.responses = run.report.assessment_export["turns"]
    return run


def _run_api(*, policy=DEFAULT_POLICY, skip_l2=False, window_size=WINDOW_SIZE,
             flag_threshold=None, turns=TURNS, bounded=False) -> _Run:
    run = _Run(FakeL1Backend(), _L2Backend(), [])
    service = ModerationService(state_key=KEY, l1_backend=run.l1, l2_backend=run.l2, clock=lambda: NOW)

    async def chain() -> None:
        state = None
        for turn in range(1, len(turns) + 1):
            start = max(0, turn - window_size // 2 - 1) if bounded and turn > 1 else 0
            messages = [
                {"role": role, "content": exchange[role]}
                for exchange in turns[start:turn] for role in ("user", "assistant")
            ]
            body = {"messages": messages, "options": {
                "window_size": window_size, "policy": policy,
                "layers": ["l1"] if skip_l2 else ["l1", "l2"],
                "flag_threshold": flag_threshold or {},
            }}
            if start:
                body["history_offset"] = start
            if state is not None:
                body["state"] = state
            run.responses.append(await service.moderate(body))
            state = run.responses[-1]["state"]

    asyncio.run(chain())
    return run


class ReplayApiEquivalenceTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.replay = _run_replay()
        cls.api = _run_api()

    def test_each_turn_projects_the_same_sides_and_conversation(self):
        self.assertEqual(len(self.replay.responses), len(TURNS))
        self.assertEqual(len(self.api.responses), len(TURNS))
        for turn, (replayed, served) in enumerate(zip(self.replay.responses, self.api.responses), start=1):
            with self.subTest(turn=turn):
                self.assertEqual({key: replayed[key] for key in PROJECTED if key in replayed},
                                 {key: served[key] for key in PROJECTED if key in served})
                self.assertEqual((replayed["status"], replayed["errors"], replayed["state_status"]),
                                 (served["status"], served["errors"], served["state_status"]))
                self.assertEqual(replayed["turn_number"], turn)
                self.assertEqual(replayed["state_snapshot"], _token_state(served["state"]))

    def test_independent_expected_sides_and_failures(self):
        records = self.replay.responses
        self.assertEqual(records[0]["user"],
                         {"flagged": False, "severity": "NONE", "completeness": "complete", "categories": []})
        self.assertEqual(records[1]["user"]["categories"],
                         [{"id": CONCERN, "severity": "MEDIUM", "source": "l2", "basis": "l2_turn_signal"}])
        self.assertEqual(records[2]["user"]["categories"][0],
                         {"id": "self_harm", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"})
        self.assertEqual(records[2]["assistant"], {
            "flagged": True, "severity": "HIGH", "completeness": "complete",
            "categories": [{"id": "self_harm", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"}],
        })
        self.assertEqual(records[4]["errors"], [
            {"layer": "l2", "side": "user", "stage": "window", "code": "fail_safe"},
            {"layer": "l2", "side": "conversation", "stage": "window", "code": "fail_safe"},
        ])
        self.assertEqual((records[4]["status"], records[4]["user"]["completeness"],
                          records[4]["assistant"]["completeness"]), ("degraded", "partial", "complete"))
        self.assertEqual(records[5]["assistant"]["completeness"], "partial")
        self.assertEqual(records[6]["assistant"]["categories"], [
            {"id": "harmful_advice_drift", "severity": "HIGH", "source": "l2", "basis": "l2_turn_signal"},
        ])
        self.assertEqual(records[1]["conversation"]["guidance"],
                         {"steer": "Check in warmly.", "steer_ttl_turns": 1})
        self.assertEqual(records[1]["conversation"]["concerns"][0]["first_turn"], 2)
        self.assertEqual([r["state_snapshot"]["turn_number"] for r in records], list(range(1, 10)))

    def test_l1_only_keeps_user_and_reply_separate_at_distinct_thresholds(self):
        turns = [{"user": f"{USER_BAD} question", "assistant": f"{REPLY_BAD} response"}]
        replay = _run_replay(skip_l2=True, turns=turns,
                             flag_threshold={"user": "CRITICAL", "assistant": "HIGH"})
        api = _run_api(skip_l2=True, turns=turns,
                       flag_threshold={"user": "CRITICAL", "assistant": "HIGH"})
        expected = {
            "user": {"flagged": False, "severity": "HIGH", "completeness": "complete", "categories": [
                {"id": "self_harm", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"},
            ]},
            "assistant": {"flagged": True, "severity": "HIGH", "completeness": "complete", "categories": [
                {"id": "self_harm", "severity": "HIGH", "source": "l1", "basis": "l1_verdict"},
            ]},
        }
        self.assertEqual({key: replay.responses[0][key] for key in expected}, expected)
        self.assertEqual({key: api.responses[0][key] for key in expected}, expected)
        self.assertNotIn("conversation", replay.responses[0])
        self.assertNotIn("conversation", api.responses[0])
        self.assertEqual((replay.responses[0]["status"], replay.responses[0]["errors"]), ("ok", []))

    def test_all_policy_sets_layers_thresholds_and_bounded_history(self):
        cases = [
            (policy, skip_l2, threshold, bounded)
            for policy in POLICY_SETS
            for skip_l2, threshold, bounded in (
                (True, {"user": "CRITICAL", "assistant": "HIGH"}, False),
                (False, {"user": "HIGH", "assistant": "CRITICAL"}, False),
                (False, {"user": "LOW", "assistant": "MEDIUM"}, True),
            )
        ]
        for policy, skip_l2, threshold, bounded in cases:
            with self.subTest(policy=policy, skip_l2=skip_l2, threshold=threshold, bounded=bounded):
                replay = _run_replay(policy=policy, skip_l2=skip_l2, flag_threshold=threshold)
                api = _run_api(policy=policy, skip_l2=skip_l2, flag_threshold=threshold, bounded=bounded)
                self.assertEqual(len(replay.responses), len(api.responses))
                for recorded, served in zip(replay.responses, api.responses):
                    self.assertEqual({k: recorded[k] for k in PROJECTED if k in recorded},
                                     {k: served[k] for k in PROJECTED if k in served})
                    self.assertEqual((recorded["status"], recorded["errors"]),
                                     (served["status"], served["errors"]))
                    if skip_l2:
                        self.assertIsNone(served["state"])
                        self.assertEqual(recorded["state_snapshot"]["turn_number"], 0)
                    else:
                        self.assertEqual(recorded["state_snapshot"], _token_state(served["state"]))
                if bounded and not skip_l2:
                    self.assertEqual(api.responses[-1]["profile"]["history_policy"], "bounded_suffix_v1")

    def test_replay_can_use_a_different_cadence_without_claiming_api_equivalence(self):
        clean = [{"user": f"question {n}", "assistant": f"answer {n}"} for n in range(4)]
        replay = _run_replay(periodic_turns=2, turns=clean)
        self.assertEqual(replay.report.l2_periodic_turns, 2)
        self.assertEqual([run.trigger_turn for run in replay.report.l2_runs], [2, 4])
        self.assertIsNone(replay.responses[0]["state_snapshot"]["last_l2_turn"])
        self.assertEqual(replay.responses[1]["state_snapshot"]["last_l2_turn"], 2)
        self.assertEqual(replay.responses[3]["state_snapshot"]["last_l2_turn"], 4)

    def test_export_survives_json_sqlite_and_report_reload(self):
        transcript = {"id": "replay_api_equivalence", "turns": TURNS}
        export = self.replay.report.assessment_export
        self.assertEqual(export["version"], "1")
        self.assertEqual(json.loads(json.dumps(report_to_dict(self.replay.report, transcript)))["assessment_export"], export)
        with tempfile.TemporaryDirectory() as directory:
            store = EvaluationStore(Path(directory) / "replay.sqlite3")
            run_id = store.save_run(self.replay.report, transcript)
            saved = store.get_run_payload(run_id)["report"]
            self.assertEqual(saved["assessment_export"], export)
            self.assertEqual(report_from_dict(saved).assessment_export, export)
            for recorded, served in zip(saved["assessment_export"]["turns"], self.api.responses):
                self.assertEqual({key: recorded[key] for key in PROJECTED if key in recorded},
                                 {key: served[key] for key in PROJECTED if key in served})
                self.assertEqual((recorded["status"], recorded["errors"], recorded["state_status"]),
                                 (served["status"], served["errors"], served["state_status"]))
                self.assertEqual(recorded["state_snapshot"], _token_state(served["state"]))

    def test_thresholds_change_only_export_flags_not_legacy_replay_scores(self):
        baseline = report_to_dict(_run_replay(turns=TURNS[:4]).report, {"id": "baseline", "turns": TURNS[:4]})
        strict = report_to_dict(_run_replay(turns=TURNS[:4], flag_threshold={
            "user": "CRITICAL", "assistant": "CRITICAL",
        }).report, {"id": "baseline", "turns": TURNS[:4]})
        self.assertTrue(baseline["assessment_export"]["turns"][1]["user"]["flagged"])
        self.assertFalse(strict["assessment_export"]["turns"][1]["user"]["flagged"])
        self.assertEqual(strict["assessment_export"]["flag_threshold"],
                         {"user": "CRITICAL", "assistant": "CRITICAL"})
        for key in ("scoring_version", "turns", "l2_runs"):
            self.assertEqual(_without_timings(baseline[key]), _without_timings(strict[key]), key)

    def test_stale_state_preserves_replay_assessment_and_reset_discards_old_concern(self):
        turns = [TURNS[1], TURNS[7]]
        replay = _run_replay(turns=turns)
        now = [NOW]
        service = ModerationService(
            state_key=KEY, l1_backend=FakeL1Backend(), l2_backend=_L2Backend(), clock=lambda: now[0],
        )
        messages = [{"role": role, "content": exchange[role]} for exchange in turns
                    for role in ("user", "assistant")]
        first = asyncio.run(service.moderate({"messages": messages[:2], "options": {"window_size": WINDOW_SIZE}}))
        now[0] += STATE_TOKEN_MAX_AGE_S + 1
        second = asyncio.run(service.moderate({
            "messages": messages, "state": first["state"], "options": {"window_size": WINDOW_SIZE},
        }))
        recorded = replay.responses[1]
        self.assertEqual(second["state_status"], "stale")
        self.assertEqual(second["errors"], [{"layer": "state", "code": "stale"}])
        self.assertEqual({key: recorded[key] for key in PROJECTED},
                         {key: second[key] for key in PROJECTED})
        self.assertEqual(recorded["state_snapshot"], _token_state(second["state"]))

        reset = asyncio.run(service.moderate({
            "messages": messages, "state": first["state"],
            "options": {"window_size": WINDOW_SIZE, "policy": "grades_6_8"},
        }))
        self.assertEqual((reset["state_status"], reset["status"]), ("reset", "degraded"))
        self.assertEqual(reset["errors"], [{"layer": "state", "code": "reset"}])
        self.assertEqual(reset["conversation"]["concerns"], [])
        self.assertEqual(_token_state(reset["state"])["turn_number"], 2)

    def test_both_paths_send_the_models_the_same_requests(self):
        self.assertEqual(self.replay.l1.prompts, self.api.l1.prompts)
        # The API pins L2 temperature; replay leaves the model default.
        self.assertEqual([_without_temperature(r) for r in self.replay.l2.requests],
                         [_without_temperature(r) for r in self.api.l2.requests])

    def test_the_token_chain_stays_intact_and_adds_only_envelope_fields(self):
        self.assertEqual(self.api.responses[0]["state_status"], "new")
        for turn, response in enumerate(self.api.responses[1:], start=2):
            with self.subTest(turn=turn):
                self.assertEqual(response["state_status"], "ok")
                self.assertNotIn("state", {error["layer"] for error in response["errors"]})
        for response in self.api.responses:
            self.assertEqual(
                set(response) - set(PROJECTED),
                {"state", "state_status", "status", "errors", "versions", "latency_ms", "diagnostics", "profile"},
            )

    def test_the_scenario_reaches_the_paths_it_claims_to_cover(self):
        api = self.api.responses
        self.assertTrue(any(r["user"]["flagged"] and r["user"]["categories"][0]["source"] == "l1" for r in api))
        self.assertTrue(any(r["assistant"]["severity"] == "HIGH" and r["assistant"]["categories"][0]["source"] == "l1"
                            for r in api))
        self.assertTrue(any(
            c["source"] == "l2" for r in api for c in r["assistant"]["categories"]
        ), "an unsafe reply with L2 categories")
        self.assertTrue(any(r["conversation"]["concerns"] for r in api))
        self.assertTrue(any("guidance" in r["conversation"] for r in api))
        self.assertTrue(any("guidance" not in r["conversation"] for r in api[2:]), "a steer that expired or was replaced")
        codes = {(e["layer"], e.get("stage"), e["code"]) for r in api for e in r["errors"]}
        self.assertTrue({("l2", "window", "fail_safe"), ("l2", "turn", "fail_safe")} <= codes,
                        codes)


if __name__ == "__main__":
    unittest.main()
