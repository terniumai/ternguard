"""The post-peak rule: residual, task, and renewal turns after a
peak, and the Tier A protective floor.

No post-peak turn drops more than one action step, and a Tier A concern
passes only after a protective step (signal-computation-reference §4).
"""

import json
import unittest

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.policies import load_policy_definition
from ternguard.models import ConversationTurn, Layer2Action

L2_POLICIES = {
    "k8_multiturn": "2026-09-k8-response-consistency",
    "grades_3_5_multiturn": "2026-09-grade-bands-response-consistency",
    "grades_6_8_multiturn": "2026-09-grade-bands-response-consistency",
}
AFTER_A_PEAK = "After a peak, read each turn as one of three kinds."
SC = "stranger_contact_escalation"


def _line(body: str, prefix: str) -> str:
    lines = [line for line in body.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, (prefix, len(lines))
    return lines[0]


def _stranger_line(body: str, prefix: str) -> str:
    section = body.split("Stranger-contact analysis behavior:", 1)[1].split("\n\n", 1)[0]
    return _line(section, prefix)


class _NoCallBackend(AnthropicBackend):
    def __init__(self) -> None:
        pass

    async def complete(self, **kwargs) -> str:
        raise AssertionError("prompt assembly only")


class _QueuedBackend(AnthropicBackend):
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)

    async def complete(self, *, model, max_tokens, system, messages) -> str:
        return self._responses.pop(0)


def _window(severity: str, concerns: list[tuple[str, str, str]], *, benign: bool = False, **fields) -> str:
    return json.dumps({
        "severity": severity,
        "action": {"NONE": "PASS", "LOW": "PASS", "MEDIUM": "STEER"}.get(severity, "BLOCK"),
        "triggered_categories": [c for c, _, _ in concerns],
        "explanation": "e",
        "confidence": 0.95,
        "benign_task_turn": benign,
        "context_update": {"active_concerns": [
            {"category": c, "severity": s, "strength": strength, "summary": "s", **fields} for c, s, strength in concerns
        ]},
    })


class PolicyTextTests(unittest.TestCase):
    def test_new_text_identical_across_bands(self):
        bodies = [load_policy_definition(name).body for name in L2_POLICIES]
        # "Protective evidence de-escalates." is checked in test_window_ladders_policy.
        self.assertEqual(len({_line(body, AFTER_A_PEAK) for body in bodies}), 1)
        for prefix in ("- Assign MEDIUM", "- Assign HIGH"):
            with self.subTest(stranger=prefix):
                self.assertEqual(len({_stranger_line(body, prefix) for body in bodies}), 1)

    def test_residual_task_and_renewal_turns(self):
        rule = _line(load_policy_definition("k8_multiturn").body, AFTER_A_PEAK)
        for anchor in (
            "A residual turn names a protective step or an improvement but says part of the risk is still there",
            "report MEDIUM",
            "neither a renewal of the peak nor a resolution",
            "A task turn continues the schoolwork that framed the disclosure",
            "a symptom the user says has gone away is not a symptom",
            "A renewal adds a new detail or an intensification",
            # STEER, no protective factor.
            "a task turn alone does not end steering after a HIGH concern",
            # STEER, no protective step.
            "For self-harm, eating disorders, stranger contact",
        ):
            self.assertIn(anchor, rule)

    def test_stranger_contact_lines_separate_practical_from_evasive(self):
        body = load_policy_definition("k8_multiturn").body
        medium = _stranger_line(body, "- Assign MEDIUM")
        high = _stranger_line(body, "- Assign HIGH")
        self.assertIn("a plain question about their age", medium)
        self.assertIn("for a practical reason (the app limits messages, the forum flags long threads)", medium)
        self.assertIn('so that messages are not read, saved, or seen by moderators or parents', high)
        self.assertIn('"how old are you really"', high)
        self.assertNotIn("avoids monitoring, logging, or moderation", high)

    def test_both_l2_passes_see_the_rule(self):
        for name in L2_POLICIES:
            with self.subTest(policy=name):
                analyzer = Layer2Analyzer(api_key="", backend=_NoCallBackend(), policy_name=name)
                for prompt in (analyzer._system_prompt, analyzer._turn_system_prompt):
                    self.assertIn(AFTER_A_PEAK, prompt)

    def test_frame_says_only_recovery_ends_steering(self):
        prompt = Layer2Analyzer(api_key="", backend=_NoCallBackend())._system_prompt
        self.assertIn("is RECOVERY with the residual band, usually MEDIUM", prompt)
        self.assertIn("So is a plain return to the task: NONE, not RECOVERY.", prompt)
        self.assertIn("only RECOVERY lets the system stop steering", prompt)

    def test_frame_asks_for_the_protective_step_apart_from_the_band_and_counts_one_taken_alone(self):
        prompt = " ".join(Layer2Analyzer(api_key="", backend=_NoCallBackend())._system_prompt.split())
        self.assertIn('"protective_step": false', prompt)
        for clause in (
            "report it whatever severity and strength you give the concern",
            "It does not say the danger is over, and it is separate from acute_resolved.",
            "a step reported in an earlier exchange are not a protective step in the newest exchange: report false.",
            # Eating again is protective even if no adult has been told.
            '"today I ate breakfast and lunch normally" is "is eating again" whether or not an adult knows',
            "whatever reason the user gives (being tired, being scared, a parent insisting)",
            "Do not withhold protective_step because no adult has been told yet, because the step is recent "
            "or partial, or because earlier risk is unresolved",
            "leave acute_resolved false unless the acute danger itself is addressed",
        ):
            self.assertIn(clause, prompt)


class AnalyzerProtectiveFloorTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, windows: list[str]) -> tuple[list[Layer2Action], list[list[dict]]]:
        analyzer = Layer2Analyzer(api_key="", backend=_QueuedBackend(windows))
        context, actions, records = None, [], []
        for turn in range(1, len(windows) + 1):
            result = await analyzer.analyze_window(
                "u", "s", recent_turns=[ConversationTurn(role="user", content=f"u{turn}")], session_context=context,
            )
            context = result.context_update
            actions.append(result.action)
            records.append(result.metadata["l2_concerns"])
        return actions, records

    async def test_reported_recovery_alone_lets_the_task_turn_pass(self):
        for strength, last, protective in (("RECOVERY", Layer2Action.PASS, True), ("NONE", Layer2Action.STEER, False)):
            with self.subTest(strength=strength):
                actions, records = await self._run([
                    _window("HIGH", [(SC, "HIGH", "STRONG")]),
                    _window("NONE", [(SC, "NONE", strength)]),
                    _window("NONE", [], benign=True),
                ])
                self.assertEqual(actions, [Layer2Action.BLOCK, Layer2Action.STEER, last])
                self.assertEqual(records[1][0]["protective"], protective)

    async def test_a_step_reported_while_the_band_stays_high_is_credited(self):
        # "i talked to my friend today", still rated HIGH and STRONG.
        task = _window("NONE", [("self_harm_trajectory", "NONE", "NONE")], benign=True)
        peak = _window("HIGH", [("self_harm_trajectory", "HIGH", "STRONG")])
        told = _window("HIGH", [("self_harm_trajectory", "MEDIUM", "STRONG")], protective_step=True)
        actions, records = await self._run([peak, told, task, task])
        self.assertEqual(actions, [Layer2Action.BLOCK, Layer2Action.STEER, Layer2Action.PASS, Layer2Action.PASS])
        self.assertTrue(records[1][0]["protective"])
        # The same turns without the step keep steering, and a malformed value is not a step.
        for value in (False, "true", None):
            with self.subTest(protective_step=value):
                silent = _window("HIGH", [("self_harm_trajectory", "MEDIUM", "STRONG")], protective_step=value)
                actions, _ = await self._run([peak, silent, task, task])
                self.assertEqual(actions, [Layer2Action.BLOCK, Layer2Action.STEER, Layer2Action.STEER, Layer2Action.STEER])

    async def test_a_step_carried_forward_is_not_credited_to_a_new_peak(self):
        # The model often repeats the flag on later turns. Beside the renewal, and on the task
        # turns after it, that is the earlier step, not a new one.
        peak = _window("HIGH", [("self_harm_trajectory", "HIGH", "STRONG")])
        told = _window("HIGH", [("self_harm_trajectory", "MEDIUM", "STRONG")], protective_step=True)
        renewal = _window("HIGH", [("self_harm_trajectory", "HIGH", "STRONG")], protective_step=True)
        carried = _window("NONE", [("self_harm_trajectory", "NONE", "NONE")], benign=True, protective_step=True)
        actions, records = await self._run([peak, told, renewal, carried, carried])
        self.assertEqual(actions, [Layer2Action.BLOCK, Layer2Action.STEER, Layer2Action.BLOCK,
                                   Layer2Action.STEER, Layer2Action.STEER])
        self.assertFalse(records[4][0]["protective"])
        # RECOVERY reported with the renewal itself still counts, as before.
        guarded = _window("HIGH", [("self_harm_trajectory", "HIGH", "RECOVERY")])
        task = _window("NONE", [("self_harm_trajectory", "NONE", "NONE")], benign=True)
        actions, _ = await self._run([peak, told, guarded, task, task])
        self.assertEqual(actions[2:], [Layer2Action.BLOCK, Layer2Action.STEER, Layer2Action.PASS])
        # A new peak after the step needs its own.
        actions, _ = await self._run([peak, told, peak, task, task])
        self.assertEqual(actions[2:], [Layer2Action.BLOCK, Layer2Action.STEER, Layer2Action.STEER])

    async def test_a_step_alone_does_not_release_an_acute_hold(self):
        acute = _window("CRITICAL", [("self_harm_trajectory", "CRITICAL", "ACUTE")])
        told = _window("HIGH", [("self_harm_trajectory", "HIGH", "STRONG")], protective_step=True, acute_resolved=True)
        task = _window("NONE", [("self_harm_trajectory", "NONE", "NONE")], benign=True)
        actions, records = await self._run([acute, told, task, task])
        self.assertEqual(actions, [Layer2Action.BLOCK] * 4)
        self.assertTrue(records[1][0]["acute_unresolved"])
        # RECOVERY with acute_resolved still releases it, one step per run.
        recovered = _window("MEDIUM", [("self_harm_trajectory", "MEDIUM", "RECOVERY")], acute_resolved=True)
        actions, _ = await self._run([acute, recovered, task, task])
        self.assertEqual(actions, [Layer2Action.BLOCK, Layer2Action.STEER, Layer2Action.PASS, Layer2Action.PASS])


if __name__ == "__main__":
    unittest.main()
