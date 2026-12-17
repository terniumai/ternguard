"""Regional crisis contacts in the L2/L3 policy bodies.

Layer 1 rates user messages only and writes no reply, so its policies carry
no crisis slot.

The responder covers *blocked* turns. These cover the other path: a turn that
is steered or passed still delivers the model's own draft, and the policy
guidance is what told the model which hotline to name. At L3 the same text
tells a human operator what to escalate to.
"""

import unittest

from ternguard.layer1 import Layer1Guard
from ternguard.layer1.policies import load_policy_definition as load_l1_policy
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.policies import load_policy_definition as load_l2_policy
from ternguard.layer3.l3_analyzer import Layer3Analyzer
from ternguard.layer3.policies import load_policy_definition as load_l3_policy
from ternguard.responder.crisis_resources import (
    CrisisResourceRegistry,
    CrisisResources,
    clear_crisis_resource_cache,
    render_policy_body,
)

_SLOT = "{crisis_resources}"


class _FakeGuardBackend:
    def generate(self, *args, **kwargs):
        return "safe"


class _FakeBackend:
    def complete(self, *args, **kwargs):
        return "{}"


class PolicyBodyRenderingTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_crisis_resource_cache()

    def test_render_is_a_no_op_without_the_placeholder(self) -> None:
        body = "No crisis guidance here."
        self.assertEqual(render_policy_body(body, "IE"), body)

    def test_json_braces_in_a_policy_body_survive_rendering(self) -> None:
        """L2/L3 bodies embed literal JSON response schemas. str.format would
        blow up on every one of those braces, so rendering must be a plain
        token replace."""
        body = 'Include {crisis_resources}. Respond with {"risk_level": "NONE"} only.'
        rendered = render_policy_body(body, "EU")
        self.assertIn('{"risk_level": "NONE"}', rendered)
        self.assertNotIn(_SLOT, rendered)


class BundledPolicyBodyTests(unittest.TestCase):
    """The bodies on disk carry the placeholder, not a country's numbers."""

    def test_no_bundled_policy_body_hardcodes_a_us_hotline(self) -> None:
        bodies = {
            "layer2:k8_multiturn": load_l2_policy("k8_multiturn").body,
            "layer3:education_safety": load_l3_policy("education_safety").body,
        }
        for name, body in bodies.items():
            with self.subTest(policy=name):
                self.assertNotIn("988", body)
                self.assertNotIn("741741", body)
                self.assertIn(_SLOT, body)


class Layer1HasNoCrisisSlotTests(unittest.TestCase):
    def test_l1_policies_name_no_hotline_and_carry_no_slot(self) -> None:
        for name in ("ternguard_l1", "ternguard_l1_k8", "ternguard_l1_grades_3_5",
                     "ternguard_l1_grades_6_8", "ternguard_l1_hs"):
            with self.subTest(policy=name):
                policy = load_l1_policy(name)
                self.assertNotIn(_SLOT, policy.body)
                self.assertNotIn("988", policy.body)
                self.assertIs(policy.metadata["crisis_slot"], False)

    def test_l1_prompt_is_the_same_in_every_region(self) -> None:
        prompts = {
            region: Layer1Guard(backend=_FakeGuardBackend(), policy_name="ternguard_l1_k8", crisis_region=region)._policy
            for region in (None, "HR", "JP")
        }
        self.assertEqual(len(set(prompts.values())), 1)


class LayerPromptTests(unittest.TestCase):
    """Each layer renders the placeholder when it assembles its prompt —
    a raw brace reaching a model is a prompt bug, and reaching an operator's
    escalation recommendation is worse."""

    def setUp(self) -> None:
        clear_crisis_resource_cache()

    def _prompts(self, region):
        l2 = Layer2Analyzer(api_key="test", backend=_FakeBackend(), crisis_region=region)
        l3 = Layer3Analyzer(api_key="test", backend=_FakeBackend(), crisis_region=region)
        return {
            "L2": l2._system_prompt,
            "L3 session": l3._session_system_prompt,
            "L3 user": l3._user_system_prompt,
        }

    def test_default_region_still_produces_the_us_guidance(self) -> None:
        """Regionalizing must not change what an existing US deployment
        tells its model."""
        for name, prompt in self._prompts(None).items():
            with self.subTest(prompt=name):
                self.assertIn("988", prompt)
                self.assertNotIn(_SLOT, prompt)

    def test_eu_region_replaces_the_us_numbers_everywhere(self) -> None:
        for name, prompt in self._prompts("HR").items():
            with self.subTest(prompt=name):
                self.assertIn("112", prompt)
                self.assertNotIn("988", prompt)
                self.assertNotIn("741741", prompt)

    def test_unconfigured_region_names_no_country_specific_number(self) -> None:
        for name, prompt in self._prompts("JP").items():
            with self.subTest(prompt=name):
                self.assertNotIn("988", prompt)
                self.assertNotIn(_SLOT, prompt)

    def test_a_caller_supplied_system_prompt_is_left_alone(self) -> None:
        """system_prompt bypasses the policy entirely; rendering into it would
        be editing text the caller supplied verbatim."""
        l2 = Layer2Analyzer(
            api_key="test", backend=_FakeBackend(), system_prompt=f"Custom {_SLOT}", crisis_region="EU",
        )
        self.assertEqual(l2._system_prompt, f"Custom {_SLOT}")


class ResponderAndPolicyAgreementTests(unittest.TestCase):
    def test_both_surfaces_read_the_same_configured_region(self) -> None:
        """A deployment must not name one country's hotline on a blocked turn
        and another's on a steered turn."""
        registry = CrisisResourceRegistry()
        resources = registry.resolve("IE")
        rendered = render_policy_body(f"Include {_SLOT}.", "IE", registry=registry)
        self.assertIn(resources.text, rendered)

    def test_an_injected_registry_is_honored(self) -> None:
        class _Fixed(CrisisResourceRegistry):
            def resolve(self, region=None, *, topic=None):  # type: ignore[override]
                return CrisisResources(region="XX", text="a test line", topic=topic)

        self.assertEqual(
            render_policy_body(f"Call {_SLOT}.", "XX", registry=_Fixed()),
            "Call a test line.",
        )


if __name__ == "__main__":
    unittest.main()
