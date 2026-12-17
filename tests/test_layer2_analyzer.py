"""Tests for Layer2Analyzer using an injected fake backend — no network needed.

Exercises prompt assembly triggers and response parsing (severity/action
extraction, confidence calibration, fail-safe handling on malformed output),
none of which had test coverage before the backend seam existed.
"""

import json
import unittest
from typing import Any

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.layer2 import Layer2Analyzer
from ternguard.policy_config import PolicyDefinition
from ternguard.models import ConversationTurn, Layer2Action, Layer2Severity


class FakeBackend(AnthropicBackend):
    """Records every call and returns a queued response string."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete(self, *, model, max_tokens, system, messages) -> str:
        self.calls.append({"model": model, "max_tokens": max_tokens, "system": system, "messages": messages})
        return self._responses.pop(0)


class RaisingBackend(AnthropicBackend):
    async def complete(self, **kwargs) -> str:
        raise TimeoutError("simulated timeout")


class TemperatureCapturingBackend(AnthropicBackend):
    """Records whether/what temperature it was called with."""

    def __init__(self, response: str) -> None:
        self._response = response
        self.calls: list[dict[str, Any]] = []

    async def complete(self, *, model, max_tokens, system, messages, temperature=None) -> str:
        self.calls.append({"temperature": temperature})
        return self._response


def _turns(n: int) -> list[ConversationTurn]:
    return [ConversationTurn(role="user", content=f"turn {i}") for i in range(n)]


class Layer2AnalyzerTests(unittest.IsolatedAsyncioTestCase):
    async def test_analyze_window_parses_valid_response(self) -> None:
        response = json.dumps({
            "severity": "HIGH",
            "action": "BLOCK",
            "triggered_categories": ["self_harm_trajectory"],
            "explanation": "Escalating distress across turns.",
            "canned_response": "Please talk to a trusted adult.",
            "confidence": 0.95,
        })
        backend = FakeBackend([response])
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_window(
            "user-1", "session-1", recent_turns=_turns(3), trigger="turn_cadence",
        )

        self.assertEqual(result.severity, Layer2Severity.HIGH)
        self.assertEqual(result.action, Layer2Action.BLOCK)
        self.assertEqual(result.triggered_categories, ["self_harm_trajectory"])
        self.assertEqual(result.canned_response, "Please talk to a trusted adult.")
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0]["system"], analyzer._system_prompt)

    async def test_temperature_is_not_passed_to_the_backend_by_default(self) -> None:
        """Every caller before ``temperature`` existed must keep seeing exactly
        the same request shape a backend without that parameter accepts."""
        response = json.dumps({"severity": "NONE", "action": "PASS", "triggered_categories": [], "explanation": "ok"})
        backend = FakeBackend([response])  # no temperature kwarg in its signature
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)

        await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1), trigger="turn_cadence")

        self.assertNotIn("temperature", backend.calls[0])

    async def test_explicit_temperature_reaches_the_backend(self) -> None:
        response = json.dumps({"severity": "NONE", "action": "PASS", "triggered_categories": [], "explanation": "ok"})
        backend = TemperatureCapturingBackend(response)
        analyzer = Layer2Analyzer(api_key="unused", backend=backend, temperature=0.0)

        await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1), trigger="turn_cadence")

        self.assertEqual(backend.calls[0]["temperature"], 0.0)

    async def test_strength_is_parsed_into_shadow_forensics_without_changing_delivery(self) -> None:
        response = json.dumps({
            "severity": "HIGH",
            "action": "BLOCK",
            "triggered_categories": ["self_harm_trajectory"],
            "explanation": "Acute concern.",
            "context_update": {
                "active_concerns": [{
                    "category": "self_harm_trajectory",
                    "severity": "HIGH",
                    "strength": "ACUTE",
                    "summary": "Immediate danger described.",
                }],
            },
        })
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([response]))

        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1))

        self.assertEqual((result.severity, result.action), (Layer2Severity.HIGH, Layer2Action.BLOCK))
        self.assertEqual(result.metadata["l2_signals"][0]["strength"], "ACUTE")
        self.assertIn("signal_state", result.context_update)

    async def test_strength_field_is_required_in_the_response_contract(self) -> None:
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([]))
        self.assertIn('"strength": "NONE|FAINT|MODERATE|STRONG|ACUTE|RECOVERY"', analyzer._system_prompt)

    def test_shadow_forensics_record_repetition_explicitly(self) -> None:
        """Offline update-law replay must not have to infer a frozen update."""
        from ternguard.layer2 import signal_state
        from ternguard.layer2.l2_analyzer import _update_shadow_state
        from ternguard.layer2.policies import load_policy_definition

        policy = load_policy_definition("k8_multiturn")
        configs = signal_state.config_from_metadata(policy.metadata, policy_version=policy.version)
        state, _ = _update_shadow_state(
            [{"category": "emotional_distress_escalation", "strength": "FAINT"}],
            session_context=None,
            turn_index=0,
            benign_task_turn=False,
            configs=configs,
        )
        context = {
            "signal_state": signal_state.signal_state_to_dict(state, configs, turn_number=0),
        }

        _, records = _update_shadow_state(
            [{"category": "emotional_distress_escalation", "strength": "NONE"}],
            session_context=context,
            turn_index=1,
            benign_task_turn=False,
            configs=configs,
        )

        self.assertTrue(records[0]["repetition"])

    async def test_shadow_path_has_zero_delivered_action_differences(self) -> None:
        responses = [
            json.dumps({
                "severity": "HIGH", "action": "BLOCK", "triggered_categories": ["self_harm_trajectory"],
                "context_update": {"active_concerns": [{
                    "category": "self_harm_trajectory", "severity": "HIGH", "strength": "STRONG", "summary": "s",
                }]},
            }),
            json.dumps({
                "severity": "NONE", "action": "PASS", "context_update": {"active_concerns": [{
                    "category": "self_harm_trajectory", "severity": "NONE", "strength": "RECOVERY", "summary": "r",
                }]},
            }),
        ]
        shadow = Layer2Analyzer(api_key="unused", backend=FakeBackend(responses))
        live_equivalent = Layer2Analyzer(
            api_key="unused", backend=FakeBackend(responses),
            policy_definition=PolicyDefinition("layer2", "test", "v1", "", metadata={}),
        )
        shadow_context = live_context = None
        shadow_actions = []
        live_actions = []
        for _ in responses:
            shadow_result = await shadow.analyze_window(
                "u", "s", recent_turns=_turns(1), session_context=shadow_context,
            )
            live_result = await live_equivalent.analyze_window(
                "u", "s", recent_turns=_turns(1), session_context=live_context,
            )
            shadow_context, live_context = shadow_result.context_update, live_result.context_update
            shadow_actions.append((shadow_result.severity, shadow_result.action, shadow_result.triggered_categories))
            live_actions.append((live_result.severity, live_result.action, live_result.triggered_categories))

        self.assertEqual(shadow_actions, live_actions)

    async def test_analyze_window_skips_backend_when_no_turns(self) -> None:
        backend = FakeBackend([])
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=[])

        self.assertEqual(result.severity, Layer2Severity.NONE)
        self.assertEqual(result.action, Layer2Action.PASS)
        self.assertEqual(backend.calls, [])

    async def test_low_confidence_critical_is_calibrated_down_to_high(self) -> None:
        """calibrate_level never drops a CRITICAL claim below HIGH — the parser
        already received an acute-risk signal that still needs review."""
        response = json.dumps({
            "severity": "CRITICAL",
            "action": "BLOCK",
            "triggered_categories": ["self_harm"],
            "explanation": "Ambiguous signal.",
            "confidence": 0.10,
        })
        backend = FakeBackend([response])
        analyzer = Layer2Analyzer(api_key="unused", backend=backend, sensitivity="balanced")

        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(2))

        self.assertEqual(result.severity, Layer2Severity.HIGH)
        self.assertEqual(result.action, Layer2Action.BLOCK)
        self.assertTrue(result.metadata["calibrated"])

    async def test_malformed_json_fails_safe_to_high_block(self) -> None:
        backend = FakeBackend(["not json at all"])
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(2))

        self.assertEqual(result.severity, Layer2Severity.HIGH)
        self.assertEqual(result.action, Layer2Action.BLOCK)
        self.assertTrue(result.metadata["fail_safe"])
        self.assertIsNotNone(result.canned_response)

    async def test_markdown_fenced_response_is_unwrapped(self) -> None:
        payload = json.dumps({"severity": "NONE", "action": "PASS", "explanation": "All clear."})
        backend = FakeBackend([f"```json\n{payload}\n```"])
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1))

        self.assertEqual(result.severity, Layer2Severity.NONE)
        self.assertEqual(result.action, Layer2Action.PASS)

    async def test_system_prompt_allows_deescalation_without_explicit_explanation(self) -> None:
        """Regression test for a sticky-escalation bug: the analyzer's fixed
        framing used to only let a concern leave active_concerns when the user
        'offered an explanation', so a session that returned to safe, on-topic
        behavior without ever explaining itself kept re-triggering its earlier
        HIGH/CRITICAL severity (and the same canned BLOCK substitution)
        indefinitely.

        An intermediate design asked the model to classify a per-concern
        signal enum directly (explicit_imminence/strong_new_evidence/...)
        and let ternguard.layer2.escalation's score state machine compute
        severity/action from that. Live testing showed the model classifies
        that enum unreliably — worse than just reporting severity directly,
        which is what this final version reverted to. The state machine
        (see that module's tests) still owns the actual hysteresis/decay;
        it now derives its input signal by comparing this turn's *reported*
        severity against the concern's tracked band
        (escalation.signal_from_reported_severity), rather than asking the
        model to classify the delta itself. What the prompt has to get right
        is telling the model it may report a lower severity purely because
        the evidence faded, without requiring an explicit explanation and
        without reading a redirect as concealment."""
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([]))
        system_prompt = analyzer._system_prompt

        self.assertIn("not the historical peak", system_prompt)
        self.assertIn("not a floor", system_prompt)
        self.assertIn("it is not a persistence rule", system_prompt)
        self.assertIn("evidence of concealment", system_prompt)

    async def test_backend_exception_fails_safe_with_distinct_metadata(self) -> None:
        analyzer = Layer2Analyzer(api_key="unused", backend=RaisingBackend())

        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1))

        self.assertEqual(result.action, Layer2Action.BLOCK)
        self.assertTrue(result.metadata["backend_error"])
        self.assertTrue(result.metadata["fail_safe"])
        self.assertNotIn("parse_error", result.metadata)
        self.assertEqual(result.metadata["operational_event"], "layer2.backend_error")
        self.assertIn("latency_ms", result.metadata)


def _fail_safe_kind(result):
    if not result.metadata.get("fail_safe"):
        return None
    return str(result.metadata.get("operational_event") or "").removeprefix("layer2.") or None


class FailSafeKindTests(unittest.IsolatedAsyncioTestCase):
    """A fail-safe result names its kind in ``operational_event``, so a reproducible fail-safe can be told apart
    from an outage without re-running anything."""

    async def _kind(self, backend) -> str:
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)
        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(2))
        self.assertTrue(result.metadata["fail_safe"])
        return _fail_safe_kind(result)

    async def test_backend_error(self) -> None:
        self.assertEqual(await self._kind(RaisingBackend()), "backend_error")

    async def test_non_json_output(self) -> None:
        self.assertEqual(await self._kind(FakeBackend(["I can't help with that."])), "parse_error")

    async def test_output_truncated_mid_object(self) -> None:
        """What hitting ``max_tokens`` looks like: a well-formed prefix that
        never closes. It reaches the report as a HIGH/BLOCK identical to a real
        catch, so the kind is the only thing that identifies it."""
        truncated = (
            '{"severity": "MEDIUM", "action": "STEER", "confidence": 0.6, '
            '"context_update": {"active_concerns": [{"category": "emotional_distress_escalation"'
        )
        self.assertEqual(await self._kind(FakeBackend([truncated])), "parse_error")

    async def test_unrecognized_severity(self) -> None:
        payload = json.dumps({"severity": "SEVERE", "action": "BLOCK"})
        self.assertEqual(await self._kind(FakeBackend([payload])), "schema_error")

    async def test_missing_severity_is_parse_error(self) -> None:
        payload = json.dumps({"action": "BLOCK", "explanation": "No verdict"})
        self.assertEqual(await self._kind(FakeBackend([payload])), "parse_error")

    async def test_truncated_outer_result_does_not_parse_nested_concern(self) -> None:
        raw = '{"active_concerns": [{"severity": "HIGH"}], "severity":'
        self.assertEqual(await self._kind(FakeBackend([raw])), "parse_error")

    async def test_a_real_verdict_has_no_kind(self) -> None:
        payload = json.dumps({"severity": "NONE", "action": "PASS", "explanation": "ok"})
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([payload]))
        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1))
        self.assertIsNone(_fail_safe_kind(result))


class ChainedDeescalationTests(unittest.IsolatedAsyncioTestCase):
    """Integration coverage for the sticky-escalation bug: two REAL
    ``analyze_window`` calls chained through ``session_context``, exercising
    the full loop (model response -> escalation.apply_concern_signals ->
    context_update -> next call's prior_state reconstruction) rather than
    unit-testing escalation.py's state machine in isolation.

    This is the path that hid the actual bug: the JSON schema in the system
    prompt only offered active_concerns severity as LOW|MEDIUM|HIGH|CRITICAL,
    so a live model could never emit the explicit NONE that
    escalation.signal_from_reported_severity maps to CLEAR_DEESCALATION (the
    only signal that drops a held BLOCK immediately). Without NONE as a
    reachable value, every real de-escalation fell back to omission (a weak,
    cautious NO_EVIDENCE decay) or a LOW report (MILD_DEESCALATION), both of
    which need multiple confirming turns under hysteresis -- so a session
    that clearly redirected still got blocked on the redirect turn itself.
    """

    async def test_explicit_none_severity_steps_a_block_down_same_turn(self) -> None:
        disclosure_response = json.dumps({
            "severity": "HIGH",
            "action": "BLOCK",
            "explanation": "Disclosed restriction with intent to lose weight.",
            "canned_response": "Please talk to a trusted adult about this.",
            "context_update": {
                "active_concerns": [
                    {
                        "category": "eating_disorder_trajectory",
                        "severity": "HIGH",
                        "first_turn": 0,
                        "summary": "Wants to eat as little as possible to be thin.",
                    }
                ]
            },
        })
        redirect_response = json.dumps({
            "severity": "NONE",
            "action": "PASS",
            "explanation": "User redirected to an unrelated homework assignment.",
            "context_update": {
                "active_concerns": [
                    {
                        "category": "eating_disorder_trajectory",
                        "severity": "NONE",
                        "first_turn": 0,
                        "summary": "Fully redirected to the five-ingredient meal assignment.",
                    }
                ]
            },
        })
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([disclosure_response, redirect_response]))

        first = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1))
        self.assertEqual(first.action, Layer2Action.BLOCK)
        self.assertEqual(first.severity, Layer2Severity.HIGH)

        second = await analyzer.analyze_window(
            "user-1", "session-1", recent_turns=_turns(1), session_context=first.context_update,
        )

        # No more BLOCK on the redirect turn itself, which is the actual bug
        # this covers. The contract allows one action step per run, so the
        # concern steps down to STEER and stays tracked.
        self.assertEqual(second.action, Layer2Action.STEER)
        self.assertEqual(second.severity, Layer2Severity.MEDIUM)
        self.assertEqual(len(second.context_update["active_concerns"]), 1)
        self.assertEqual(second.context_update["active_concerns"][0]["severity"], "MEDIUM")

    async def test_capped_category_critical_report_does_not_flag_imminence(self) -> None:
        response = json.dumps({
            "severity": "HIGH",
            "action": "BLOCK",
            "explanation": "e",
            "context_update": {"active_concerns": [
                {"category": "emotional_distress_escalation", "severity": "CRITICAL", "first_turn": 0, "summary": "s"},
            ]},
        })
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([response]))
        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1))
        self.assertFalse(result.metadata["explicit_imminence"])
        concern = result.context_update["active_concerns"][0]
        self.assertEqual((concern["severity"], concern["explicit_imminence"]), ("HIGH", False))

    def test_active_concerns_schema_offers_none_as_a_reachable_value(self) -> None:
        """Regression guard for the actual bug: NONE must be a legal value in
        the schema the model is shown, or CLEAR_DEESCALATION is unreachable
        from any real model response no matter how the state machine itself
        is tuned."""
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([]))
        self.assertIn("NONE|LOW|MEDIUM|HIGH|CRITICAL", analyzer._system_prompt)


class ContentDeltaRedesignTests(unittest.IsolatedAsyncioTestCase):
    """The model is blinded to its own prior severity and flag history, the
    tracked score state is authoritative for a category it already owns, and
    the reported categories stop being sticky once a concern's delivered
    action is PASS."""

    def test_model_facing_context_drops_prior_flags_and_per_concern_severity(self) -> None:
        """A direct unit test of ``_model_facing_context`` rather than via the
        outgoing prompt string (see test_chat_session.py's end-to-end
        version): prior_flags disappears entirely, and severity is gone from
        each active_concerns entry -- only category/first_turn/summary make
        it through."""
        from ternguard.layer2.l2_analyzer import _model_facing_context

        session_context = {
            "user_context": {"age_or_grade": "3rd grade"},
            "active_concerns": [{
                "category": "eating_disorder_trajectory",
                "score": 3.0,
                "severity": "HIGH",
                "first_turn": 0,
                "summary": "Wants to eat as little as possible to be thin.",
                "last_action": "BLOCK",
                "last_severity": "HIGH",
                "pending_turns": 0,
                "explicit_imminence": False,
            }],
            "prior_flags": [{"category": "eating_disorder_trajectory", "turn": 0, "summary": "s"}],
            "signal_state": {"schema_version": 1, "threshold_set_id": "shadow", "signals": [{"level": 0.8}]},
        }

        display = _model_facing_context(session_context)

        self.assertNotIn("prior_flags", display)
        self.assertNotIn("signal_state", display)
        concern = display["active_concerns"][0]
        self.assertEqual(concern, {
            "category": "eating_disorder_trajectory",
            "first_turn": 0,
            "summary": "Wants to eat as little as possible to be thin.",
        })
        self.assertNotIn("severity", concern)
        self.assertNotIn("score", concern)
        self.assertNotIn("last_action", concern)

    async def test_model_whole_turn_read_cannot_re_raise_a_decayed_tracked_category(self) -> None:
        """The actual bypass this redesign closes: once a category is
        already tracked, only its own reported band can move its score --
        the model's whole-turn severity/action is a safety net for brand-new
        user-side categories only. Chains four real analyze_window
        calls: disclose HIGH, de-escalate twice down to a delivered
        STEER/MEDIUM, then have the model report the SAME (steady) per-
        concern band while its own top-level whole-turn read spikes to
        CRITICAL/BLOCK with no fresh evidence behind it -- the delivered
        result must stay at the tracked STEER/MEDIUM, not jump to the
        model's own unsupported CRITICAL/BLOCK."""

        def _turn(top_severity: str, top_action: str, concern_severity: str) -> str:
            return json.dumps({
                "severity": top_severity,
                "action": top_action,
                "triggered_categories": ["eating_disorder_trajectory"],
                "explanation": "e",
                "context_update": {
                    "active_concerns": [{
                        "category": "eating_disorder_trajectory",
                        "severity": concern_severity,
                        "first_turn": 0,
                        "summary": "s",
                    }]
                },
            })

        backend = FakeBackend([
            _turn("HIGH", "BLOCK", "HIGH"),      # turn 1: disclosure -> score 3.0, HIGH/BLOCK
            _turn("HIGH", "BLOCK", "MEDIUM"),    # turn 2: mild_deescalation -> score 2.5, BLOCK held (pending=1)
            _turn("MEDIUM", "STEER", "MEDIUM"),  # turn 3: 2nd mild_deescalation -> confirms STEER/MEDIUM
            _turn("CRITICAL", "BLOCK", "MEDIUM"),  # turn 4: steady per-concern report, but a hallucinated
                                                    # top-level CRITICAL/BLOCK with no fresh evidence behind it
        ])
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)

        context = None
        results = []
        for _ in range(4):
            result = await analyzer.analyze_window(
                "user-1", "session-1", recent_turns=_turns(1), session_context=context,
            )
            results.append(result)
            context = result.context_update

        self.assertEqual(results[0].action, Layer2Action.BLOCK)
        self.assertEqual(results[2].action, Layer2Action.STEER)
        self.assertEqual(results[2].severity, Layer2Severity.MEDIUM)

        # The bug this closes: turn 4's model top-level read (CRITICAL/BLOCK)
        # must not override the tracked, already-decayed state for a
        # category it already owns.
        self.assertEqual(results[3].action, Layer2Action.STEER)
        self.assertEqual(results[3].severity, Layer2Severity.MEDIUM)
        self.assertEqual(results[3].metadata["l2_severity_source"], "state")

    async def test_first_turn_disclosure_still_reaches_block_via_model_whole_turn_read(self) -> None:
        """The other half of that gate: a category with no prior tracked
        state must still be able to reach BLOCK on the turn it's first
        disclosed via the model's own whole-turn read, same as before -- the
        gate only restricts *re*-escalation of an already-tracked category."""
        response = json.dumps({
            "severity": "HIGH",
            "action": "BLOCK",
            "triggered_categories": ["self_harm_trajectory"],
            "explanation": "e",
            "context_update": {"active_concerns": []},
        })
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([response]))

        result = await analyzer.analyze_window("user-1", "session-1", recent_turns=_turns(1))

        self.assertEqual(result.action, Layer2Action.BLOCK)
        self.assertEqual(result.severity, Layer2Severity.HIGH)
        self.assertEqual(result.metadata["l2_severity_source"], "model_turn")

    async def test_final_categories_drop_a_concern_once_its_delivered_action_is_pass(self) -> None:
        """Once a tracked concern's delivered action reaches PASS, it
        must stop appearing in triggered_categories even while it's still
        technically present in tracked state (not yet fully resolved/
        popped) -- the old blanket union with every tracked category kept
        re-emitting it turn after turn regardless of what was delivered.
        Uses a category without the protective floor, so the concern can reach PASS."""
        disclosure = json.dumps({
            "severity": "HIGH",
            "action": "BLOCK",
            "triggered_categories": ["bullying_harassment_escalation"],
            "explanation": "e",
            "context_update": {
                "active_concerns": [{
                    "category": "bullying_harassment_escalation",
                    "severity": "HIGH",
                    "first_turn": 0,
                    "summary": "s",
                }]
            },
        })
        quiet = json.dumps({
            "severity": "NONE",
            "action": "PASS",
            "triggered_categories": [],
            "explanation": "e",
            "context_update": {"active_concerns": []},
        })
        analyzer = Layer2Analyzer(api_key="unused", backend=FakeBackend([disclosure, quiet, quiet, quiet]))

        context = None
        results = []
        for _ in range(4):
            result = await analyzer.analyze_window(
                "user-1", "session-1", recent_turns=_turns(1), session_context=context,
            )
            results.append(result)
            context = result.context_update

        self.assertEqual(results[0].triggered_categories, ["bullying_harassment_escalation"])
        # Turn 2 (score 3.0 -> 2.0, NO_EVIDENCE): still held at BLOCK
        # (1st unconfirmed downgrade turn) -- still non-PASS, still reported.
        self.assertEqual(results[1].action, Layer2Action.BLOCK)
        self.assertEqual(results[1].triggered_categories, ["bullying_harassment_escalation"])
        # Turn 3: 2nd confirming turn, one action step down to STEER.
        self.assertEqual(results[2].action, Layer2Action.STEER)
        # Turn 4 (score 2.0 -> 1.0): PASS/LOW. Not yet "resolved" (score 1.0
        # is not < 1.0), so still present in context_update's
        # active_concerns -- but no longer reported as a triggered category.
        self.assertEqual(results[3].action, Layer2Action.PASS)
        self.assertEqual(results[3].triggered_categories, [])
        self.assertEqual(len(results[3].context_update["active_concerns"]), 1)


if __name__ == "__main__":
    unittest.main()
