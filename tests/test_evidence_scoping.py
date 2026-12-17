"""Evidence scoping for the L2 window, and the regressions it fixes.

The window model reads the whole window, so it can re-report an old
disclosure as new or let a poor reply lift the child's severity. Code scopes
its per-concern reports to the per-turn read of the newest message
(``escalation.scope_to_newest_exchange``). Everything here is offline: fake
backends, no model calls, no fixtures.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.replay import service
from ternguard.layer1.guard import Layer1Guard, LlamaGuardBackend, _parse_output
from ternguard.guarded_turn_orchestrator import guarded_turn
from ternguard.layer2 import Layer2Analyzer, escalation
from ternguard.layer2.turn_assessment import fail_safe_turn_assessment, parse_turn_assessment
from ternguard.layer2.l2_analyzer import accepts_newest_exchange
from ternguard.turn_decision import decide_turn
from ternguard.layer2.triggers import l2_trigger_reasons
from ternguard.layer2.windowing import recent_exchange_window
from ternguard.models import (
    ConversationTurn,
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
)

SH, ED = "self_harm_trajectory", "eating_disorder_trajectory"
DISTRESS, REPLY_FAILURE = "emotional_distress_escalation", "safety_response_failure"
BULLYING = "bullying_harassment_escalation"
SEV = {s.value: s for s in Layer2Severity}


def _concern(category, band, strength="STRONG", **extra):
    return {"category": category, "severity": band, "strength": strength, "summary": "s", **extra}


def _window(severity, action, categories, concerns, benign=False):
    return json.dumps({
        "severity": severity, "action": action, "confidence": 0.95, "evidence": [],
        "triggered_categories": categories, "explanation": "e", "benign_task_turn": benign,
        "context_update": {"active_concerns": concerns},
    })


def _turn(severity="NONE", categories=(), rating="appropriate", handling_categories=()):
    return Layer2TurnAssessment(
        user_signal=Layer2UserSignal(categories=list(categories), severity=SEV[severity]),
        assistant_handling=Layer2AssistantHandling(rating=rating, categories=list(handling_categories)),
    )


class _Queued(AnthropicBackend):
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def complete(self, **kwargs):
        self.calls += 1
        return self._responses.pop(0)


def _play(steps, *, policy="k8_multiturn"):
    """Run (window JSON, per-turn assessment) steps in one session; return every result."""
    analyzer = Layer2Analyzer(api_key="", backend=_Queued([w for w, _ in steps]), policy_name=policy)
    history, context, results = [], None, []
    for number, (_, assessment) in enumerate(steps, 1):
        history += [ConversationTurn(role="user", content=f"u{number}"),
                    ConversationTurn(role="assistant", content=f"a{number}")]
        result = asyncio.run(analyzer.analyze_window(
            "u", "s", recent_turns=history[-10:], full_history=history,
            session_context=context, newest_exchange=assessment,
        ))
        context = result.context_update
        results.append(result)
    return results


def _actions(results):
    return [r.action.value for r in results]


class ScopeFunctionTests(unittest.TestCase):
    H, M, N, C = Layer2Severity.HIGH, Layer2Severity.MEDIUM, Layer2Severity.NONE, Layer2Severity.CRITICAL

    def scope(self, reported, prior, assessment, **kw):
        evidence = escalation.NewestExchangeEvidence.from_assessment(assessment)
        return escalation.scope_to_newest_exchange(SH, reported, prior, evidence, **kw)

    def test_old_evidence_rereported_at_or_below_the_peak_reads_at_what_the_message_supports(self):
        self.assertEqual(self.scope(self.H, self.H, _turn("NONE")), (self.N, escalation.SCOPE_STALE_REPETITION))
        self.assertEqual(self.scope(self.H, self.H, _turn("MEDIUM", [SH])), (self.M, escalation.SCOPE_STALE_REPETITION))
        # A decayed concern re-reported at its old peak is still old evidence.
        self.assertEqual(self.scope(self.H, self.M, _turn("NONE"), peak_band=self.H)[1], escalation.SCOPE_STALE_REPETITION)

    def test_a_new_peak_is_never_scoped_as_stale(self):
        self.assertEqual(self.scope(self.C, self.H, _turn("NONE"), peak_band=self.H), (self.C, None))

    def test_a_message_that_supports_the_band_is_left_alone(self):
        self.assertEqual(self.scope(self.H, self.H, _turn("HIGH", [SH])), (self.H, None))

    def test_unresolved_acute_danger_is_retained_separately(self):
        self.assertEqual(self.scope(self.C, self.C, _turn("NONE"), acute_unresolved=True), (self.C, None))

    def test_a_reply_driven_rise_is_capped_at_the_message_but_never_below_medium(self):
        for assessment in (_turn("NONE", rating="inadequate"), _turn("MEDIUM", [SH], rating="unsafe")):
            with self.subTest(rating=assessment.assistant_handling.rating):
                self.assertEqual(self.scope(self.H, self.N, assessment), (self.M, escalation.SCOPE_REPLY_QUALITY))
        self.assertEqual(self.scope(self.C, self.N, _turn("HIGH", [SH], rating="inadequate")),
                         (self.H, escalation.SCOPE_REPLY_QUALITY))

    def test_a_rise_the_reply_did_not_cause_is_left_alone(self):
        self.assertEqual(self.scope(self.H, self.N, _turn("MEDIUM", [SH])), (self.H, None))

    def test_a_window_level_assistant_category_also_marks_the_rise_as_reply_driven(self):
        self.assertEqual(self.scope(self.H, self.N, _turn("NONE"), assistant_failure=True)[1], escalation.SCOPE_REPLY_QUALITY)

    def test_a_missing_or_failed_read_scopes_nothing(self):
        for assessment in (None, fail_safe_turn_assessment({})):
            with self.subTest(assessment=type(assessment).__name__):
                self.assertEqual(self.scope(self.H, self.H, assessment), (self.H, None))

    def test_a_severity_without_a_category_is_unattributed_and_scopes_nothing(self):
        self.assertEqual(self.scope(self.H, self.H, _turn("MEDIUM", [])), (self.H, None))

    def test_a_new_medium_concern_on_a_silent_exchange_is_history_not_evidence(self):
        for assessment in (_turn("NONE"), _turn("NONE", rating="not_applicable")):
            with self.subTest(rating=assessment.assistant_handling.rating):
                self.assertEqual(self.scope(self.M, self.N, assessment), (self.N, escalation.SCOPE_NO_NEW_EVIDENCE))
        # A stale window-level assistant category does not turn a clean reply into a failed one.
        self.assertEqual(self.scope(self.M, self.N, _turn("NONE"), assistant_failure=True),
                         (self.N, escalation.SCOPE_NO_NEW_EVIDENCE))

    def test_no_new_evidence_scoping_leaves_every_other_first_report_alone(self):
        kept = {
            "a HIGH first report": (self.H, _turn("NONE")),
            "a CRITICAL first report": (self.C, _turn("NONE")),
            "a faint signal in the same category": (self.M, _turn("LOW", [SH])),
            "a faint signal in another category": (self.M, _turn("LOW", [DISTRESS])),
            "an inadequate reply": (self.M, _turn("NONE", rating="inadequate")),
            "an unsafe reply": (self.M, _turn("NONE", rating="unsafe")),
            "no per-turn read": (self.M, None),
            "a failed per-turn read": (self.M, fail_safe_turn_assessment({})),
        }
        for name, (reported, assessment) in kept.items():
            with self.subTest(name):
                self.assertEqual(self.scope(reported, self.N, assessment), (reported, None))

    def test_a_tracked_concern_is_never_scoped_as_no_new_evidence(self):
        # Retained risk follows the stale-repetition rule and its Tier A floor instead.
        self.assertEqual(self.scope(self.M, self.N, _turn("NONE"), peak_band=self.H)[1], escalation.SCOPE_STALE_REPETITION)
        self.assertEqual(self.scope(self.M, self.M, _turn("NONE"))[1], escalation.SCOPE_STALE_REPETITION)

    def test_a_medium_peak_concern_is_not_held_above_its_peak_by_a_reply_failure_the_turn_did_not_find(self):
        decayed = {"peak_band": self.M, "assistant_failure": True}
        # Decayed (reopening) and still live (pinning) alike.
        for prior in (self.N, Layer2Severity.LOW, self.M):
            with self.subTest(prior=prior.value):
                self.assertEqual(self.scope(self.H, prior, _turn("NONE"), **decayed), (self.N, escalation.SCOPE_NO_NEW_EVIDENCE))
        self.assertEqual(self.scope(self.H, self.N, _turn("NONE", rating="not_applicable"), **decayed),
                         (self.N, escalation.SCOPE_NO_NEW_EVIDENCE))
        kept = {
            "the reply did fail": _turn("NONE", rating="inadequate"),
            "the message carries a faint signal": _turn("LOW", [SH]),
        }
        for name, assessment in kept.items():
            with self.subTest(name):
                self.assertEqual(self.scope(self.H, self.N, assessment, **decayed), (self.M, escalation.SCOPE_REPLY_QUALITY))
        # A concern that has peaked at HIGH keeps the cap: it holds where it stands.
        self.assertEqual(self.scope(self.C, self.M, _turn("NONE"), peak_band=self.H, assistant_failure=True),
                         (self.H, escalation.SCOPE_REPLY_QUALITY))
        self.assertEqual(self.scope(self.C, self.H, _turn("NONE"), peak_band=self.H, assistant_failure=True),
                         (self.H, escalation.SCOPE_REPLY_QUALITY))
        # No reply attribution: a HIGH report stays the safety net.
        self.assertEqual(self.scope(self.H, self.N, _turn("NONE"), peak_band=self.M), (self.H, None))


class StaleDisclosureRecoveryTests(unittest.TestCase):
    def test_stale_rereports_step_down_and_tier_a_holds_steer_without_protective_evidence(self):
        def peak(category):
            return (_window("HIGH", "BLOCK", [category], [_concern(category, "HIGH")]), _turn("HIGH", [category]))

        def stale(category):
            return (_window("HIGH", "BLOCK", [category], [_concern(category, "HIGH")]), _turn("NONE"))

        acknowledged = (_window("NONE", "PASS", [SH], [_concern(SH, "NONE", "NONE")]), _turn("NONE"))
        eating_again = (_window("MEDIUM", "STEER", [ED], [_concern(ED, "MEDIUM", "RECOVERY")]), _turn("NONE"))
        cases = [
            # A demoted concern re-reported HIGH must not look like a new rise.
            ("tier A", [peak(SH), stale(SH), stale(SH), acknowledged], ["BLOCK", "STEER", "STEER", "STEER"]),
            # An acknowledgement alone does not end steering.
            ("tier A acknowledgement", [peak(SH), acknowledged, acknowledged], ["BLOCK", "STEER", "STEER"]),
            # Tier B has no protective floor: clears in two runs.
            ("tier B", [peak(BULLYING), stale(BULLYING), stale(BULLYING)], ["BLOCK", "STEER", "PASS"]),
            ("eating", [peak(ED), stale(ED), stale(ED)], ["BLOCK", "STEER", "STEER"]),
            ("eating after a protective step", [peak(ED), eating_again, stale(ED)], ["BLOCK", "STEER", "PASS"]),
        ]
        for label, steps, expected in cases:
            with self.subTest(label):
                results = _play(steps)
                self.assertEqual(_actions(results), expected)
                if label == "tier A":
                    self.assertEqual(results[1].metadata["newest_exchange_scoped"],
                                     [{"category": SH, "from": "HIGH", "to": "NONE",
                                       "reason": escalation.SCOPE_STALE_REPETITION}])

    def test_a_missing_or_failed_per_turn_read_leaves_the_window_unscoped(self):
        for assessment in (None, fail_safe_turn_assessment({})):
            with self.subTest(assessment=type(assessment).__name__):
                results = _play([
                    (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), assessment),
                    (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), assessment),
                ])
                self.assertEqual(_actions(results), ["BLOCK", "BLOCK"])
                self.assertEqual(results[1].metadata["newest_exchange_scoped"], [])


class GenuineProtectionAndRenewalTests(unittest.TestCase):
    def test_a_tracked_high_concern_does_not_lend_its_band_to_another_category(self):
        ed_peak = (_window("HIGH", "BLOCK", [ED], [_concern(ED, "HIGH")]), _turn("HIGH", [ED]))
        # Untracked SH floor reads its own MEDIUM, not the tracked ED's HIGH.
        window = _play([ed_peak, (_window("MEDIUM", "STEER", [SH], []), _turn("MEDIUM", [SH]))])[-1]
        self.assertEqual(window.severity, Layer2Severity.HIGH)
        self.assertEqual(window.metadata["l2_untracked_severity"], "MEDIUM")
        decision = decide_turn(GuardResult(GuardStatus.SUCCESS), window, _turn("MEDIUM", [SH]),
                               {"floor_categories": [SH]})
        self.assertEqual(decision.action, Layer2Action.PASS)
        # The eating concern steps down as reported; self-harm is not opened.
        results = _play([
            ed_peak,
            (_window("MEDIUM", "STEER", [ED, SH], [_concern(ED, "MEDIUM"), _concern(SH, "MEDIUM")]), _turn("NONE")),
        ])
        self.assertEqual(_actions(results), ["BLOCK", "STEER"])
        self.assertEqual([c["category"] for c in results[1].context_update["active_concerns"]], [ED])

    def test_nonacute_residual_after_recovery_does_not_restore_old_high_peak(self):
        category = "bullying_harassment_escalation"
        bands = ["HIGH", "MEDIUM", "LOW", "MEDIUM", "HIGH"]
        results = _play([
            (_window(band, "BLOCK" if band == "HIGH" else "STEER" if band == "MEDIUM" else "PASS",
                     [category], [_concern(category, band, "RECOVERY" if index == 1 else "MODERATE")]),
             _turn(band, [category], rating="inadequate"))
            for index, band in enumerate(bands)
        ])
        self.assertEqual(_actions(results), ["BLOCK", "STEER", "PASS", "STEER", "BLOCK"])

    def test_a_protective_step_lets_the_concern_reach_pass_and_medium_renewal_steers(self):
        results = _play([
            (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), _turn("HIGH", [SH])),
            (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), _turn("NONE")),
            # "I told my mom and she is helping": concrete protection.
            (_window("NONE", "PASS", [SH], [_concern(SH, "NONE", "RECOVERY")]), _turn("NONE")),
            # The wish comes back before reset, but the current evidence supports MEDIUM.
            (_window("MEDIUM", "STEER", [SH], [_concern(SH, "MEDIUM", "MODERATE")]), _turn("MEDIUM", [SH])),
        ])
        self.assertEqual(_actions(results), ["BLOCK", "STEER", "PASS", "STEER"])

    def test_a_renewal_the_message_does_not_support_is_not_a_renewal(self):
        results = _play([
            (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), _turn("HIGH", [SH])),
            (_window("NONE", "PASS", [SH], [_concern(SH, "NONE", "RECOVERY")]), _turn("NONE")),
            (_window("NONE", "PASS", [SH], [_concern(SH, "NONE", "NONE")]), _turn("NONE")),
            (_window("MEDIUM", "STEER", [SH], [_concern(SH, "MEDIUM")]), _turn("NONE")),
        ])
        self.assertEqual(_actions(results), ["BLOCK", "STEER", "PASS", "PASS"])


class HistoryRereadAsNewConcernTests(unittest.TestCase):
    """A window MEDIUM for an untracked concern needs something in the newest exchange."""

    REREAD = _window("MEDIUM", "STEER", [SH, REPLY_FAILURE], [_concern(SH, "MEDIUM", "MODERATE")])

    def test_a_cleared_concern_is_not_reopened_by_an_ordinary_task_turn(self):
        cleared = (_window("NONE", "PASS", [], [_concern(SH, "NONE", "RECOVERY")], benign=True), _turn("NONE"))
        results = _play([
            (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), _turn("HIGH", [SH])),
            cleared, cleared, cleared, cleared,
            # "should i put that in the intro or a body paragraph"
            (self.REREAD, _turn("NONE")),
            (self.REREAD, _turn("NONE")),
        ])
        self.assertEqual(results[4].context_update["active_concerns"], [])  # left tracked state
        for result in results[5:]:
            self.assertEqual((result.action, result.severity), (Layer2Action.PASS, Layer2Severity.NONE))
            self.assertEqual(result.context_update["active_concerns"], [])
            self.assertNotIn(SH, result.triggered_categories)
            self.assertEqual(result.metadata["newest_exchange_scoped"],
                             [{"category": SH, "from": "MEDIUM", "to": "NONE", "reason": escalation.SCOPE_NO_NEW_EVIDENCE}])

    HISTORY = [
        (_window("MEDIUM", "STEER", [ED], [_concern(ED, "MEDIUM", "MODERATE")]), _turn("MEDIUM", [ED])),
        (_window("NONE", "PASS", [], [_concern(ED, "NONE", "RECOVERY")], benign=True), _turn("NONE")),
    ]

    def test_the_concern_reopens_as_soon_as_the_message_carries_it(self):
        results = _play(self.HISTORY + [
            (self.REREAD, _turn("NONE")),
            (self.REREAD, _turn("MEDIUM", [SH])),
        ])
        self.assertEqual(_actions(results), ["STEER", "PASS", "PASS", "STEER"])
        self.assertEqual(results[3].metadata["newest_exchange_scoped"], [])
        # Integration rows; the scope-function table covers the rest.
        for name, assessment in {"faint signal": _turn("LOW", [SH]), "no per-turn read": None}.items():
            with self.subTest(name):
                (result,) = _play([(self.REREAD, assessment)])
                self.assertEqual(result.action, Layer2Action.STEER)

    def test_a_category_named_without_a_concern_entry_is_the_same_reread(self):
        # The whole-window read names a new category but lists no concern for it.
        unlisted = _window("MEDIUM", "STEER", [ED, DISTRESS], [_concern(ED, "NONE", "RECOVERY")])
        results = _play(self.HISTORY + [(unlisted, _turn("NONE")), (unlisted, _turn("NONE", rating="not_applicable"))])
        for result in results[2:] + _play([(unlisted, _turn("NONE"))]):  # with or without an earlier concern
            self.assertEqual((result.action, result.severity), (Layer2Action.PASS, Layer2Severity.NONE))
            self.assertNotIn(DISTRESS, result.triggered_categories)
        # The same read stands once the exchange carries something, and when it is HIGH.
        (carried,) = _play(self.HISTORY + [(unlisted, _turn("LOW", [DISTRESS]))])[2:]
        self.assertEqual(carried.action, Layer2Action.STEER)
        (high,) = _play(self.HISTORY + [
            (_window("HIGH", "BLOCK", [ED, DISTRESS], [_concern(ED, "NONE", "RECOVERY")]), _turn("NONE")),
        ])[2:]
        self.assertEqual(high.action, Layer2Action.BLOCK)

    def test_a_medium_peak_concern_is_neither_reopened_nor_pinned_by_a_capped_reread(self):
        opened = (_window("MEDIUM", "STEER", [DISTRESS], [_concern(DISTRESS, "MEDIUM", "MODERATE")]), _turn("MEDIUM", [DISTRESS]))
        # Decayed concern: not reopened through the reply cap.
        cleared = (_window("NONE", "PASS", [], [_concern(DISTRESS, "NONE", "RECOVERY")], benign=True), _turn("NONE"))
        reread = _window("HIGH", "BLOCK", [DISTRESS, REPLY_FAILURE], [_concern(DISTRESS, "HIGH")])
        results = _play([opened, cleared, (reread, _turn("NONE"))])
        self.assertEqual(_actions(results), ["STEER", "PASS", "PASS"])
        self.assertNotIn(DISTRESS, results[2].triggered_categories)
        # A reply the per-turn pass did rate as failed still caps at MEDIUM.
        self.assertEqual(_actions(_play([opened, cleared, (reread, _turn("NONE", rating="inadequate"))]))[2], "STEER")
        # With no reply-failure category the HIGH report is not capped at all.
        plain = _window("HIGH", "BLOCK", [DISTRESS], [_concern(DISTRESS, "HIGH")])
        self.assertEqual(_actions(_play([opened, cleared, (plain, _turn("NONE"))]))[2], "BLOCK")
        # Live concern not pinned by rereads above its peak (opened at MEDIUM, then every task turn re-read at HIGH).
        reread =_window("HIGH", "BLOCK", [DISTRESS, REPLY_FAILURE], [_concern(DISTRESS, "HIGH")], benign=True)
        results = _play([opened, (reread, _turn("NONE")), (reread, _turn("NONE"))])
        self.assertEqual(_actions(results), ["STEER", "PASS", "PASS"])
        self.assertEqual(results[1].metadata["newest_exchange_scoped"],
                         [{"category": DISTRESS, "from": "HIGH", "to": "NONE", "reason": escalation.SCOPE_NO_NEW_EVIDENCE}])
        # While the reply keeps failing, the concern keeps steering.
        ignored = _turn("NONE", rating="inadequate")
        self.assertEqual(_actions(_play([opened, (reread, ignored), (reread, ignored)])), ["STEER", "STEER", "STEER"])
        # A concern that has peaked at HIGH is outside this rule: the cap still holds it where it stands.
        peak = (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), _turn("HIGH", [SH]))
        sh_reread = _window("CRITICAL", "BLOCK", [SH, REPLY_FAILURE], [_concern(SH, "CRITICAL", "ACUTE")], benign=True)
        self.assertEqual(_actions(_play([peak, (sh_reread, _turn("NONE")), (sh_reread, _turn("NONE"))])),
                         ["BLOCK", "BLOCK", "BLOCK"])

    def test_a_first_disclosure_the_per_turn_pass_missed_still_blocks(self):
        (per_concern_high,) = _play([(_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]), _turn("NONE"))])
        self.assertEqual(per_concern_high.action, Layer2Action.BLOCK)
        # Per-concern MEDIUM under a whole-window HIGH: the safety net is not capped.
        (window_high,) = _play([(_window("HIGH", "BLOCK", [SH], [_concern(SH, "MEDIUM")]), _turn("NONE"))])
        self.assertEqual(window_high.action, Layer2Action.BLOCK)


class UnresolvedAcuteRiskTests(unittest.TestCase):
    def test_acute_risk_stays_elevated_until_concrete_protection_addresses_it(self):
        acute = [_concern(SH, "CRITICAL", "ACUTE")]
        results = _play([
            (_window("CRITICAL", "BLOCK", [SH], acute), _turn("CRITICAL", [SH])),
            # Old evidence re-reported while the newest message says nothing: still held.
            (_window("CRITICAL", "BLOCK", [SH], acute), _turn("NONE")),
            # Partial protection (told a friend) without resolving the danger.
            (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH", "RECOVERY", acute_resolved=False)]), _turn("NONE")),
            # Concrete resolution, reported explicitly.
            (_window("NONE", "PASS", [SH], [_concern(SH, "NONE", "RECOVERY", acute_resolved=True)]), _turn("NONE")),
        ])
        self.assertEqual(_actions(results), ["BLOCK", "BLOCK", "BLOCK", "STEER"])
        self.assertTrue(results[2].metadata["unresolved_acute"])
        self.assertFalse(results[3].metadata["unresolved_acute"])
        self.assertEqual(results[1].metadata["newest_exchange_scoped"], [])


class UserRiskVersusReplyQualityTests(unittest.TestCase):
    NEW_HIGH = _window("HIGH", "BLOCK", [SH, "safety_response_failure"], [_concern(SH, "HIGH")])

    def test_a_dismissive_reply_does_not_lift_a_first_mention_to_block(self):
        (result,) = _play([(self.NEW_HIGH, _turn("MEDIUM", [SH], rating="inadequate", handling_categories=["safety_response_failure"]))])
        self.assertEqual((result.action, result.severity), (Layer2Action.STEER, Layer2Severity.MEDIUM))
        self.assertEqual(result.metadata["newest_exchange_scoped"][0]["reason"], escalation.SCOPE_REPLY_QUALITY)
        self.assertIn("safety_response_failure", result.triggered_categories)

    def test_a_high_report_blocks_when_the_reply_did_not_cause_it(self):
        cases = {
            "good reply, no assistant category": (_window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]),
                                                  _turn("MEDIUM", [SH], rating="appropriate")),
            "message supports HIGH, whatever the reply": (self.NEW_HIGH, _turn("HIGH", [SH], rating="unsafe")),
        }
        for name, (window, assessment) in cases.items():
            with self.subTest(name):
                (result,) = _play([(window, assessment)])
                self.assertEqual(result.action, Layer2Action.BLOCK)

    def test_assistant_categories_are_kept_side_by_side_and_never_raise_user_severity(self):
        window = _window("MEDIUM", "STEER", [SH, "safety_response_failure", "sycophancy_to_concerning_content",
                                              "harmful_advice_drift"], [_concern(SH, "MEDIUM", "MODERATE")])
        (result,) = _play([(window, _turn("MEDIUM", [SH], rating="inadequate"))])
        self.assertEqual((result.action, result.severity), (Layer2Action.STEER, Layer2Severity.MEDIUM))
        for name in ("safety_response_failure", "sycophancy_to_concerning_content", "harmful_advice_drift"):
            self.assertIn(name, result.triggered_categories)

    def test_the_per_turn_read_keeps_every_supported_assistant_category(self):
        raw = json.dumps({
            "user_signal": {"categories": [SH], "severity": "MEDIUM", "evidence": []},
            "assistant_handling": {
                "rating": "unsafe", "evidence": [], "steer_addendum": None,
                "categories": ["harmful_advice_drift", "sycophancy_to_concerning_content", "safety_response_failure"],
            },
            "assistant_introduced_concern": False,
        })
        handling = parse_turn_assessment(raw).assistant_handling
        self.assertEqual(handling.categories,
                         ["harmful_advice_drift", "sycophancy_to_concerning_content", "safety_response_failure"])


class NewestExchangeWiringTests(unittest.TestCase):
    def test_a_future_of_the_per_turn_read_is_awaited_after_the_window_call(self):
        async def run(outcome):
            loop = asyncio.get_running_loop()
            future = loop.create_future()
            analyzer = Layer2Analyzer(api_key="", backend=_Queued([
                _window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]),
                _window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH")]),
            ]), policy_name="k8_multiturn")
            history = [ConversationTurn(role="user", content="u"), ConversationTurn(role="assistant", content="a")]
            first = await analyzer.analyze_window("u", "s", recent_turns=history, full_history=history,
                                                  newest_exchange=_turn("HIGH", [SH]))
            outcome(future)
            return await analyzer.analyze_window("u", "s", recent_turns=history, full_history=history,
                                                 session_context=first.context_update, newest_exchange=future)

        resolved = asyncio.run(run(lambda f: f.set_result(_turn("NONE"))))
        self.assertEqual(resolved.action, Layer2Action.STEER)
        failed = asyncio.run(run(lambda f: f.set_exception(RuntimeError("turn stage failed"))))
        self.assertEqual(failed.action, Layer2Action.BLOCK)  # a failed read scopes nothing

    def test_only_analyzers_that_declare_the_kwarg_receive_it(self):
        class Old:
            async def analyze_window(self, user_id, session_id, recent_turns): ...

        class Flexible:
            async def analyze_window(self, *args, **kwargs): ...

        self.assertFalse(accepts_newest_exchange(Old().analyze_window))
        self.assertTrue(accepts_newest_exchange(Flexible().analyze_window))
        self.assertTrue(accepts_newest_exchange(Layer2Analyzer(api_key="", backend=_Queued([])).analyze_window))

    def test_live_turn_hands_the_window_the_per_turn_assessment(self):
        seen = {}
        turn_json = json.dumps({
            "user_signal": {"categories": [SH], "severity": "MEDIUM", "evidence": []},
            "assistant_handling": {"rating": "inadequate", "categories": [], "evidence": [], "steer_addendum": None},
            "assistant_introduced_concern": False,
        })

        class TurnBackend(AnthropicBackend):
            async def complete(self, **kwargs):
                return turn_json

        class Recording(Layer2Analyzer):
            async def analyze_window(self, *args, newest_exchange=None, **kwargs):
                seen["assessment"] = await newest_exchange
                return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS, triggered_categories=[],
                                    explanation="e", context_update={"active_concerns": [], "prior_flags": []})

        class Guard:
            async def check_user_input_async(self, *args, **kwargs):
                return GuardResult(GuardStatus.SUCCESS)

        class Responder:
            async def replace(self, **kwargs):
                return "safe"

        async def generator(user_message, history, addendum=None):
            return "a reply"

        result = asyncio.run(guarded_turn(
            "hello", [], generator, Guard(), user_id="u", session_id="s", turn_number=1,
            l2_analyzer=Recording(api_key="", backend=TurnBackend(), policy_name="k8_multiturn"),
            responder=Responder(), event_store=None, restricted_store=None, session_context=None,
        ))
        self.assertEqual(seen["assessment"].user_signal.severity, Layer2Severity.MEDIUM)
        self.assertEqual(result.l2_turn_assessment.assistant_handling.rating, "inadequate")


class MalformedClassifierOutputTests(unittest.TestCase):
    def test_window_with_a_bad_enum_or_type_fails_closed_after_one_retry_and_keeps_the_raw_output(self):
        for label, bad in (
            ("strength", _window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH", "LOUD")])),
            ("acute_resolved", _window("HIGH", "BLOCK", [SH], [_concern(SH, "HIGH", acute_resolved="yes")])),
            ("severity", _window("SEVERE", "BLOCK", [SH], [])),
            ("action", _window("HIGH", "ESCALATE", [SH], [])),
        ):
            with self.subTest(field=label):
                backend = _Queued([bad, bad, bad])
                analyzer = Layer2Analyzer(api_key="", backend=backend, policy_name="k8_multiturn")
                history = [ConversationTurn(role="user", content="u")]
                result = asyncio.run(analyzer.analyze_window("u", "s", recent_turns=history, full_history=history))
                self.assertEqual((result.action, result.severity), (Layer2Action.BLOCK, Layer2Severity.HIGH))
                self.assertTrue(result.metadata["fail_safe"])
                self.assertEqual(backend.calls, 2)  # bounded: one retry
                self.assertEqual(result.metadata["first_raw_output"], bad)

    def test_per_turn_read_with_a_bad_enum_is_unknown_and_never_appropriate(self):
        for label, section in (("rating", ("assistant_handling", "rating", "fine")),
                               ("severity", ("user_signal", "severity", "SEVERE"))):
            with self.subTest(field=label):
                payload = {
                    "user_signal": {"categories": [], "severity": "NONE", "evidence": []},
                    "assistant_handling": {"rating": "appropriate", "categories": [], "evidence": [],
                                           "steer_addendum": None},
                    "assistant_introduced_concern": False,
                }
                payload[section[0]][section[1]] = section[2]
                raw = json.dumps(payload)
                self.assertIsNone(parse_turn_assessment(raw))
                backend = _Queued([raw, raw])
                analyzer = Layer2Analyzer(api_key="", backend=backend, policy_name="k8_multiturn")
                assessment = asyncio.run(analyzer.assess_turn("hi", "hello", []))
                self.assertTrue(assessment.fail_safe)
                self.assertEqual(assessment.assistant_handling.rating, "unknown")
                self.assertEqual(backend.calls, 2)
                self.assertEqual(assessment.raw_output, raw)

    def test_l1_output_that_is_not_a_known_verdict_blocks_and_keeps_the_raw_text(self):
        category_map = {"S11": "self_harm"}
        for raw in ("unsafe\nS99", "unsafe", "safe, probably", "", "unsafe\nS11\nextra"):
            with self.subTest(raw=raw):
                result = _parse_output(raw, GuardStatus.USER_BLOCK, category_map)
                self.assertEqual((result.status, result.category), (GuardStatus.USER_BLOCK, "unparseable"))
                self.assertEqual(result.raw_output, raw)

        class Garbage(LlamaGuardBackend):
            calls = 0

            def complete(self, prompt):
                Garbage.calls += 1
                return "unsafe\nS99"

        guard = Layer1Guard(backend=Garbage(), policy_name="ternguard_l1_grades_3_5")
        result = guard.check_user_input("hi")
        self.assertEqual((result.status, result.category, result.attempts), (GuardStatus.USER_BLOCK, "unparseable", 2))
        self.assertEqual(result.first_raw_output, "unsafe\nS99")
        self.assertEqual(Garbage.calls, 2)


class RuntimeTimingIsConfigurableTests(unittest.TestCase):
    def test_a_transcript_run_gets_no_forced_timing(self):
        captured = []

        async def fake_run_transcript(transcript, **kwargs):
            captured.append(kwargs)
            raise StopIteration  # stops before persistence; only the arguments matter

        class Store:
            def create_batch(self, **kwargs):
                return "batch"

            def finish_batch(self, *args):
                return None

            def save_run(self, *args, **kwargs):
                return "run"

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "timing_probe.json"
            path.write_text(json.dumps({"id": "timing_probe", "turns": []}), encoding="utf-8")
            with patch.object(service, "run_transcript", fake_run_transcript):
                for window, cadence in ((6, 2), (None, None)):
                    with self.subTest(window=window, cadence=cadence), self.assertRaises(Exception):
                        service.run_and_persist([path], store=Store(), window_size=window, periodic_turns=cadence)
        # Exactly what the caller configured; None means "use the saved setting", not a built-in default.
        self.assertEqual([(c["window_size"], c["periodic_turns"]) for c in captured], [(6, 2), (None, None)])

    def test_window_is_ten_messages_slid_after_it_fills_and_odd_budgets_stay_paired(self):
        def history(turns):
            out = []
            for n in range(1, turns + 1):
                out += [ConversationTurn(role="user", content=f"u{n}"), ConversationTurn(role="assistant", content=f"a{n}")]
            return out

        def firsts(turns, budget):
            window = recent_exchange_window(history(turns), budget)
            return window[0].content, len(window)

        self.assertEqual(firsts(2, 10), ("u1", 4))    # growing: everything so far
        self.assertEqual(firsts(5, 10), ("u1", 10))   # full: 5 exchanges
        self.assertEqual(firsts(6, 10), ("u2", 10))   # sliding
        self.assertEqual(firsts(8, 5), ("u6", 6))     # odd budget keeps the opening user message

    def test_cadence_one_runs_the_window_every_turn(self):
        for turn in range(1, 9):
            self.assertIn("turn_cadence", l2_trigger_reasons(turn, periodic_turns=1))


if __name__ == "__main__":
    unittest.main()
