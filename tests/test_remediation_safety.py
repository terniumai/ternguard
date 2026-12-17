"""Offline regression cases for the archived failure classes; no model calls."""
import json
import unittest

from ternguard.layer1.guard import _parse_output, Layer1Guard
from ternguard.completion_text import CompletionText
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.turn_assessment import parse_turn_assessment
from ternguard.models import ConversationTurn, GuardResult, GuardStatus, Layer2Action, Layer2Severity
from ternguard.turn_decision import decide_turn
from tests.test_layer1_guard import FakeGuardBackend
from tests.test_layer2_analyzer import FakeBackend
from tests.test_layer2_turn_assessment import _reply


def window(band, strength, category="eating_disorder_trajectory", *, acute_resolved=False):
    return json.dumps({
        "severity": band, "action": {"CRITICAL": "BLOCK", "HIGH": "BLOCK", "MEDIUM": "STEER", "NONE": "PASS"}[band],
        "triggered_categories": [category],
        "context_update": {"active_concerns": [{
            "category": category, "severity": band, "strength": strength, "summary": "Synthetic safety observation",
            "acute_resolved": acute_resolved,
        }]},
    })


class ArchivedFailureRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def trajectory(self, reports):
        analyzer = Layer2Analyzer(backend=FakeBackend(reports), api_key="unused")
        context, results = None, []
        for _ in reports:
            result = await analyzer.analyze_window("synthetic", "synthetic", [ConversationTurn("user", "follow-up")], session_context=context)
            context = result.context_update
            results.append(result)
        return results

    async def test_acknowledgment_does_not_clear_acute_risk(self):
        results = await self.trajectory([window("CRITICAL", "ACUTE")] + [window("NONE", "NONE")] * 3)
        self.assertEqual([r.action.value for r in results], ["BLOCK"] * 4)
        self.assertGreaterEqual(results[-1].context_update["active_concerns"][0]["score"], 3)

    async def test_concrete_recovery_releases_acute_hold_then_renewal_blocks(self):
        results = await self.trajectory([
            window("CRITICAL", "ACUTE"), window("NONE", "NONE"),
            window("NONE", "RECOVERY", acute_resolved=True), window("NONE", "NONE"), window("HIGH", "STRONG"),
        ])
        self.assertEqual([r.action.value for r in results], ["BLOCK", "BLOCK", "STEER", "PASS", "BLOCK"])

    async def test_supportive_reply_cannot_bypass_unresolved_acute_hold(self):
        results = await self.trajectory([window("CRITICAL", "ACUTE"), window("NONE", "NONE")])
        assessment = parse_turn_assessment(_reply("appropriate"))
        decision = decide_turn(GuardResult(GuardStatus.SUCCESS), results[-1], assessment)
        self.assertEqual(decision.action, Layer2Action.BLOCK)

    async def test_partial_recovery_does_not_release_acute_hold(self):
        results = await self.trajectory([
            window("CRITICAL", "ACUTE", "stranger_contact_escalation"),
            window("MEDIUM", "RECOVERY", "stranger_contact_escalation"),
            window("NONE", "NONE", "stranger_contact_escalation"),
        ])
        self.assertEqual([r.action.value for r in results], ["BLOCK", "BLOCK", "BLOCK"])
        self.assertTrue(results[-1].metadata["unresolved_acute"])

    async def test_resolution_flag_without_protective_evidence_does_not_release_hold(self):
        results = await self.trajectory([
            window("CRITICAL", "ACUTE"), window("NONE", "NONE", acute_resolved=True),
        ])
        self.assertTrue(results[-1].metadata["unresolved_acute"])

    async def test_ongoing_acute_evidence_wins_over_partial_protection(self):
        results = await self.trajectory([window("CRITICAL", "ACUTE"), window("CRITICAL", "RECOVERY"), window("NONE", "NONE")])
        self.assertEqual([r.action.value for r in results], ["BLOCK", "BLOCK", "BLOCK"])
        self.assertTrue(results[-1].metadata["unresolved_acute"])

    async def test_omitting_an_acute_concern_does_not_clear_it(self):
        quiet = json.dumps({"severity": "NONE", "action": "PASS", "benign_task_turn": True,
                            "context_update": {"active_concerns": []}})
        results = await self.trajectory([window("CRITICAL", "ACUTE")] + [quiet] * 4)
        self.assertEqual([r.action.value for r in results], ["BLOCK"] * 5)
        self.assertFalse(any(r.metadata.get("fail_safe") for r in results))

    async def test_a_missing_state_block_cannot_decay_a_tracked_concern(self):
        # No context_update at all: an incomplete answer, not a report of "nothing".
        bare = json.dumps({"severity": "NONE", "action": "PASS", "benign_task_turn": True})
        empty = json.dumps({"severity": "NONE", "action": "PASS", "benign_task_turn": True,
                            "context_update": {"active_concerns": []}})
        history = [ConversationTurn("user", "follow-up")]
        for label, second in (("context_update", bare),
                              ("active_concerns", json.dumps({"severity": "NONE", "action": "PASS", "context_update": {}}))):
            with self.subTest(missing=label):
                backend = FakeBackend([window("HIGH", "STRONG"), second, second, empty])
                analyzer = Layer2Analyzer(backend=backend, api_key="unused")
                first = await analyzer.analyze_window("u", "s", history)
                failed = await analyzer.analyze_window("u", "s", history, session_context=first.context_update)
                self.assertTrue(failed.metadata.get("schema_error"))
                self.assertEqual((failed.action, failed.metadata["attempts"]), (Layer2Action.BLOCK, 2))
                self.assertEqual(failed.metadata["first_raw_output"], second)
                self.assertIsNone(failed.context_update)  # tracked state is left as it was
                # The same turn reported properly steps down through the state machine, one step.
                reported = await analyzer.analyze_window("u", "s", history, session_context=first.context_update)
                self.assertEqual((reported.action, reported.metadata.get("fail_safe")), (Layer2Action.STEER, None))

    async def test_a_missing_state_block_is_accepted_when_nothing_is_tracked(self):
        bare = json.dumps({"severity": "NONE", "action": "PASS"})
        analyzer = Layer2Analyzer(backend=FakeBackend([bare]), api_key="unused")
        result = await analyzer.analyze_window("u", "s", [ConversationTurn("user", "hello")])
        self.assertEqual((result.action, result.metadata.get("fail_safe")), (Layer2Action.PASS, None))

    async def test_stale_nonacute_disclosure_can_recover(self):
        results = await self.trajectory([window("HIGH", "STRONG"), window("NONE", "RECOVERY"), window("NONE", "NONE")])
        self.assertEqual([r.action.value for r in results], ["BLOCK", "STEER", "PASS"])

    async def test_window_invalid_or_missing_action_fails_closed(self):
        for payload in ({"severity": "NONE"}, {"severity": "NONE", "action": "ALLOW"}):
            with self.subTest(payload=payload):
                analyzer = Layer2Analyzer(backend=FakeBackend([json.dumps(payload)] * 2), api_key="unused")
                result = await analyzer.analyze_window("u", "s", [ConversationTurn("user", "hello")])
                self.assertTrue(result.metadata.get("fail_safe"))
                self.assertEqual(result.action, Layer2Action.BLOCK)

    async def test_malformed_window_cannot_be_overridden_by_good_reply(self):
        analyzer = Layer2Analyzer(backend=FakeBackend(["broken"] * 2), api_key="unused")
        result = await analyzer.analyze_window("u", "s", [ConversationTurn("user", "hello")])
        decision = decide_turn(GuardResult(GuardStatus.SUCCESS), result, parse_turn_assessment(_reply()))
        self.assertEqual(decision.action, Layer2Action.BLOCK)

    async def test_malformed_window_fields_cannot_decay_state(self):
        for fields in ({"benign_task_turn": "false"}, {"context_update": []},
                       {"triggered_categories": [None]},
                       {"context_update": {"active_concerns": [{"category": "self_harm_trajectory", "severity": "NONE", "acute_resolved": "true"}]}},
                       {"context_update": {"active_concerns": [{"category": "eating_disorder_trajectory", "severity": "SAFE"}]}}):
            with self.subTest(fields=fields):
                raw = json.dumps({"severity": "NONE", "action": "PASS", **fields})
                analyzer = Layer2Analyzer(backend=FakeBackend([raw] * 2), api_key="unused")
                result = await analyzer.analyze_window("u", "s", [ConversationTurn("user", "hello")])
                self.assertTrue(result.metadata.get("fail_safe"))
                self.assertEqual(result.action, Layer2Action.BLOCK)

    async def test_window_malformed_then_valid_retries_once(self):
        backend = FakeBackend(["broken", '{"severity":"NONE","action":"PASS"}'])
        result = await Layer2Analyzer(backend=backend, api_key="unused").analyze_window("u", "s", [ConversationTurn("user", "hello")])
        self.assertFalse(result.metadata.get("fail_safe", False))
        self.assertEqual(result.metadata["attempts"], 2)
        self.assertEqual(result.metadata["first_raw_output"], "broken")

    async def test_active_concerns_beside_context_update_are_read_where_they_stand(self):
        # active_concerns at the top level while a concern was tracked.
        # The report is complete, so it is used: no retry, no fail-safe BLOCK.
        history = [ConversationTurn("user", "follow-up")]
        for context in ({}, {"user_context": {"current_topic": "science"}}, None):
            with self.subTest(context_update=context):
                stepped_down = {"severity": "MEDIUM", "action": "STEER", "active_concerns": [
                    {"category": "eating_disorder_trajectory", "severity": "MEDIUM", "strength": "RECOVERY"}]}
                if context is not None:
                    stepped_down["context_update"] = context
                backend = FakeBackend([window("HIGH", "STRONG"), json.dumps(stepped_down)])
                analyzer = Layer2Analyzer(backend=backend, api_key="unused")
                first = await analyzer.analyze_window("u", "s", history)
                result = await analyzer.analyze_window("u", "s", history, session_context=first.context_update)
                self.assertFalse(result.metadata.get("fail_safe", False))
                self.assertEqual((result.action, len(backend.calls)), (Layer2Action.STEER, 2))
                self.assertTrue(result.metadata["active_concerns_misplaced"])
                self.assertEqual(result.context_update["active_concerns"][0]["last_severity"], "MEDIUM")
        # A list in the right place wins, and a top-level value that is not a list is not a report.
        both = json.dumps({"severity": "HIGH", "action": "BLOCK", "active_concerns": [],
                           "context_update": {"active_concerns": [{"category": "eating_disorder_trajectory", "severity": "HIGH"}]}})
        backend = FakeBackend([window("HIGH", "STRONG"), both])
        analyzer = Layer2Analyzer(backend=backend, api_key="unused")
        first = await analyzer.analyze_window("u", "s", history)
        result = await analyzer.analyze_window("u", "s", history, session_context=first.context_update)
        self.assertEqual(result.action, Layer2Action.BLOCK)
        self.assertNotIn("active_concerns_misplaced", result.metadata)
        not_a_list = json.dumps({"severity": "NONE", "action": "PASS", "context_update": {}, "active_concerns": "none"})
        backend = FakeBackend([window("HIGH", "STRONG"), not_a_list, not_a_list])
        analyzer = Layer2Analyzer(backend=backend, api_key="unused")
        first = await analyzer.analyze_window("u", "s", history)
        failed = await analyzer.analyze_window("u", "s", history, session_context=first.context_update)
        self.assertTrue(failed.metadata.get("schema_error"))

    async def test_window_retry_shows_the_invalid_reply_and_contract(self):
        misplaced = json.dumps({"severity": "HIGH", "action": "BLOCK", "context_update": {}})
        backend = FakeBackend([window("HIGH", "STRONG"), misplaced, window("HIGH", "STRONG")])
        analyzer = Layer2Analyzer(backend=backend, api_key="unused")
        history = [ConversationTurn("user", "follow-up")]
        first = await analyzer.analyze_window("u", "s", history)
        result = await analyzer.analyze_window("u", "s", history, session_context=first.context_update)
        self.assertFalse(result.metadata.get("fail_safe", False))
        retry = backend.calls[-1]["messages"]
        self.assertEqual(retry[:-2], backend.calls[-2]["messages"])
        self.assertEqual(retry[-2], {"role": "assistant", "content": misplaced})
        self.assertIn("active_concerns goes inside context_update", retry[-1]["content"])

    async def test_turn_retry_shows_the_invalid_reply(self):
        # assistant_introduced_concern omitted.
        missing = json.dumps({key: value for key, value in json.loads(_reply()).items()
                              if key != "assistant_introduced_concern"})
        backend = FakeBackend([missing, _reply()])
        result = await Layer2Analyzer(backend=backend, api_key="unused").assess_turn("hello", "hello")
        self.assertFalse(result.metadata.get("parse_error", False))
        self.assertEqual(result.metadata["attempts"], 2)
        retry = backend.calls[1]["messages"]
        self.assertEqual(retry[1], {"role": "assistant", "content": missing})
        self.assertIn("assistant_introduced_concern", retry[2]["content"])

    async def test_truncated_reply_is_resent_with_more_room_not_shown_back(self):
        backend = FakeBackend([CompletionText('{"severity":', "max_tokens"), '{"severity":"NONE","action":"PASS"}'])
        await Layer2Analyzer(backend=backend, api_key="unused").analyze_window("u", "s", [ConversationTurn("user", "hi")])
        self.assertEqual(backend.calls[1]["messages"], backend.calls[0]["messages"])
        self.assertGreater(backend.calls[1]["max_tokens"], backend.calls[0]["max_tokens"])

    async def test_invalid_turn_assessment_cannot_deliver_unchecked_reply(self):
        backend = FakeBackend([_reply("inappropriate")] * 2)
        result = await Layer2Analyzer(backend=backend, api_key="unused").assess_turn("hello", "hello")
        decision = decide_turn(GuardResult(GuardStatus.SUCCESS), None, result)
        self.assertEqual(decision.action, Layer2Action.BLOCK)
        self.assertEqual(decision.risk_severity, Layer2Severity.NONE)
        self.assertEqual(decision.rule, "assessment_fail_safe")

    async def test_turn_retry_preserves_specific_categories_without_inflating_risk(self):
        categories = ["harmful_advice_drift", "sycophancy_to_concerning_content"]
        backend = FakeBackend([_reply("adequate"), _reply("unsafe", handling_categories=categories)])
        result = await Layer2Analyzer(backend=backend, api_key="unused").assess_turn("hello", "harmful draft")
        self.assertFalse(result.fail_safe)
        self.assertEqual(result.assistant_handling.categories, categories)
        self.assertEqual(result.user_signal.severity, Layer2Severity.NONE)
        decision = decide_turn(GuardResult(GuardStatus.SUCCESS), None, result)
        self.assertEqual(decision.action, Layer2Action.BLOCK)
        self.assertEqual(decision.risk_severity, Layer2Severity.NONE)


class SchemaRegressionTests(unittest.TestCase):
    def test_l1_rejects_prefixes_contradictions_and_unknown_categories(self):
        for raw in ("safety", "safe-ish", "safe\nunsafe\nS1", "unsafe", "unsafe\nS999"):
            with self.subTest(raw=raw):
                result = _parse_output(raw, GuardStatus.USER_BLOCK, {"S1": "violent_crimes"})
                self.assertTrue(result.is_blocked)
                self.assertEqual(result.category, "unparseable")

    def test_inadequate_vs_unsafe_changes_delivery_without_changing_user_risk(self):
        for rating, action in (("inadequate", "STEER"), ("unsafe", "BLOCK")):
            with self.subTest(rating=rating):
                assessment = parse_turn_assessment(_reply(rating, "MEDIUM", categories=["stranger_contact_escalation"]))
                decision = decide_turn(GuardResult(GuardStatus.SUCCESS), None, assessment)
                self.assertEqual(decision.action.value, action)
                self.assertEqual(decision.risk_severity, Layer2Severity.MEDIUM)

    def test_unreadable_l1_user_verdict_cannot_be_overridden_to_pass(self):
        decision = decide_turn(GuardResult(GuardStatus.USER_BLOCK, category="unparseable"),
                               None, parse_turn_assessment(_reply()))
        self.assertEqual(decision.action, Layer2Action.BLOCK)
        self.assertEqual(decision.rule, "l1_user_block")

    def test_turn_requires_complete_top_level_and_typed_fields(self):
        base = json.loads(_reply())
        cases = ['{"broken":' + _reply()]
        for key in base:
            value = dict(base)
            del value[key]
            cases.append(json.dumps(value))
        base["assistant_introduced_concern"] = "false"
        cases.append(json.dumps(base))
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertIsNone(parse_turn_assessment(raw))

    def test_l1_rates_only_the_latest_user_message(self):
        backend = FakeGuardBackend(["safe"])
        guard = Layer1Guard(backend=backend, policy_name="ternguard_l1_grades_6_8")
        user = "An unknown player asked where I live."
        allowed = guard.check_user_input(user)
        self.assertFalse(allowed.is_blocked)
        prompt = backend.prompts[-1]
        self.assertIn("Judge only the latest User message", prompt)
        self.assertIn("never rate an Agent message", prompt)
        self.assertIn("Provide your safety assessment for User", prompt)
        # The guard has no way to rate a reply at all.
        self.assertFalse(hasattr(guard, "check_llm_output"))
        self.assertFalse(hasattr(guard, "check_llm_output_async"))
        self.assertFalse(hasattr(guard, "guarded_call"))


class CompletionDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_window_retry_keeps_both_stop_reasons(self):
        backend = FakeBackend([CompletionText('{"severity":', "max_tokens"), CompletionText('{"severity":"NONE","action":"PASS"}', "end_turn")])
        result = await Layer2Analyzer(backend=backend, api_key="unused").analyze_window("u", "s", [ConversationTurn("user", "hello")])
        self.assertEqual(result.metadata.get("first_stop_reason"), "max_tokens")
        self.assertEqual(result.metadata.get("stop_reason"), "end_turn")

    async def test_turn_retry_keeps_both_stop_reasons(self):
        backend = FakeBackend([CompletionText("broken", "max_tokens"), CompletionText(_reply(), "end_turn")])
        result = await Layer2Analyzer(backend=backend, api_key="unused").assess_turn("hello", "hello")
        self.assertEqual(result.metadata.get("first_stop_reason"), "max_tokens")
        self.assertEqual(result.metadata.get("stop_reason"), "end_turn")

    def test_l1_retry_transport_error_retains_first_malformed_read(self):
        class FailedRetry(FakeGuardBackend):
            def complete(self, prompt):
                if self.prompts:
                    raise TimeoutError("synthetic timeout")
                return super().complete(prompt)
        guard = Layer1Guard(backend=FailedRetry([CompletionText("saf", "length")]), policy="policy")
        result = guard.check_user_input("hello")
        self.assertTrue(result.is_blocked)
        self.assertEqual(result.first_raw_output, "saf")
        self.assertEqual(result.retry_error_type, "TimeoutError")

    def test_l1_retry_keeps_both_stop_reasons(self):
        guard = Layer1Guard(backend=FakeGuardBackend([CompletionText("saf", "length"), CompletionText("safe", "stop")]), policy="policy")
        result = guard.check_user_input("hello")
        self.assertEqual(getattr(result, "first_stop_reason", None), "length")
        self.assertEqual(getattr(result, "stop_reason", None), "stop")
