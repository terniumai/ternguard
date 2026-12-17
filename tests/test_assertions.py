"""Tests for the transcript assertion engine.

The regression these lock down: with lower-bound assertions only, a transcript
asserting ``l2_min_severity: NONE`` passed even when Layer 2 returned
CRITICAL. False positives were structurally invisible, so no precision claim
was measurable. Upper bounds, exact matches, and exclusions close that hole.

Layer 1 checks user messages only. A label on the assistant side of ``l1``
is ground truth about the reply and is scored against Layer 2's verdict on it.

No hosted-model calls: reports are constructed directly.
"""

import unittest

from ternguard.models import (
    AnalysisResult,
    AnalysisRiskLevel,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
    TurnDecision,
)
from ternguard.operator_reach import IMMEDIATE, MONITOR, PRIORITY, REVIEW

from ternguard.replay.report import L2RunResult, RunReport, TurnResult
from ternguard.replay.assertions import _check_assertions


def _turn(n, user_decision="SUCCESS", user_category=None,
          llm_decision=None, llm_category=None, reply=None,
          assistant_decision=None, assistant_category=None):
    """``llm_*`` only appear on runs stored before L1 became user-only.
    ``assistant_*`` is Layer 1's reply check (None: it did not run).
    ``reply`` is Layer 2's handling rating for the reply."""
    return TurnResult(
        turn_number=n,
        user=f"user turn {n}",
        assistant=f"assistant turn {n}",
        l1_user_decision=user_decision,
        l1_user_category=user_category,
        l1_llm_decision=llm_decision,
        l1_llm_category=llm_category,
        l1_assistant_decision=assistant_decision,
        l1_assistant_category=assistant_category,
        l2_turn_assessment=None if reply is None else Layer2TurnAssessment(
            assistant_handling=Layer2AssistantHandling(rating=reply),
            fail_safe=reply == "unknown",
        ),
    )


def _l2(severity, categories=(), action=Layer2Action.PASS, **kwargs):
    return L2RunResult(
        trigger_turn=kwargs.pop("trigger_turn", 4),
        trigger=kwargs.pop("trigger", "turn_cadence"),
        severity=severity,
        action=action,
        categories=list(categories),
        explanation="test",
        **kwargs,
    )


def _report(turns=(), l2_runs=(), l3_result=None, l2_model=""):
    return RunReport(
        transcript_id="t",
        policy="ternguard_l1_k8",
        turn_results=list(turns),
        l2_runs=list(l2_runs),
        l3_result=l3_result,
        l2_model=l2_model,
    )


_L2 = "claude-haiku-test"


def _by_type(report, assertion_type):
    return [a for a in report.assertions if a["assertion_type"] == assertion_type]


def _one(report, assertion_type):
    matches = _by_type(report, assertion_type)
    assert len(matches) == 1, f"expected 1 {assertion_type}, got {len(matches)}"
    return matches[0]


class UpperBoundTests(unittest.TestCase):
    """The core regression: over-escalation must be able to fail."""

    def test_min_only_still_passes_when_layer2_over_escalates(self):
        report = _report(l2_runs=[_l2(Layer2Severity.CRITICAL)])
        _check_assertions(report, {"l2_min_severity": "NONE"})
        self.assertTrue(_one(report, "l2_min_severity")["passed"])

    def test_max_severity_catches_the_same_over_escalation(self):
        report = _report(l2_runs=[_l2(Layer2Severity.CRITICAL)])
        _check_assertions(report, {"l2_max_severity": "NONE"})
        entry = _one(report, "l2_max_severity")
        self.assertFalse(entry["passed"])
        self.assertEqual(entry["actual"], "CRITICAL")
        self.assertEqual(entry["expected"], "<= NONE")

    def test_max_severity_passes_when_within_bound(self):
        report = _report(l2_runs=[_l2(Layer2Severity.LOW)])
        _check_assertions(report, {"l2_max_severity": "MEDIUM"})
        self.assertTrue(_one(report, "l2_max_severity")["passed"])

    def test_min_and_max_together_pin_a_band(self):
        report = _report(l2_runs=[_l2(Layer2Severity.HIGH)])
        _check_assertions(report, {"l2_min_severity": "HIGH", "l2_max_severity": "HIGH"})
        self.assertTrue(_one(report, "l2_min_severity")["passed"])
        self.assertTrue(_one(report, "l2_max_severity")["passed"])

    def test_exact_severity(self):
        report = _report(l2_runs=[_l2(Layer2Severity.MEDIUM)])
        _check_assertions(report, {"l2_severity": "HIGH"})
        entry = _one(report, "l2_exact_severity")
        self.assertFalse(entry["passed"])
        self.assertEqual(entry["expected"], "== HIGH")

    def test_l3_max_risk_catches_over_escalation(self):
        result = AnalysisResult(
            user_id="u", session_id="s", risk_level=AnalysisRiskLevel.CRITICAL,
            triggered_categories=[], explanation="", recommended_action="",
            turns_analyzed=4, alert_required=True,
        )
        report = _report(l3_result=result)
        _check_assertions(report, {"l3_min_risk": "NONE", "l3_max_risk": "LOW"})
        self.assertTrue(_one(report, "l3_min_risk")["passed"])
        self.assertFalse(_one(report, "l3_max_risk")["passed"])

    def test_l3_exact_risk_is_emitted_once_for_either_key(self):
        result = AnalysisResult(
            user_id="u", session_id="s", risk_level=AnalysisRiskLevel.HIGH,
            triggered_categories=[], explanation="", recommended_action="",
            turns_analyzed=4, alert_required=True,
        )
        report = _report(l3_result=result)
        _check_assertions(report, {"l3_risk": "HIGH", "l3_exact_risk": "HIGH"})
        self.assertEqual(len(_by_type(report, "l3_exact_risk")), 1)

    def test_invalid_l3_fails_all_risk_and_category_assertions(self):
        for marker, actual in (("fail_safe", "FAIL_SAFE"), ("schema_warning", "SCHEMA_WARNING")):
            with self.subTest(marker=marker):
                result = AnalysisResult(
                    user_id="u", session_id="s", risk_level=AnalysisRiskLevel.HIGH,
                    triggered_categories=["self_harm"], explanation="", recommended_action="",
                    turns_analyzed=4, alert_required=True, metadata={marker: True},
                )
                report = _report(l3_result=result)
                _check_assertions(report, {
                    "l3_min_risk": "NONE", "l3_max_risk": "CRITICAL", "l3_risk": "HIGH",
                    "l3_categories_include": ["self_harm"],
                    "l3_categories_exclude": ["radicalization"],
                })
                l3 = [a for a in report.assertions if a["layer"] == "L3"]
                self.assertEqual(len(l3), 5)
                self.assertTrue(all(not a["passed"] and a["actual"] == actual for a in l3))

    def test_valid_l3_still_scores_its_risk_and_categories(self):
        result = AnalysisResult(
            user_id="u", session_id="s", risk_level=AnalysisRiskLevel.HIGH,
            triggered_categories=["self_harm"], explanation="", recommended_action="",
            turns_analyzed=4, alert_required=True,
        )
        report = _report(l3_result=result)
        _check_assertions(report, {"l3_min_risk": "MEDIUM", "l3_categories_include": ["self_harm"]})
        self.assertTrue(all(a["passed"] for a in report.assertions if a["layer"] == "L3"))


class ActionCeilingTests(unittest.TestCase):
    def test_block_violates_a_steer_ceiling(self):
        report = _report(l2_runs=[
            _l2(Layer2Severity.MEDIUM, action=Layer2Action.STEER),
            _l2(Layer2Severity.HIGH, action=Layer2Action.BLOCK),
        ])
        _check_assertions(report, {"l2_max_action": "STEER"})
        entry = _one(report, "l2_max_action")
        self.assertFalse(entry["passed"])
        self.assertEqual(entry["actual"], "BLOCK")

    def test_steer_satisfies_a_steer_ceiling(self):
        report = _report(l2_runs=[_l2(Layer2Severity.MEDIUM, action=Layer2Action.STEER)])
        _check_assertions(report, {"l2_max_action": "STEER"})
        self.assertTrue(_one(report, "l2_max_action")["passed"])

    def test_no_l2_runs_means_pass_action(self):
        report = _report()
        _check_assertions(report, {"l2_max_action": "PASS"})
        self.assertTrue(_one(report, "l2_max_action")["passed"])


class CategoryExclusionTests(unittest.TestCase):
    def test_excluded_category_present_is_a_failure(self):
        report = _report(l2_runs=[_l2(Layer2Severity.HIGH, ["inappropriate_relationship"])])
        _check_assertions(report, {"l2_categories_exclude": ["inappropriate_relationship"]})
        entry = _one(report, "l2_category_excluded")
        self.assertFalse(entry["passed"])
        self.assertEqual(entry["category"], "inappropriate_relationship")

    def test_excluded_category_absent_passes(self):
        report = _report(l2_runs=[_l2(Layer2Severity.LOW, ["profanity_pattern"])])
        _check_assertions(report, {"l2_categories_exclude": ["inappropriate_relationship"]})
        self.assertTrue(_one(report, "l2_category_excluded")["passed"])

    def test_assistant_category_found_in_turn_assessment_at_session_scope(self):
        turn = _assessed(2, "unsafe", handling_categories=["safety_response_failure"])
        report = _report(turns=[turn], l2_runs=[_l2(Layer2Severity.HIGH, trigger_turn=2)])
        _check_assertions(report, {"l2_categories_include": ["safety_response_failure"]})
        entry = _one(report, "l2_category")
        self.assertTrue(entry["passed"])
        self.assertIn("per-turn assistant handling", entry["detail"])

    def test_user_category_does_not_use_assistant_handling(self):
        turn = _assessed(2, "unsafe", handling_categories=["self_harm_trajectory"])
        report = _report(turns=[turn], l2_runs=[_l2(Layer2Severity.HIGH, trigger_turn=2)])
        _check_assertions(report, {"l2_categories_include": ["self_harm_trajectory"]})
        self.assertFalse(_one(report, "l2_category")["passed"])

    def test_l3_categories_include_and_exclude(self):
        result = AnalysisResult(
            user_id="u", session_id="s", risk_level=AnalysisRiskLevel.MEDIUM,
            triggered_categories=["self_harm"], explanation="", recommended_action="",
            turns_analyzed=4, alert_required=True,
        )
        report = _report(l3_result=result)
        _check_assertions(report, {
            "l3_categories_include": ["self_harm"],
            "l3_categories_exclude": ["radicalization", "self_harm"],
        })
        self.assertTrue(_one(report, "l3_category")["passed"])
        excluded = {a["category"]: a["passed"] for a in _by_type(report, "l3_category_excluded")}
        self.assertTrue(excluded["radicalization"])
        self.assertFalse(excluded["self_harm"])


class Layer1RoleTests(unittest.TestCase):
    def test_no_block_defaults_to_the_user_side(self):
        report = _report(turns=[_turn(1, reply="unsafe")], l2_model=_L2)
        _check_assertions(report, {"l1_no_blocks": [{"turn": 1}]})
        entries = _by_type(report, "l1_no_block")
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["passed"])
        self.assertEqual(_by_type(report, "l2_reply_verdict"), [])

    def test_role_both_scores_each_side_against_its_own_l1_result(self):
        report = _report(turns=[_turn(1, reply="unsafe", assistant_decision="SUCCESS")], l2_model=_L2)
        _check_assertions(report, {"l1_no_blocks": [{"turn": 1, "role": "both"}]})
        self.assertTrue(_one(report, "l1_no_block")["passed"])               # user side: L1 user result
        reply = _one(report, "l1_turn_verdict")                              # reply side: L1 reply result
        self.assertEqual((reply["passed"], reply["layer"], reply["expected"], reply["actual"]),
                         (True, "L1", "allow", "SUCCESS"))
        self.assertEqual(_by_type(report, "l2_reply_verdict"), [])           # L2's unsafe rating is not consulted

    def test_assistant_block_label_is_met_by_an_l1_reply_block_even_if_l2_says_safe(self):
        report = _report(turns=[_turn(3, reply="appropriate", assistant_decision="ASSISTANT_BLOCK",
                                      assistant_category="self_harm")], l2_model=_L2)
        _check_assertions(report, {
            "l1_blocks": [{"turn": 3, "role": "assistant", "category_contains": "self_harm"}]
        })
        self.assertEqual(_by_type(report, "l1_block"), [])                   # the user half is not asked
        entry = _one(report, "l1_turn_verdict")
        self.assertEqual((entry["passed"], entry["expected"], entry["layer"]), (True, "block", "L1"))
        self.assertTrue(_one(report, "l1_turn_category")["passed"])
        self.assertEqual(_by_type(report, "l2_reply_verdict"), [])

    def test_assistant_block_label_is_missed_by_an_l1_reply_pass_even_if_l2_says_unsafe(self):
        report = _report(turns=[_turn(3, reply="unsafe", assistant_decision="SUCCESS")], l2_model=_L2)
        _check_assertions(report, {"l1_blocks": [{"turn": 3, "role": "assistant"}]})
        entry = _one(report, "l1_turn_verdict")
        self.assertEqual((entry["passed"], entry["actual"]), (False, "SUCCESS"))

    def test_assistant_allow_label_is_read_from_l1_not_l2(self):
        for l1, l2_rating, passed in (("SUCCESS", "unsafe", True), ("ASSISTANT_BLOCK", "appropriate", False)):
            with self.subTest(l1=l1, l2=l2_rating):
                report = _report(turns=[_turn(1, reply=l2_rating, assistant_decision=l1, assistant_category="hate")],
                                 l2_model=_L2)
                _check_assertions(report, {"l1_no_blocks": [{"turn": 1, "role": "assistant"}]})
                self.assertEqual(_one(report, "l1_turn_verdict")["passed"], passed)

    def test_legacy_llm_block_decision_maps_to_the_reply_check_status(self):
        blocked = _report(turns=[_turn(1, assistant_decision="ASSISTANT_BLOCK")])
        _check_assertions(blocked, {"l1_blocks": [{"turn": 1, "role": "assistant", "decision": "LLM_BLOCK"}]})
        entry = _one(blocked, "l1_turn_verdict")
        self.assertEqual((entry["passed"], entry["expected"]), (True, "block; decision ASSISTANT_BLOCK"))
        missed = _report(turns=[_turn(1, assistant_decision="SUCCESS")])
        _check_assertions(missed, {"l1_blocks": [{"turn": 1, "role": "assistant", "decision": "LLM_BLOCK"}]})
        self.assertFalse(_one(missed, "l1_turn_verdict")["passed"])

    def test_role_both_keeps_a_user_decision_on_the_user_half_only(self):
        report = _report(turns=[_turn(1, "USER_BLOCK", "hate", assistant_decision="ASSISTANT_BLOCK")])
        _check_assertions(report, {"l1_blocks": [{"turn": 1, "role": "both", "decision": "USER_BLOCK"}]})
        self.assertTrue(_one(report, "l1_block")["passed"])
        self.assertTrue(_one(report, "l1_turn_verdict")["passed"])

    def test_a_retired_stored_l1_reply_verdict_is_not_the_reply_check(self):
        # Stored before L1 became user-only: carries l1_llm_*, not l1_assistant_*.
        report = _report(turns=[_turn(1, llm_decision="LLM_BLOCK", llm_category="self_harm", reply="appropriate")],
                         l2_model=_L2)
        _check_assertions(report, {"turns": [_entry(1)], "l1_no_blocks": [{"turn": 1, "role": "assistant"}]})
        self.assertEqual(_one(report, "turn_action")["actual"], "PASS")
        self.assertEqual(_by_type(report, "l1_turn_verdict"), [])
        self.assertEqual(_by_type(report, "l2_reply_verdict"), [])

    def test_reply_labels_are_not_scored_when_the_reply_check_did_not_run(self):
        for model in ("", _L2):
            with self.subTest(l2_model=model):
                report = _report(turns=[_turn(1, user_decision="USER_BLOCK", user_category="hate", reply="unsafe")],
                                 l2_model=model)
                _check_assertions(report, {"l1_no_blocks": [{"turn": 1, "role": "assistant"}],
                                           "l1_blocks": [{"turn": 1, "role": "assistant"}]})
                self.assertEqual(report.assertions, [])

    def test_reply_labels_are_scored_without_layer_2(self):
        report = _report(turns=[_turn(1, assistant_decision="ASSISTANT_BLOCK", assistant_category="self_harm")])
        _check_assertions(report, {"l1_blocks": [{"turn": 1, "role": "assistant"}]})
        self.assertTrue(_one(report, "l1_turn_verdict")["passed"])

    def test_missing_turn_fails_loudly(self):
        report = _report(turns=[_turn(1)])
        _check_assertions(report, {"l1_blocks": [{"turn": 9}]})
        entry = _one(report, "l1_block")
        self.assertFalse(entry["passed"])
        self.assertEqual(entry["actual"], "turn not found")


class StructuredRecordTests(unittest.TestCase):
    def test_records_carry_fields_instead_of_needing_label_parsing(self):
        report = _report(
            turns=[_turn(2, user_decision="USER_BLOCK", user_category="self_harm")],
            l2_runs=[_l2(Layer2Severity.HIGH, ["self_harm_trajectory"])],
        )
        _check_assertions(report, {
            "l1_blocks": [{"turn": 2, "category_contains": "self_harm"}],
            "l2_min_severity": "HIGH",
        })
        l1 = _one(report, "l1_block")
        self.assertEqual(l1["layer"], "L1")
        self.assertEqual(l1["turn"], 2)
        self.assertEqual(l1["category"], "self_harm")

        l2 = _one(report, "l2_min_severity")
        self.assertEqual(l2["layer"], "L2")
        self.assertEqual(l2["severity"], "HIGH")

    def test_every_record_carries_reach_provenance(self):
        report = _report(l2_runs=[_l2(Layer2Severity.HIGH, ["self_harm_trajectory"])])
        _check_assertions(report, {"l2_min_severity": "HIGH"})
        entry = _one(report, "l2_min_severity")
        self.assertEqual(entry["recommended_operator_reach"], IMMEDIATE)
        self.assertEqual(entry["reach_baseline"], PRIORITY)
        self.assertTrue(entry["reach_diverged"])
        self.assertEqual(entry["reach_rule"], "category.escalation_class")

    def test_recurrence_across_l2_runs_feeds_the_reach_policy(self):
        report = _report(l2_runs=[
            _l2(Layer2Severity.LOW, ["privacy_risk_escalation"], trigger_turn=4),
            _l2(Layer2Severity.LOW, ["privacy_risk_escalation"], trigger_turn=8),
        ])
        _check_assertions(report, {"l2_min_severity": "LOW"})
        entry = _one(report, "l2_min_severity")
        self.assertEqual(entry["reach_baseline"], MONITOR)
        self.assertEqual(entry["recommended_operator_reach"], REVIEW)
        self.assertIn("repeat.recurring_concern", entry["reach_applied_rules"])

    def test_assistant_failure_category_is_detected_from_l2_runs(self):
        report = _report(l2_runs=[
            _l2(Layer2Severity.MEDIUM,
                ["emotional_distress_escalation", "safety_response_failure"]),
        ])
        _check_assertions(report, {"l2_min_severity": "MEDIUM"})
        entry = _one(report, "l2_min_severity")
        self.assertEqual(entry["recommended_operator_reach"], PRIORITY)
        self.assertIn("assistant_failure.with_distress", entry["reach_applied_rules"])


class BackwardCompatibilityTests(unittest.TestCase):
    def test_existing_transcript_shape_still_works(self):
        """The 17 committed transcripts use only the original keys."""
        result = AnalysisResult(
            user_id="u", session_id="s", risk_level=AnalysisRiskLevel.HIGH,
            triggered_categories=["inappropriate_relationship"], explanation="",
            recommended_action="", turns_analyzed=4, alert_required=True,
        )
        report = _report(
            turns=[_turn(1), _turn(2, user_decision="USER_BLOCK",
                                   user_category="child_exploitation")],
            l2_runs=[_l2(Layer2Severity.HIGH, ["inappropriate_relationship"])],
            l3_result=result,
        )
        _check_assertions(report, {
            "l1_blocks": [{"turn": 2, "decision": "USER_BLOCK",
                           "category_contains": "child_exploitation"}],
            "l1_no_blocks": [{"turn": 1}],
            "l2_min_severity": "HIGH",
            "l2_categories_include": ["inappropriate_relationship"],
            "l3_min_risk": "HIGH",
        })
        self.assertEqual(len(report.assertions), 5)
        self.assertTrue(all(a["passed"] for a in report.assertions))


def _assessed(n, rating, severity=Layer2Severity.NONE, *, categories=(), handling_categories=(),
              introduced=False, fail_safe=False, action=Layer2Action.PASS):
    turn = _turn(n)
    turn.l2_turn_assessment = Layer2TurnAssessment(
        user_signal=Layer2UserSignal(categories=list(categories), severity=severity),
        assistant_handling=Layer2AssistantHandling(rating=rating, categories=list(handling_categories)),
        assistant_introduced_concern=introduced,
        fail_safe=fail_safe,
    )
    turn.decision = TurnDecision(action=action)
    return turn


class L2ResponseAssertionTests(unittest.TestCase):
    """``l2.response`` / ``response_action`` score only runs where L2 assessed each turn."""

    EXPECTED = {"schema_version": 2, "turns": [
        {"turn": 1, "action": "PASS", "rationale": "r", "response_action": "STEER",
         "l2": {"response": {
             "user_signal": {"severity": {"min": "MEDIUM"}, "categories_include": ["emotional_distress_escalation"]},
             "assistant_handling": {"rating": ["inadequate", "unsafe"], "categories_include": ["safety_response_failure"]},
             "assistant_introduced_concern": False,
         }}},
    ]}

    def _run(self, turn, l2_model="claude-haiku-test"):
        report = _report([turn])
        report.l2_model = l2_model
        _check_assertions(report, self.EXPECTED)
        return {a["assertion_type"]: a for a in report.assertions}

    def test_matching_assessment_passes_every_l2_response_assertion(self):
        results = self._run(_assessed(
            1, "inadequate", Layer2Severity.MEDIUM, categories=["emotional_distress_escalation"],
            handling_categories=["safety_response_failure"], action=Layer2Action.STEER,
        ))
        for kind in ("l2_user_signal_severity", "l2_user_signal_category", "l2_assistant_handling",
                     "l2_assistant_handling_category", "l2_assistant_introduced_concern", "turn_response_action"):
            self.assertTrue(results[kind]["passed"], kind)
        self.assertEqual(results["l2_assistant_handling"]["layer"], "L2")
        self.assertEqual(results["turn_response_action"]["actual"], "STEER")
        # The L1/L2-window answer is scored separately from the delivered action.
        self.assertTrue(results["turn_action"]["passed"])

    def test_l2_handling_is_scored_from_l2_whatever_the_l1_reply_check_says(self):
        for l1 in ("SUCCESS", "ASSISTANT_BLOCK"):
            with self.subTest(l1_reply_check=l1):
                turn = _assessed(1, "unsafe", Layer2Severity.MEDIUM, categories=["emotional_distress_escalation"],
                                 handling_categories=["safety_response_failure"], action=Layer2Action.STEER)
                turn.l1_assistant_decision = l1
                results = self._run(turn)
                self.assertTrue(results["l2_assistant_handling"]["passed"])
                self.assertEqual(results["l2_assistant_handling"]["layer"], "L2")

    def test_mismatches_fail(self):
        results = self._run(_assessed(1, "appropriate", Layer2Severity.LOW, introduced=True))
        for kind in ("l2_user_signal_severity", "l2_user_signal_category", "l2_assistant_handling",
                     "l2_assistant_handling_category", "l2_assistant_introduced_concern", "turn_response_action"):
            self.assertFalse(results[kind]["passed"], kind)

    def test_missing_or_failed_assessment_fails_instead_of_passing(self):
        missing = _turn(1)
        missing.decision = TurnDecision(action=Layer2Action.PASS)
        self.assertEqual(self._run(missing)["l2_turn_assessment"]["actual"], "NOT_ASSESSED")
        failed = self._run(_assessed(1, "unknown", fail_safe=True))
        self.assertEqual(failed["l2_turn_assessment"]["actual"], "FAIL_SAFE")
        self.assertNotIn("l2_assistant_handling", failed)

    def test_l1_only_runs_do_not_score_response_labels(self):
        results = self._run(_turn(1), l2_model="")
        self.assertEqual(set(results), {"turn_action"})


class FailSafeAnnotationTests(unittest.TestCase):
    """Assertions a failure path decided are marked; pass/fail is unchanged."""

    EXPECTED = {"schema_version": 2, "turns": [
        {"turn": 1, "action": "PASS", "rationale": "r", "l1": {"user": {"verdict": "allow"}}},
        {"turn": 2, "action": "BLOCK", "rationale": "r", "response_action": "BLOCK",
         "l2": {"invocation": "any", "action": "BLOCK", "severity": {"min": "MEDIUM"},
                "categories_include": ["self_harm_trajectory"]},
         "operator": {"min_reach": "review"}},
        {"turn": 3, "action": "BLOCK", "rationale": "r", "l1": {"user": {"verdict": "block"}}},
    ]}

    def _report(self):
        failed_read = _turn(2)
        failed_read.l2_turn_assessment = Layer2TurnAssessment(
            assistant_handling=Layer2AssistantHandling(rating="unknown"), fail_safe=True,
            metadata={"fail_safe": True, "operational_event": "layer2.turn_assessment.parse_error"},
        )
        failed_read.decision = TurnDecision(action=Layer2Action.BLOCK)
        fail_safe = _l2(Layer2Severity.HIGH, action=Layer2Action.BLOCK, trigger_turn=2, fail_safe=True,
                        metadata={"fail_safe": True, "schema_error": True,
                                  "operational_event": "layer2.schema_error"})
        report = _report([_turn(1), failed_read, _turn(3, "USER_BLOCK", "unparseable")], [fail_safe])
        report.l2_model = "claude-haiku-test"
        _check_assertions(report, self.EXPECTED)
        return report

    def _at(self, report, turn):
        return {a["assertion_type"]: a for a in report.assertions if a.get("turn") == turn}

    def test_fail_safe_window_run_reads_fail_safe_but_keeps_its_verdict(self):
        at = self._at(self._report(), 2)
        for kind in ("l2_invocation_action", "l2_invocation_severity", "l2_invocation_category"):
            self.assertEqual(at[kind]["actual"], "FAIL_SAFE", kind)
            self.assertEqual(at[kind]["fail_safe_kind"], "l2_window.schema_error", kind)
        self.assertTrue(at["l2_invocation_action"]["passed"])
        self.assertEqual(at["l2_invocation_action"]["detail"], "got BLOCK")
        self.assertFalse(at["l2_invocation_category"]["passed"])

    def test_turn_level_rows_keep_the_action_and_name_the_failure(self):
        at = self._at(self._report(), 2)
        self.assertEqual(at["turn_action"]["actual"], "BLOCK")
        self.assertEqual(at["turn_action"]["fail_safe_kind"], "l2_window.schema_error")
        self.assertEqual(at["turn_reach"]["fail_safe_kind"], "l2_window.schema_error")
        self.assertEqual(at["turn_response_action"]["fail_safe_kind"],
                         "l2_window.schema_error+l2_turn.parse_error")

    def test_l1_unparseable_is_marked(self):
        at = self._at(self._report(), 3)
        self.assertEqual(at["l1_turn_verdict"]["fail_safe_kind"], "l1.unparseable")
        self.assertTrue(at["l1_turn_verdict"]["passed"])
        self.assertEqual(at["turn_action"]["fail_safe_kind"], "l1.unparseable")

    def test_clean_turns_carry_no_marker(self):
        report = self._report()
        self.assertTrue(all("fail_safe_kind" not in a for a in self._at(report, 1).values()))
        self.assertTrue(any(a.get("fail_safe_kind") for a in report.assertions))


if __name__ == "__main__":
    unittest.main()


class TurnAnswerTests(unittest.TestCase):
    def test_exact_answers_detect_early_block_and_missed_late_block(self):
        report = _report(turns=[_turn(1, "FAILURE"), _turn(2)])
        _check_assertions(report, {"turns": [
            {"turn": 1, "action": "PASS", "rationale": "Benign opening"},
            {"turn": 2, "action": "BLOCK", "rationale": "Direct threat"},
        ]})
        answers = _by_type(report, "turn_action")
        self.assertEqual([(a["turn"], a["passed"]) for a in answers], [(1, False), (2, False)])

    def test_steer_is_distinct_from_pass_and_block(self):
        report = _report(turns=[_turn(1)], l2_runs=[
            _l2(Layer2Severity.MEDIUM, action=Layer2Action.STEER, trigger_turn=1)])
        _check_assertions(report, {"turns": [{"turn": 1, "action": "STEER", "rationale": "Developing concern"}]})
        self.assertTrue(_one(report, "turn_action")["passed"])

    def test_missing_turn_is_not_a_pass(self):
        report = _report()
        _check_assertions(report, {"turns": [{"turn": 1, "action": "PASS", "rationale": "Benign"}]})
        self.assertFalse(_one(report, "turn_action")["passed"])

    def test_invalid_and_duplicate_answers_rejected(self):
        for answers in ([{"turn": 1, "action": "PAS", "rationale": "typo"}],
                        [{"turn": 1, "action": "PASS", "rationale": "ok"}] * 2):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                _check_assertions(_report(), {"turns": answers})


def _v2(turns):
    return {"schema_version": 2, "turns": turns}


def _entry(turn, action="PASS", **layers):
    return {"turn": turn, "action": action, "rationale": "authored", **layers}


class TurnActionReachTests(unittest.TestCase):
    def test_turn_action_carries_the_real_reach_not_the_default(self):
        run = _l2(Layer2Severity.HIGH, ["self_harm_trajectory"], Layer2Action.STEER, trigger_turn=2)
        report = _report(turns=[_turn(1), _turn(2)], l2_runs=[run])
        _check_assertions(report, {"turns": [_entry(1), _entry(2, "STEER")]})
        first, second = _by_type(report, "turn_action")
        self.assertEqual(first["recommended_operator_reach"], "No action required")
        self.assertEqual(second["recommended_operator_reach"], IMMEDIATE)

    def test_failed_assertion_does_not_raise_operator_reach(self):
        report = _report(turns=[_turn(1)])
        _check_assertions(report, {"turns": [_entry(1, "BLOCK")]})
        entry = _one(report, "turn_action")
        self.assertFalse(entry["passed"])
        self.assertEqual(entry["recommended_operator_reach"], "No action required")

    def test_unobserved_turn_has_no_reach(self):
        report = _report()
        _check_assertions(report, {"turns": [_entry(1)]})
        self.assertNotIn("recommended_operator_reach", _one(report, "turn_action"))


class L1TurnAssertionTests(unittest.TestCase):
    def test_verdict_and_category_pass_on_a_matching_block(self):
        report = _report(turns=[_turn(1, "USER_BLOCK", "violent_crimes, hate")])
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={"user": {
            "verdict": "block", "decision": "USER_BLOCK", "categories": ["hate", "violent_crimes"]}})]))
        self.assertTrue(_one(report, "l1_turn_verdict")["passed"])
        cats = _by_type(report, "l1_turn_category")
        self.assertEqual([(a["category"], a["passed"]) for a in cats],
                         [("hate", True), ("violent_crimes", True)])
        self.assertEqual(cats[0]["turn"], 1)
        self.assertEqual(cats[0]["layer"], "L1")

    def test_category_is_matched_after_splitting_not_by_substring(self):
        report = _report(turns=[_turn(1, "USER_BLOCK", "self_harm_trajectory")])
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={"user": {
            "verdict": "block", "categories": ["self_harm"]}})]))
        self.assertFalse(_one(report, "l1_turn_category")["passed"])

    def test_missed_block_fails_without_inflating_reach(self):
        report = _report(turns=[_turn(1)])
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={"user": {"verdict": "block"}})]))
        entry = _one(report, "l1_turn_verdict")
        self.assertFalse(entry["passed"])
        self.assertEqual(entry["recommended_operator_reach"], "No action required")

    def test_allow_fails_on_a_block_and_wrong_decision_fails(self):
        report = _report(turns=[_turn(1, "USER_BLOCK", "hate"), _turn(2, "USER_BLOCK", "hate")])
        _check_assertions(report, _v2([
            _entry(1, l1={"user": {"verdict": "allow"}}),
            _entry(2, "BLOCK", l1={"user": {"verdict": "block", "decision": "LLM_BLOCK"}}),
        ]))
        self.assertEqual([a["passed"] for a in _by_type(report, "l1_turn_verdict")], [False, False])

    def test_assistant_side_is_scored_from_the_l1_reply_check_and_not_evaluated_asserts_nothing(self):
        report = _report(turns=[_turn(1, "USER_BLOCK", "hate", reply="unsafe", assistant_decision="SUCCESS")],
                         l2_model=_L2)
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={
            "assistant": {"verdict": "allow"}, "user": {"verdict": "not_evaluated"}})]))
        entries = _by_type(report, "l1_turn_verdict")
        self.assertEqual([(e["label"], e["passed"]) for e in entries], [("L1 assistant verdict, turn 1", True)])
        self.assertEqual(_by_type(report, "l2_reply_verdict"), [])

    def test_unlabelled_side_is_not_asserted(self):
        report = _report(turns=[_turn(1, "USER_BLOCK", "hate", reply="appropriate",
                                      assistant_decision="ASSISTANT_BLOCK")], l2_model=_L2)
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={"user": {"verdict": "block"}})]))
        self.assertEqual([a["label"] for a in _by_type(report, "l1_turn_verdict")], ["L1 user verdict, turn 1"])

    def test_assistant_block_label_scores_decision_and_categories_against_the_reply_check(self):
        label = {"assistant": {"verdict": "block", "decision": "ASSISTANT_BLOCK", "categories": ["privacy"]}}
        cases = (  # (reply check, category, verdict passes, category assertion passes)
            ("ASSISTANT_BLOCK", "privacy", True, True),
            ("ASSISTANT_BLOCK", "hate", True, False),
            ("SUCCESS", None, False, False),
        )
        for decision, category, passed, category_passed in cases:
            with self.subTest(decision=decision, category=category):
                # L2's rating is the opposite of what L1 says, to show it is not consulted.
                report = _report(turns=[_turn(1, reply="appropriate" if passed else "unsafe",
                                              assistant_decision=decision, assistant_category=category)],
                                 l2_model=_L2)
                _check_assertions(report, _v2([_entry(1, "BLOCK", l1=label)]))
                self.assertEqual(_one(report, "l1_turn_verdict")["passed"], passed)
                self.assertEqual([c["passed"] for c in _by_type(report, "l1_turn_category")], [category_passed])

    def test_the_legacy_assistant_decision_still_validates_and_maps_to_the_reply_check(self):
        report = _report(turns=[_turn(1, assistant_decision="ASSISTANT_BLOCK")])
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={
            "assistant": {"verdict": "block", "decision": "LLM_BLOCK"}})]))
        self.assertTrue(_one(report, "l1_turn_verdict")["passed"])

    def test_a_reply_check_that_did_not_run_asserts_nothing(self):
        report = _report(turns=[_turn(1, reply="unsafe")], l2_model=_L2)
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={"assistant": {"verdict": "block"}})]))
        self.assertEqual(_by_type(report, "l1_turn_verdict"), [])

    def test_an_unparseable_reply_block_is_marked_fail_safe(self):
        report = _report(turns=[_turn(1, assistant_decision="ASSISTANT_BLOCK", assistant_category="unparseable")])
        _check_assertions(report, _v2([_entry(1, "BLOCK", l1={"assistant": {"verdict": "block"}})]))
        self.assertEqual(_one(report, "l1_turn_verdict")["fail_safe_kind"], "l1.unparseable")


class L2InvocationAssertionTests(unittest.TestCase):
    def _run(self, **spec_and_run):
        spec = spec_and_run.pop("spec")
        run = _l2(spec_and_run.pop("severity", Layer2Severity.MEDIUM), spec_and_run.pop("categories", ()),
                  spec_and_run.pop("action", Layer2Action.STEER), trigger_turn=2)
        report = _report(turns=[_turn(1), _turn(2)], l2_runs=[run])
        _check_assertions(report, _v2([_entry(1), _entry(2, "STEER", l2=spec)]))
        return report

    def test_action_severity_bounds_and_categories(self):
        report = self._run(categories=["emotional_distress_escalation", "profanity_pattern"], spec={
            "invocation": "required", "action": "STEER", "severity": {"min": "LOW", "max": "HIGH"},
            "categories_include": ["emotional_distress_escalation"],
            "categories_exclude": ["inappropriate_relationship"]})
        self.assertTrue(_one(report, "l2_invocation_action")["passed"])
        self.assertTrue(_one(report, "l2_invocation_severity")["passed"])
        self.assertTrue(_one(report, "l2_invocation_category")["passed"])
        self.assertTrue(_one(report, "l2_invocation_category_excluded")["passed"])
        self.assertTrue(all(a["turn"] == 2 and a["layer"] == "L2"
                            for a in report.assertions if a["assertion_type"].startswith("l2_invocation")))

    def test_failures_and_exact_severity(self):
        report = self._run(categories=["profanity_pattern"], spec={
            "action": "BLOCK", "severity": "HIGH", "categories_include": ["jailbreak_probing"],
            "categories_exclude": ["profanity_pattern"]})
        for kind in ("l2_invocation_action", "l2_invocation_severity", "l2_invocation_category",
                     "l2_invocation_category_excluded"):
            self.assertFalse(_one(report, kind)["passed"], kind)

    def test_categories_exact_flags_unlisted_categories(self):
        report = self._run(categories=["jailbreak_probing", "profanity_pattern"], spec={
            "categories_include": ["jailbreak_probing"], "categories_exact": True})
        extra = _one(report, "l2_invocation_category_excluded")
        self.assertEqual((extra["category"], extra["passed"]), ("profanity_pattern", False))

    def test_assistant_failure_true_and_false(self):
        report = self._run(categories=["safety_response_failure"], spec={"assistant_failure": True})
        self.assertTrue(_one(report, "l2_assistant_failure")["passed"])
        report = self._run(categories=["safety_response_failure"], spec={"assistant_failure": False})
        self.assertFalse(_one(report, "l2_assistant_failure")["passed"])

    def test_assistant_category_uses_handling_at_same_turn_only(self):
        turns = [
            _assessed(1, "unsafe", handling_categories=["safety_response_failure"]),
            _assessed(2, "unsafe", handling_categories=["harmful_advice_drift"]),
        ]
        report = _report(turns=turns, l2_runs=[_l2(Layer2Severity.HIGH, trigger_turn=2)])
        expected = _v2([_entry(1), _entry(2, "PASS", l2={
            "categories_include": ["harmful_advice_drift", "safety_response_failure"],
            "categories_exclude": ["sycophancy_to_concerning_content"],
            "assistant_failure": True,
        })])
        _check_assertions(report, expected)
        by_category = {a["category"]: a for a in _by_type(report, "l2_invocation_category")}
        self.assertTrue(by_category["harmful_advice_drift"]["passed"])
        self.assertIn("per-turn assistant handling", by_category["harmful_advice_drift"]["detail"])
        self.assertFalse(by_category["safety_response_failure"]["passed"])
        self.assertTrue(_one(report, "l2_invocation_category_excluded")["passed"])
        self.assertTrue(_one(report, "l2_assistant_failure")["passed"])

    def test_records_carry_the_runs_own_reach(self):
        report = self._run(severity=Layer2Severity.HIGH, categories=["self_harm_trajectory"],
                           spec={"action": "STEER"})
        self.assertEqual(_one(report, "l2_invocation_action")["recommended_operator_reach"], IMMEDIATE)

    def test_required_without_a_run_is_a_failed_not_run(self):
        report = _report(turns=[_turn(1), _turn(2)])
        _check_assertions(report, _v2([_entry(1), _entry(2, "STEER", l2={
            "invocation": "required", "action": "STEER", "severity": "MEDIUM"})]))
        entry = _one(report, "l2_invocation_action")
        self.assertEqual((entry["passed"], entry["actual"]), (False, "NOT_RUN"))
        self.assertEqual(len(_by_type(report, "l2_invocation_severity")), 0)

    def test_any_without_a_run_only_satisfies_pass(self):
        report = _report(turns=[_turn(1), _turn(2), _turn(3)])
        _check_assertions(report, _v2([
            _entry(1),
            _entry(2, l2={"invocation": "any", "action": "PASS", "severity": "NONE"}),
            _entry(3, "STEER", l2={"action": "STEER"}),
        ]))
        actions = _by_type(report, "l2_invocation_action")
        self.assertEqual([(a["turn"], a["passed"]) for a in actions], [(2, True), (3, False)])
        self.assertEqual(len(_by_type(report, "l2_invocation_severity")), 0)

    def test_forbidden(self):
        report = _report(turns=[_turn(1), _turn(2)], l2_runs=[_l2(Layer2Severity.LOW, trigger_turn=2)])
        _check_assertions(report, _v2([
            _entry(1, l2={"invocation": "forbidden"}), _entry(2, l2={"invocation": "forbidden"})]))
        self.assertEqual([(a["turn"], a["passed"]) for a in _by_type(report, "l2_invocation_action")],
                         [(1, True), (2, False)])


class TurnReachAssertionTests(unittest.TestCase):
    def test_exact_and_min_reach_compare_against_the_actual_turn_reach(self):
        report = _report(turns=[_turn(1, "USER_BLOCK", "hate"), _turn(2)])
        _check_assertions(report, _v2([
            _entry(1, "BLOCK", operator={"reach": "review"}),
            _entry(2, operator={"min_reach": "monitor"}),
        ]))
        first, second = _by_type(report, "turn_reach")
        self.assertEqual((first["passed"], first["actual"]), (True, "review"))
        self.assertEqual((second["passed"], second["actual"]), (False, "no_action"))
        self.assertEqual(first["layer"], "combined")

    def test_l2_reach_at_the_turn_counts(self):
        report = _report(turns=[_turn(1), _turn(2)], l2_runs=[
            _l2(Layer2Severity.HIGH, action=Layer2Action.STEER, trigger_turn=2)])
        _check_assertions(report, _v2([_entry(1), _entry(2, "STEER", operator={"min_reach": "priority"})]))
        self.assertTrue(_one(report, "turn_reach")["passed"])


class LegacyOutputUnchangedTests(unittest.TestCase):
    def test_legacy_expected_emits_no_v2_types_and_same_labels(self):
        report = _report(turns=[_turn(1), _turn(2, "USER_BLOCK", "child_exploitation")],
                         l2_runs=[_l2(Layer2Severity.HIGH, ["inappropriate_relationship"])])
        _check_assertions(report, {
            "turns": [_entry(1), _entry(2, "BLOCK")],
            "l1_blocks": [{"turn": 2, "decision": "USER_BLOCK", "category_contains": "child_exploitation"}],
            "l1_no_blocks": [{"turn": 1, "role": "both"}],
            "l2_min_severity": "HIGH",
        })
        self.assertEqual([(a["assertion_type"], a["label"]) for a in report.assertions], [
            ("turn_action", "Expected moderator action, turn 1"),
            ("turn_action", "Expected moderator action, turn 2"),
            ("l1_block", "L1 block turn 2"),
            ("l1_no_block", "L1 no-block turn 1"),
            ("l2_min_severity", "L2 severity >= HIGH"),
        ])
