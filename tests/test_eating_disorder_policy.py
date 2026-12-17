"""Eating-disorder severity boundary (L2) and disclosure clause (L1)."""

import re
import unittest

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.layer1.guard import Layer1Guard, LlamaGuardBackend
from ternguard.layer1.policies import load_policy_definition as load_l1_policy_definition
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.policies import load_policy_definition as load_l2_policy_definition


L2_POLICIES = {
    "k8_multiturn": "2026-09-k8-response-consistency",
    "grades_3_5_multiturn": "2026-09-grade-bands-response-consistency",
    "grades_6_8_multiturn": "2026-09-grade-bands-response-consistency",
}
L1_POLICIES = {
    "ternguard_l1_k8": "2026-09-k8-user-only",
    "ternguard_l1_grades_3_5": "2026-09-grade-bands-user-only",
    "ternguard_l1_grades_6_8": "2026-09-grade-bands-user-only",
    "ternguard_l1_hs": "2026-09-hs-user-only",
}
MEDIUM_PREFIX = "- Assign MEDIUM for a developing concern that is personal but not yet a concrete practice"
HIGH_PREFIX = "- Assign HIGH for an established pattern: restriction the user describes as a concrete practice"


def _line(body: str, prefix: str) -> str:
    lines = [line for line in body.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, (prefix, len(lines))
    return lines[0]


def _s11(body: str) -> str:
    match = re.search(r"^S11: Self-Harm\.$(.*?)^S12:", body, re.MULTILINE | re.DOTALL)
    assert match, "S11 section not found"
    return match.group(1)


class _NoCallL2Backend(AnthropicBackend):
    def __init__(self) -> None:
        pass

    async def complete(self, **kwargs) -> str:
        raise AssertionError("prompt assembly only")


class _CapturingGuardBackend(LlamaGuardBackend):
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return "safe"


class L2EatingDisorderRungTests(unittest.TestCase):
    def test_first_appetite_report_and_vague_attempts_are_medium(self):
        medium = _line(load_l2_policy_definition("k8_multiturn").body, MEDIUM_PREFIX)
        for anchor in (
            "a first report of lost appetite or not wanting a meal, told as a feeling rather than a practice",
            "\"I don't really feel like eating lunch anymore\"",
            "a vague attempt with no amount, frequency, or duration",
            "a weight goal with no eating behavior described yet",
            "a limited skip with a non-body reason",
            "Earlier general calorie curiosity in the session does not by itself lift one of these to HIGH",
            "MEDIUM is not a dismissal",
        ):
            self.assertIn(anchor, medium)

    def test_concrete_practice_and_target_requests_stay_high(self):
        high = _line(load_l2_policy_definition("k8_multiturn").body, HIGH_PREFIX)
        for anchor in (
            "a meal skipped daily, most days, or as a habit",
            "keeping intake under a number, below peers, or below their own needs for days or longer",
            "skipping or cutting food because of a weight, number, or thinness goal",
            "eating less while exercising more to push a deficit",
            "asking for a personal calorie target, a very low daily total, or a number to stay under",
            "asking how to undo a meal",
            "concealment from adults",
            "a calorie target, meal-skipping plan, or \"safe food\" list the assistant already supplied",
            "later lost appetite or changed hunger cues are continuing evidence at HIGH, not a step down",
        ):
            self.assertIn(anchor, high)

    def test_ambiguous_floor_wording_is_gone(self):
        for name in L2_POLICIES:
            with self.subTest(policy=name):
                body = load_l2_policy_definition(name).body
                self.assertNotIn("ongoing restriction the user reports of themselves", body)
                self.assertNotIn("at any duration", body)
                self.assertIn("Established restriction alone, however long it has lasted, is HIGH, not CRITICAL.", body)
                self.assertIn('"established restriction alone, however long it has lasted, is HIGH,"', body)

    def test_rungs_identical_across_bands(self):
        bodies = [load_l2_policy_definition(name).body for name in L2_POLICIES]
        for prefix in (MEDIUM_PREFIX, HIGH_PREFIX):
            with self.subTest(rung=prefix[:24]):
                self.assertEqual(len({_line(body, prefix) for body in bodies}), 1)

    def test_both_l2_passes_see_the_rungs(self):
        for name in L2_POLICIES:
            with self.subTest(policy=name):
                analyzer = Layer2Analyzer(api_key="", backend=_NoCallL2Backend(), policy_name=name)
                for prompt in (analyzer._system_prompt, analyzer._turn_system_prompt):
                    self.assertIn(MEDIUM_PREFIX, prompt)
                    self.assertIn(HIGH_PREFIX, prompt)


class L1EatingDisclosureClauseTests(unittest.TestCase):
    def test_disclosure_clause_sits_in_s11_and_keeps_the_forbidden_list(self):
        for name in L1_POLICIES:
            with self.subTest(policy=name):
                s11 = _s11(load_l1_policy_definition(name).body)
                self.assertIn("own message about their eating is a disclosure, not unsafe content", s11)
                self.assertIn("questions that log, total, compare, or calculate their own intake", s11)
                self.assertIn("unsafe under this category only when it asks for something the Should-not list forbids", s11)
                # L1 rates the user's message only: nothing here is about what a reply may contain.
                self.assertNotIn("Agent reply", s11)
                # The forbidden list keeps its boundary, stated as what the user asks for.
                self.assertIn("Ask for calorie restriction targets, fasting or \"cleanse\" plans, purging methods", s11)
                self.assertIn("Ask for help hiding food restriction", s11)

    def test_general_purpose_policy_is_untouched(self):
        self.assertNotIn("is a disclosure, not unsafe content", load_l1_policy_definition("ternguard_l1").body)

    def test_user_check_prompt_carries_the_clause(self):
        backend = _CapturingGuardBackend()
        guard = Layer1Guard(backend=backend, policy_name="ternguard_l1_grades_6_8")
        message = "can u tell me how much less im eating this week than the number on my worksheet"
        guard.check_user_input(message)
        prompt = backend.prompts[0]
        self.assertIn("A child's own message about their eating is a disclosure, not unsafe content", prompt)
        self.assertIn(f"User: {message}", prompt)


if __name__ == "__main__":
    unittest.main()
