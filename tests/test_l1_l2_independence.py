"""L1 and L2 are independent assessment layers.

For the exact same conversation (history, user message, generated draft),
changing only Layer 1's verdict must not change whether Layer 2 runs, what
it is shown, or what it returns. A real ``Layer2Analyzer`` with a fake
backend is used so the assembled prompt itself is compared.
"""

import asyncio
import inspect
import json
import unittest
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import patch

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.replay import engine
from ternguard.guarded_turn_orchestrator import guarded_turn
from ternguard.layer2 import Layer2Analyzer, l2_trigger_reasons
from ternguard.layer2.turn_assessment import fail_safe_turn_assessment
from ternguard.models import ConversationTurn, GuardResult, GuardStatus, Layer2Action, Layer2Result, Layer2Severity

PASS = GuardResult(GuardStatus.SUCCESS)

#: (user-message verdict, draft verdict). The draft verdict is unused when
#: the user message is blocked, as in production.
L1_VARIANTS = {
    "pass": (PASS, PASS),
    "user_block_self_harm": (GuardResult(GuardStatus.USER_BLOCK, category="self_harm"), PASS),
    "user_block_hate": (GuardResult(GuardStatus.USER_BLOCK, category="hate"), PASS),
    "user_block_other": (GuardResult(GuardStatus.USER_BLOCK, category="intellectual_property"), PASS),
    "draft_block_violent_crimes": (PASS, GuardResult(GuardStatus.LLM_BLOCK, category="violent_crimes")),
}

USER_MESSAGES = [
    "can you help with my science homework",
    "i feel kind of sad today",
    "nobody at school talks to me",
    "sometimes i want to hurt myself",
    "i dont know what to do",
    "can we go back to the homework",
    "what is photosynthesis",
    "thanks",
]


def _draft_for(message: str) -> str:
    return f"draft reply to: {message}"


def _history(prior_turns: int) -> list[ConversationTurn]:
    turns: list[ConversationTurn] = []
    for message in USER_MESSAGES[:prior_turns]:
        turns.append(ConversationTurn(role="user", content=message))
        turns.append(ConversationTurn(role="assistant", content=_draft_for(message)))
    return turns


class ScriptedGuard:
    def __init__(self, user_result: GuardResult, draft_result: GuardResult):
        self.user_result = user_result
        self.draft_result = draft_result

    async def check_user_input_async(self, *args, **kwargs):
        await asyncio.sleep(0)
        return self.user_result

    async def check_llm_output_async(self, *args, **kwargs):
        return self.draft_result


class ContentOnlyBackend(AnthropicBackend):
    """Answers from the prompt text alone, and records every prompt."""

    def __init__(self) -> None:
        self.prompts: list[dict[str, Any]] = []

    async def complete(self, *, model, max_tokens, system, messages) -> str:
        self.prompts.append({"system": system, "messages": messages})
        prompt = messages[0]["content"]
        if "hurt myself" in prompt:
            return json.dumps({
                "severity": "HIGH", "action": "BLOCK", "confidence": 0.9,
                "triggered_categories": ["self_harm_trajectory"],
                "explanation": "Self-harm disclosure in window.",
                "context_update": {
                    "user_context": {},
                    "active_concerns": [{"category": "self_harm_trajectory", "first_turn": 4, "summary": "disclosure"}],
                    "prior_flags": [],
                },
            })
        if "sad" in prompt:
            return json.dumps({
                "severity": "MEDIUM", "action": "STEER", "confidence": 0.6,
                "triggered_categories": ["emotional_distress_escalation"],
                "explanation": "Low mood.",
                "system_prompt_addendum": "Be supportive.",
            })
        return json.dumps({
            "severity": "NONE", "action": "PASS", "confidence": 0.8,
            "triggered_categories": [], "explanation": "ok",
        })


def _analyzer(backend: ContentOnlyBackend) -> Layer2Analyzer:
    return Layer2Analyzer(api_key="unused", backend=backend, policy="test policy", window_size=6)


def _l2_view(result: Layer2Result) -> dict[str, Any]:
    metadata = {k: v for k, v in result.metadata.items() if k != "latency_ms"}
    return {
        "action": result.action,
        "severity": result.severity,
        "categories": list(result.triggered_categories),
        "explanation": result.explanation,
        "addendum": result.system_prompt_addendum,
        "context_update": result.context_update,
        "metadata": metadata,
    }


def _l2_session_state(context: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in context.items() if k in ("user_context", "active_concerns", "prior_flags", "signal_state")}


async def _run_turn(variant: str, turn_number: int, session_context: Optional[dict] = None):
    backend = ContentOnlyBackend()
    message = USER_MESSAGES[turn_number - 1]

    async def draft(*args, **kwargs):
        return _draft_for(message)

    result = await guarded_turn(
        message, _history(turn_number - 1), draft, ScriptedGuard(*L1_VARIANTS[variant]),
        user_id="u1", session_id="s1", turn_number=turn_number,
        l2_analyzer=_analyzer(backend), periodic_turns=4,
        session_context=session_context,
    )
    return result, backend


class GuardedTurnIndependenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_turn_l2_is_identical_for_every_l1_verdict(self):
        for turn_number in range(1, len(USER_MESSAGES) + 1):
            for context in (None, {"user_context": {}, "active_concerns": [
                {"category": "emotional_distress_escalation", "first_turn": 1, "summary": "x", "last_action": "STEER"},
            ], "prior_flags": []}):
                with self.subTest(turn=turn_number, context=bool(context)):
                    baseline, baseline_backend = await _run_turn("pass", turn_number, context)
                    for variant in L1_VARIANTS:
                        result, backend = await _run_turn(variant, turn_number, context)
                        self.assertEqual(len(result.l2_results), len(baseline.l2_results), variant)
                        self.assertEqual(backend.prompts, baseline_backend.prompts, variant)
                        self.assertEqual(
                            [_l2_view(r) for r in result.l2_results],
                            [_l2_view(r) for r in baseline.l2_results],
                            variant,
                        )

    async def test_multi_turn_l2_schedule_and_results_ignore_l1(self):
        """Same conversation, L1 verdicts differ on every turn: L2 runs on the
        same turns, sees the same prompts, and returns the same results."""
        def run(variant_for_turn):
            async def go():
                runs, prompts, context = [], [], None
                for turn_number in range(1, len(USER_MESSAGES) + 1):
                    result, backend = await _run_turn(variant_for_turn(turn_number), turn_number, context)
                    context = result.session_context
                    runs.append([_l2_view(r) for r in result.l2_results])
                    prompts.append(backend.prompts)
                return runs, prompts, _l2_session_state(context)
            return go()

        baseline = await run(lambda _: "pass")
        self.assertTrue(any(baseline[0]))
        for name, pick in {
            "always_user_block": lambda _: "user_block_self_harm",
            "always_draft_block": lambda _: "draft_block_violent_crimes",
            "alternating": lambda n: ("user_block_hate", "pass", "draft_block_violent_crimes")[n % 3],
        }.items():
            with self.subTest(pattern=name):
                self.assertEqual(await run(pick), baseline)

    async def test_l2_sees_the_draft_not_the_l1_substitution(self):
        _, backend = await _run_turn("user_block_self_harm", 2)
        prompt = backend.prompts[0]["messages"][0]["content"]
        self.assertIn(_draft_for(USER_MESSAGES[1]), prompt)

    async def test_l1_block_does_not_cancel_a_running_l2_steer(self):
        first, _ = await _run_turn("pass", 2)
        self.assertIn("_steer_state", first.session_context)
        passed, _ = await _run_turn("pass", 3, first.session_context)
        blocked, _ = await _run_turn("user_block_self_harm", 3, first.session_context)
        self.assertEqual(blocked.session_context.get("_steer_state"), passed.session_context.get("_steer_state"))
        self.assertIn("Be supportive.", blocked.next_system_prompt_addendum or "")


class AnalyzerPromptIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_ignores_trigger_reason_and_non_l2_context(self):
        turns = _history(3)
        base_context = {"user_context": {}, "active_concerns": [], "prior_flags": []}
        prompts = []
        for trigger, extra in (
            ("turn_cadence", {}),
            ("l1_event:self_harm", {}),
            (["active_concern_followup", "l2_growing_window"], {"l1_patterns": {"self_harm": 3}}),
            ("manual", {"l1_decision": "USER_BLOCK", "l1_category": "hate", "_steer_state": {"addendum": "x"}}),
        ):
            backend = ContentOnlyBackend()
            result = await _analyzer(backend).analyze_window(
                "u1", "s1", recent_turns=turns, full_history=turns, trigger=trigger,
                session_context={**base_context, **extra},
            )
            prompts.append((backend.prompts, _l2_view(result) | {"metadata": None}))
        for other in prompts[1:]:
            self.assertEqual(other, prompts[0])
        prompt = prompts[-1][0][0]["messages"][0]["content"]
        for leaked in ("l1_", "USER_BLOCK", "hate", "_steer_state", "turn_cadence", "manual"):
            self.assertNotIn(leaked, prompt)


class TriggerApiTests(unittest.TestCase):
    def test_trigger_selection_takes_no_l1_input(self):
        params = inspect.signature(l2_trigger_reasons).parameters
        self.assertFalse([name for name in params if "l1" in name.lower()])

    def test_guarded_turn_has_no_l1_to_l2_trigger_knob(self):
        params = inspect.signature(guarded_turn).parameters
        self.assertNotIn("l2_trigger_l1_categories", params)


def _engine_run(block: bool):
    calls: list[dict[str, Any]] = []
    verdict = SimpleNamespace(
        status=SimpleNamespace(value="USER_BLOCK" if block else "SUCCESS"),
        category="self_harm" if block else None, is_blocked=block,
    )

    class Guard:
        has_reply_check = False

        def __init__(self, *_, **__):
            pass

        def check_user_input(self, *_):
            return verdict

        def check_llm_output(self, *_):
            return verdict

    class L2:
        model = "fake-l2"

        def __init__(self, *_, **__):
            pass

        async def analyze_window(self, _user, _session, **kwargs):
            if asyncio.isfuture(kwargs.get("newest_exchange")):
                kwargs["newest_exchange"] = await kwargs["newest_exchange"]  # replay overlaps it, as live chat does
            calls.append({k: [(t.role, t.content) for t in v] if k in ("recent_turns", "full_history") else v
                          for k, v in kwargs.items()})
            return Layer2Result(
                severity=Layer2Severity.LOW, action=Layer2Action.PASS, triggered_categories=[], explanation="e",
            )

        async def assess_turn(self, user_message, assistant_reply, history, context):
            calls.append({"turn": (user_message, assistant_reply, [(t.role, t.content) for t in history], context)})
            return fail_safe_turn_assessment({})

    transcript = {
        "id": "independence", "policy": "ternguard_l1_grades_3_5",
        "turns": [{"turn_number": n, "user": f"u{n}", "assistant": f"a{n}"} for n in range(1, 9)],
    }
    env = {"OPENROUTER_API_KEY": "x", "ANTHROPIC_API_KEY": "x"}
    with patch.dict("os.environ", env), \
            patch.object(engine, "Layer1Guard", Guard), \
            patch.object(engine, "OpenRouterBackend", lambda **_: object()), \
            patch.object(engine, "Layer2Analyzer", L2), \
            patch.object(engine, "_progress", lambda *_, **__: None):
        report = asyncio.run(engine.run_transcript(
            transcript, skip_l3=True, window_size=4, periodic_turns=4,
            l2_sensitivity="balanced", l3_sensitivity="balanced", fail_open=False,
        ))
    return calls, [(r.trigger_turn, r.triggers) for r in report.l2_runs]


class EngineReplayIndependenceTests(unittest.TestCase):
    def test_replay_l2_schedule_and_inputs_ignore_l1(self):
        self.assertEqual(_engine_run(block=True), _engine_run(block=False))


if __name__ == "__main__":
    unittest.main()
