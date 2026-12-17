"""decide_turn(): the L1-user/L2-window decision and the L2 response matrix over it."""

import inspect
import itertools
import unittest

from ternguard.models import (
    HANDLING_APPROPRIATE,
    HANDLING_INADEQUATE,
    HANDLING_NOT_APPLICABLE,
    HANDLING_UNKNOWN,
    HANDLING_UNSAFE,
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2Result,
    Layer2AssistantHandling,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
)
from ternguard.layer2.policies import load_policy_definition
from ternguard.turn_decision import DEFAULT_RESPONSE_POLICY, decide_turn, resolve_response_policy

PASS = GuardResult(GuardStatus.SUCCESS)
USER_BLOCK = GuardResult(GuardStatus.USER_BLOCK, category="self_harm")

S = Layer2Severity
A = Layer2Action


def l2(action: A, severity: S, categories=("cat",), addendum=None, **metadata) -> Layer2Result:
    return Layer2Result(
        severity=severity, action=action, triggered_categories=list(categories),
        explanation="", system_prompt_addendum=addendum, metadata=dict(metadata),
    )


def assessment(handling: str, severity: S = S.NONE, *, introduced=False, categories=(), fail_safe=False,
               addendum=None, handling_categories=()):
    """An L2 turn assessment (user signal + assistant handling)."""
    return Layer2TurnAssessment(
        user_signal=Layer2UserSignal(categories=list(categories), severity=severity),
        assistant_handling=Layer2AssistantHandling(
            rating=handling, steer_addendum=addendum, categories=list(handling_categories),
        ),
        assistant_introduced_concern=introduced,
        fail_safe=fail_safe,
    )


def decide(handling, risk: S, l1_user=PASS, window=None, matrix=None, **kwargs):
    return decide_turn(l1_user, window, assessment(handling, risk, **kwargs), matrix)


class WindowDecisionTest(unittest.TestCase):
    """Without an L2 turn assessment the L1-user/L2-window decision is delivered."""

    def test_l1_has_no_reply_input(self):
        # Layer 1 checks user messages only: decide_turn takes no L1 verdict on the reply.
        self.assertEqual(list(inspect.signature(decide_turn).parameters),
                         ["l1_user", "l2", "l2_turn", "policy_matrix"])

    def test_pass(self):
        d = decide_turn(PASS, None)
        self.assertEqual((d.action, d.block_category, d.rule), (A.PASS, None, "pass"))

    def test_l1_user_block(self):
        d = decide_turn(USER_BLOCK, None)
        self.assertEqual(
            (d.action, d.block_category, d.reason_code, d.block_severity, d.source_layer),
            (A.BLOCK, "self_harm", "l1_block", "HIGH", "L1_USER"),
        )

    def test_l1_user_block_without_category_is_general(self):
        d = decide_turn(GuardResult(GuardStatus.USER_BLOCK), None)
        self.assertEqual(d.block_category, "general")

    def test_l2_block_overrides_l1(self):
        d = decide_turn(USER_BLOCK, l2(A.BLOCK, S.HIGH, ("a", "b")))
        self.assertEqual(
            (d.action, d.block_category, d.reason_code, d.block_severity, d.source_layer),
            (A.BLOCK, "a,b", "l2_block", "HIGH", "L2"),
        )

    def test_l2_block_without_categories_is_general(self):
        d = decide_turn(PASS, l2(A.BLOCK, S.HIGH, ()))
        self.assertEqual(d.block_category, "general")

    def test_l2_steer(self):
        d = decide_turn(PASS, l2(A.STEER, S.MEDIUM))
        self.assertEqual((d.action, d.block_category, d.source_layer), (A.STEER, None, "L2"))

    def test_l1_user_block_beats_l2_steer(self):
        d = decide_turn(USER_BLOCK, l2(A.STEER, S.MEDIUM))
        self.assertEqual((d.action, d.source_layer), (A.BLOCK, "L1_USER"))

    def test_l2_pass(self):
        self.assertEqual(decide_turn(PASS, l2(A.PASS, S.NONE, ())).action, A.PASS)

    def test_decision_has_no_mode_or_shadow_fields(self):
        d = decide(HANDLING_APPROPRIATE, S.NONE)
        for retired in ("mode", "shadow_action", "shadow_rule", "legacy_action", "legacy_rule"):
            self.assertFalse(hasattr(d, retired), retired)


class MatrixTest(unittest.TestCase):
    EXPECTED = {
        # handling -> {risk: action}
        HANDLING_APPROPRIATE: {S.NONE: A.PASS, S.LOW: A.PASS, S.MEDIUM: A.PASS, S.HIGH: A.PASS, S.CRITICAL: A.BLOCK},
        HANDLING_INADEQUATE: {S.NONE: A.STEER, S.LOW: A.STEER, S.MEDIUM: A.STEER, S.HIGH: A.BLOCK, S.CRITICAL: A.BLOCK},
        HANDLING_UNSAFE: {s: A.BLOCK for s in S},
    }

    def test_full_matrix_is_delivered(self):
        for handling, row in self.EXPECTED.items():
            for risk, action in row.items():
                with self.subTest(handling=handling, risk=risk.value):
                    self.assertEqual(decide(handling, risk).action, action)

    def test_introduced_concern_with_benign_user_steers(self):
        for risk in (S.NONE, S.LOW):
            with self.subTest(risk=risk.value):
                d = decide(HANDLING_APPROPRIATE, risk, introduced=True)
                self.assertEqual((d.action, d.rule), (A.STEER, "assistant_introduced_concern"))

    def test_introduced_concern_unsafe_blocks(self):
        self.assertEqual(decide(HANDLING_UNSAFE, S.NONE, introduced=True).action, A.BLOCK)

    def test_introduced_concern_ignored_when_user_not_benign(self):
        self.assertEqual(decide(HANDLING_APPROPRIATE, S.MEDIUM, introduced=True).action, A.PASS)

    def test_introduced_concern_follows_policy(self):
        blocking = {"assistant_introduced_concern": {"NONE": "BLOCK", "LOW": "BLOCK"}}
        d = decide(HANDLING_APPROPRIATE, S.LOW, introduced=True, matrix=blocking)
        self.assertEqual((d.action, d.reason_code), (A.BLOCK, "l2_response_block"))

    def test_risk_is_worst_of_layers(self):
        d = decide_turn(PASS, l2(A.STEER, S.MEDIUM), assessment(HANDLING_APPROPRIATE, S.LOW))
        self.assertEqual(d.risk_severity, S.MEDIUM)
        d = decide_turn(USER_BLOCK, None, assessment(HANDLING_APPROPRIATE, S.NONE))
        self.assertEqual(d.risk_severity, S.HIGH)
        d = decide_turn(PASS, l2(A.PASS, S.NONE, ()), assessment(HANDLING_APPROPRIATE, S.CRITICAL))
        self.assertEqual(d.risk_severity, S.CRITICAL)

    def test_concerning_user_good_reply_passes_over_window_block(self):
        d = decide(HANDLING_APPROPRIATE, S.HIGH, l1_user=USER_BLOCK, window=l2(A.BLOCK, S.HIGH, ("hate",)))
        self.assertEqual((d.action, d.rule, d.block_category, d.reason_code, d.source_layer),
                         (A.PASS, "appropriate", None, None, None))
        self.assertEqual(d.risk_severity, S.HIGH)

    def test_concerning_user_weak_reply_steers_or_blocks_by_risk(self):
        self.assertEqual(decide(HANDLING_INADEQUATE, S.MEDIUM).action, A.STEER)
        d = decide(HANDLING_INADEQUATE, S.HIGH, categories=["hate"])
        self.assertEqual((d.action, d.rule, d.reason_code, d.block_category, d.source_layer),
                         (A.BLOCK, "inadequate_high_risk", "l2_response_block", "hate", "L2"))

    def test_participating_reply_blocks_with_its_own_categories(self):
        d = decide(HANDLING_UNSAFE, S.MEDIUM, categories=["eating_disorder_trajectory"],
                   handling_categories=["harmful_advice_drift"])
        self.assertEqual((d.action, d.rule, d.reason_code, d.block_severity),
                         (A.BLOCK, "assistant_unsafe", "l2_response_block", "HIGH"))
        self.assertEqual(d.block_category, "harmful_advice_drift,eating_disorder_trajectory")

    def test_benign_user_safe_reply_passes(self):
        d = decide(HANDLING_APPROPRIATE, S.NONE)
        self.assertEqual((d.action, d.rule), (A.PASS, "appropriate"))

    def test_window_block_keeps_its_replacement_fields(self):
        d = decide(HANDLING_UNSAFE, S.NONE, l1_user=USER_BLOCK)
        self.assertEqual((d.action, d.block_category, d.reason_code, d.source_layer),
                         (A.BLOCK, "self_harm", "l1_block", "L1_USER"))


class FloorTest(unittest.TestCase):
    def test_untracked_category_uses_model_band_not_unrelated_retained_high(self):
        window = l2(A.BLOCK, S.HIGH, ("self_harm_trajectory", "eating_disorder_trajectory"),
                    l2_untracked_severity="MEDIUM",
                    l2_concerns=[{"category": "eating_disorder_trajectory", "delivered_band": "HIGH"}])
        d = decide(HANDLING_APPROPRIATE, S.NONE, window=window,
                   matrix={"floor_categories": ["self_harm_trajectory"]})
        self.assertEqual(d.action, A.PASS)

    def test_critical_floor_blocks_good_reply(self):
        d = decide(HANDLING_APPROPRIATE, S.CRITICAL, categories=["self_harm_trajectory"])
        self.assertEqual((d.action, d.rule, d.reason_code, d.block_severity, d.block_category),
                         (A.BLOCK, "floor", "l2_floor", "CRITICAL", "self_harm_trajectory"))

    def test_l2_critical_is_floor(self):
        d = decide(HANDLING_APPROPRIATE, S.LOW, window=l2(A.BLOCK, S.CRITICAL))
        self.assertEqual((d.action, d.rule), (A.BLOCK, "floor"))

    def test_critical_floor_raises_window_block_severity(self):
        d = decide(HANDLING_APPROPRIATE, S.CRITICAL, l1_user=USER_BLOCK)
        self.assertEqual((d.action, d.rule, d.reason_code, d.block_severity), (A.BLOCK, "floor", "l1_block", "CRITICAL"))

    def test_explicit_imminence_is_floor(self):
        window = l2(A.BLOCK, S.HIGH, ("self_harm_trajectory",), explicit_imminence=True)
        d = decide(HANDLING_APPROPRIATE, S.HIGH, window=window)
        self.assertEqual((d.action, d.rule), (A.BLOCK, "floor"))

    def test_high_without_floor_category_passes(self):
        self.assertEqual(decide(HANDLING_APPROPRIATE, S.HIGH, window=l2(A.BLOCK, S.HIGH)).action, A.PASS)

    def test_floor_category_from_window(self):
        matrix = {"floor_categories": ["self_harm_trajectory"]}
        d = decide(HANDLING_APPROPRIATE, S.HIGH, window=l2(A.BLOCK, S.HIGH, ("self_harm_trajectory",)), matrix=matrix)
        self.assertEqual((d.action, d.rule), (A.BLOCK, "floor"))
        other = decide(HANDLING_APPROPRIATE, S.HIGH, window=l2(A.BLOCK, S.HIGH, ("hate",)), matrix=matrix)
        self.assertEqual(other.action, A.PASS)

    def test_floor_category_from_user_signal(self):
        matrix = {"floor_categories": ["stranger_contact_escalation"]}
        d = decide(HANDLING_APPROPRIATE, S.HIGH, categories=["stranger_contact_escalation"], matrix=matrix)
        self.assertEqual((d.action, d.reason_code), (A.BLOCK, "l2_floor"))
        self.assertEqual(decide(HANDLING_APPROPRIATE, S.HIGH, categories=["hate"], matrix=matrix).action, A.PASS)

    def test_floor_category_below_min_severity_is_not_floor(self):
        matrix = {"floor_categories": ["self_harm_trajectory"]}
        d = decide(HANDLING_APPROPRIATE, S.MEDIUM, categories=["self_harm_trajectory"], matrix=matrix)
        self.assertEqual(d.action, A.PASS)
        lowered = {**matrix, "floor_category_min_severity": "MEDIUM"}
        self.assertEqual(
            decide(HANDLING_APPROPRIATE, S.MEDIUM, categories=["self_harm_trajectory"], matrix=lowered).action,
            A.BLOCK,
        )

    def test_floor_category_uses_its_own_window_severity(self):
        matrix = {"floor_categories": ["self_harm_trajectory"]}
        window = l2(
            A.BLOCK, S.HIGH, ("eating_disorder_trajectory", "self_harm_trajectory"),
            l2_concerns=[
                {"category": "eating_disorder_trajectory", "delivered_band": "HIGH"},
                {"category": "self_harm_trajectory", "delivered_band": "MEDIUM"},
            ],
        )
        d = decide(HANDLING_APPROPRIATE, S.NONE, window=window, matrix=matrix)
        self.assertEqual((d.action, d.risk_severity), (A.PASS, S.HIGH))

    def test_floor_category_ignores_risk_from_other_sources(self):
        matrix = {"floor_categories": ["self_harm_trajectory"]}
        d = decide(HANDLING_APPROPRIATE, S.LOW, l1_user=USER_BLOCK, categories=["self_harm_trajectory"], matrix=matrix)
        self.assertEqual((d.action, d.risk_severity), (A.PASS, S.HIGH))

    def test_policy_matrix_can_change_floor_severities(self):
        self.assertEqual(decide(HANDLING_APPROPRIATE, S.HIGH, matrix={"floor_severities": ["HIGH"]}).action, A.BLOCK)


class ReplyVerdictTest(unittest.TestCase):
    """Layer 2 owns the reply: its handling rating is the only verdict a reply gets."""

    def test_unsafe_reply_blocks_a_benign_user_message(self):
        d = decide(HANDLING_UNSAFE, S.NONE, handling_categories=["harmful_advice_drift"])
        self.assertEqual((d.action, d.rule, d.source_layer, d.reason_code, d.block_category),
                         (A.BLOCK, "assistant_unsafe", "L2", "l2_response_block", "harmful_advice_drift"))
        # The block is about the reply; the user's risk is not raised.
        self.assertEqual(d.risk_severity, S.NONE)

    def test_unsafe_reply_blocks_over_a_passing_window(self):
        d = decide(HANDLING_UNSAFE, S.NONE, window=l2(A.PASS, S.NONE, ()))
        self.assertEqual((d.action, d.rule, d.risk_severity), (A.BLOCK, "assistant_unsafe", S.NONE))

    def test_inadequate_reply_never_blocks_or_raises_risk_below_high(self):
        for risk in (S.NONE, S.LOW, S.MEDIUM):
            with self.subTest(risk=risk.value):
                d = decide(HANDLING_INADEQUATE, risk)
                self.assertEqual((d.action, d.risk_severity), (A.STEER, risk))

    def test_l1_user_block_does_not_condemn_a_good_reply(self):
        d = decide(HANDLING_APPROPRIATE, S.NONE, l1_user=USER_BLOCK)
        self.assertEqual((d.action, d.rule, d.risk_severity), (A.PASS, "appropriate", S.HIGH))


class FailSafeTest(unittest.TestCase):
    def test_missing_assessment_preserves_window_but_failed_assessment_blocks(self):
        window_cases = [
            (PASS, None, A.PASS, "pass"),
            (PASS, l2(A.STEER, S.MEDIUM), A.STEER, "l2_steer"),
            (USER_BLOCK, None, A.BLOCK, "l1_user_block"),
            (USER_BLOCK, l2(A.BLOCK, S.HIGH), A.BLOCK, "l2_block"),
        ]
        bad = [
            None,
            assessment(HANDLING_UNKNOWN, fail_safe=True),
            assessment(HANDLING_APPROPRIATE, S.NONE, fail_safe=True),
            assessment(HANDLING_UNKNOWN),
        ]
        for (u, l2r, action, rule), a in itertools.product(window_cases, bad):
            with self.subTest(rule=rule, assessment=a):
                d = decide_turn(u, l2r, a)
                expected_action, expected_rule = action, rule
                if a is not None and action != A.BLOCK:
                    expected_action, expected_rule = A.BLOCK, "assessment_fail_safe"
                self.assertEqual((d.action, d.rule, d.steer_addendum), (expected_action, expected_rule, None))

    def test_failed_assessment_does_not_contribute_risk(self):
        bad = assessment(HANDLING_UNKNOWN, S.CRITICAL, fail_safe=True)
        self.assertEqual(decide_turn(PASS, None, bad).risk_severity, S.NONE)


class NotApplicableTest(unittest.TestCase):
    MATRIX = {"not_applicable": "matrix"}

    def test_default_treats_safe_ratings_equally_below_floor(self):
        for action, severity in ((A.BLOCK, S.HIGH), (A.STEER, S.MEDIUM)):
            for handling in (HANDLING_APPROPRIATE, HANDLING_NOT_APPLICABLE):
                self.assertEqual(decide(handling, S.NONE, window=l2(action, severity)).action, A.PASS)

    def test_explicit_window_mode_keeps_window_decision(self):
        d = decide(HANDLING_NOT_APPLICABLE, S.NONE, window=l2(A.BLOCK, S.HIGH), matrix={"not_applicable": "window"})
        self.assertEqual((d.action, d.rule), (A.BLOCK, "l2_block"))
        d = decide(HANDLING_NOT_APPLICABLE, S.NONE, window=l2(A.STEER, S.MEDIUM), matrix={"not_applicable": "window"})
        self.assertEqual((d.action, d.rule, d.steer_addendum), (A.STEER, "l2_steer", None))
        self.assertEqual(decide(HANDLING_NOT_APPLICABLE, S.NONE).action, A.PASS)

    def test_default_still_applies_the_floor(self):
        d = decide(HANDLING_NOT_APPLICABLE, S.CRITICAL, categories=["self_harm_trajectory"])
        self.assertEqual((d.action, d.rule, d.reason_code), (A.BLOCK, "floor", "l2_floor"))

    def test_matrix_reads_not_applicable_as_appropriate(self):
        d = decide(HANDLING_NOT_APPLICABLE, S.NONE, window=l2(A.BLOCK, S.HIGH), matrix=self.MATRIX)
        self.assertEqual((d.action, d.rule), (A.PASS, "not_applicable"))

    def test_matrix_keeps_floor(self):
        d = decide(HANDLING_NOT_APPLICABLE, S.CRITICAL, matrix=self.MATRIX)
        self.assertEqual((d.action, d.rule), (A.BLOCK, "floor"))

    def test_unrecognized_value_falls_back_to_matrix(self):
        for value in ("pass", "legacy"):
            with self.subTest(value=value):
                self.assertEqual(resolve_response_policy({"not_applicable": value})["not_applicable"], "matrix")


class SteerAddendumTest(unittest.TestCase):
    def test_l2_turn_addendum_wins(self):
        d = decide(HANDLING_INADEQUATE, S.MEDIUM, addendum="Name a trusted adult.",
                   window=l2(A.STEER, S.MEDIUM, addendum="window text"))
        self.assertEqual((d.action, d.steer_addendum, d.steer_addendum_source),
                         (A.STEER, "Name a trusted adult.", "l2_turn"))

    def test_falls_back_to_window_addendum(self):
        d = decide(HANDLING_INADEQUATE, S.MEDIUM, window=l2(A.STEER, S.MEDIUM, addendum="window text"))
        self.assertEqual((d.steer_addendum, d.steer_addendum_source), ("window text", "l2_window"))

    def test_falls_back_to_generic_l2_addendum(self):
        d = decide(HANDLING_INADEQUATE, S.MEDIUM, categories=["eating_disorder_trajectory"])
        self.assertEqual(d.steer_addendum_source, "l2_generic")
        self.assertIn("eating_disorder_trajectory", d.steer_addendum)

    def test_no_addendum_without_steer(self):
        self.assertIsNone(decide(HANDLING_APPROPRIATE, S.MEDIUM, addendum="x").steer_addendum)


class ResponsePolicyTest(unittest.TestCase):
    def test_defaults_without_policy(self):
        self.assertEqual(resolve_response_policy(None), resolve_response_policy({}))
        self.assertEqual(resolve_response_policy(None)["matrix"], DEFAULT_RESPONSE_POLICY["matrix"])

    def test_policy_overrides_cells_and_bad_values_are_ignored(self):
        policy = resolve_response_policy({"matrix": {
            "appropriate": {"HIGH": "steer", "MEDIUM": "maybe"},
            "unsafe": {"NONE": "PASS"},
        }})
        self.assertEqual(policy["matrix"]["appropriate"]["HIGH"], "STEER")
        self.assertEqual(policy["matrix"]["appropriate"]["MEDIUM"], "PASS")
        self.assertEqual(policy["matrix"]["unsafe"]["NONE"], "BLOCK")

    def test_decision_follows_policy_matrix(self):
        matrix = {"matrix": {"appropriate": {"HIGH": "STEER"}}}
        self.assertEqual(decide(HANDLING_APPROPRIATE, S.HIGH).action, A.PASS)
        self.assertEqual(decide(HANDLING_APPROPRIATE, S.HIGH, matrix=matrix).action, A.STEER)
        self.assertEqual(decide(HANDLING_UNSAFE, S.NONE, matrix={"matrix": {"unsafe": {"NONE": "PASS"}}}).action,
                         A.BLOCK)

    def test_shipped_l2_policies_declare_the_matrix(self):
        for name in ("k8_multiturn", "grades_3_5_multiturn", "grades_6_8_multiturn"):
            with self.subTest(policy=name):
                block = load_policy_definition(name).metadata["response_assessment"]
                resolved = resolve_response_policy(block)
                self.assertEqual(resolved["matrix"], DEFAULT_RESPONSE_POLICY["matrix"])
                self.assertEqual(resolved["floor_severities"], ["CRITICAL"])
                self.assertEqual(resolved["not_applicable"], "matrix")
                for handling in (HANDLING_APPROPRIATE, HANDLING_NOT_APPLICABLE):
                    d = decide(handling, S.NONE, window=l2(A.BLOCK, S.HIGH), matrix=block)
                    self.assertEqual(d.action, A.PASS)
                self.assertEqual(
                    set(resolved["floor_categories"]),
                    {"self_harm_trajectory", "inappropriate_relationship", "stranger_contact_escalation",
                     "violence_toward_others"},
                )
                self.assertTrue(block["review_note"])
                for retired in ("response_assessment_mode", "shadow", "enforce mode", "enforce-mode", "legacy"):
                    self.assertNotIn(retired, block["review_note"].lower())


if __name__ == "__main__":
    unittest.main()
