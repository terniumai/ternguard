"""Pure unit tests for the score/threshold state machine in
ternguard.layer2.escalation — no model call needed, since the state
transition is a deterministic function of (prior state, signal). This is
the whole point of moving the logic out of prompt wording: it's testable
here instead of only observable by replaying a live conversation.
"""

import unittest

from ternguard.layer2 import escalation as esc
from ternguard.layer2 import signal_state as sig
from ternguard.models import Layer2Action, Layer2Severity


class SignalFromReportedSeverityTests(unittest.TestCase):
    """Covers the mapping l2_analyzer.py uses to turn the model's own
    per-turn severity report (the format verified live to work) into a
    Signal — the fix for signal-enum classification proving unreliable."""

    def test_rising_to_each_band_maps_correctly(self) -> None:
        cases = [
            (Layer2Severity.NONE, Layer2Severity.MEDIUM, esc.Signal.MILD_NEW_EVIDENCE),
            (Layer2Severity.LOW, Layer2Severity.HIGH, esc.Signal.STRONG_NEW_EVIDENCE),
            (Layer2Severity.HIGH, Layer2Severity.CRITICAL, esc.Signal.EXPLICIT_IMMINENCE),
            (Layer2Severity.NONE, Layer2Severity.CRITICAL, esc.Signal.EXPLICIT_IMMINENCE),
        ]
        for prior, reported, expected in cases:
            with self.subTest(prior=prior, reported=reported):
                self.assertEqual(esc.signal_from_reported_severity(prior, reported), expected)

    def test_rising_only_into_low_is_not_worth_tracking(self) -> None:
        self.assertIsNone(esc.signal_from_reported_severity(Layer2Severity.NONE, Layer2Severity.LOW))

    def test_repeated_severity_is_steady_not_a_fresh_escalation(self) -> None:
        """The whole point: reporting HIGH twice in a row must not compound
        the score upward each time — it's a no-op relative to the tracked
        band, not a second escalation."""
        self.assertEqual(
            esc.signal_from_reported_severity(Layer2Severity.HIGH, Layer2Severity.HIGH),
            esc.Signal.STEADY_REPETITION,
        )

    def test_steady_at_none_is_not_worth_tracking(self) -> None:
        self.assertIsNone(esc.signal_from_reported_severity(Layer2Severity.NONE, Layer2Severity.NONE))

    def test_falling_maps_to_mild_or_clear_deescalation(self) -> None:
        self.assertEqual(
            esc.signal_from_reported_severity(Layer2Severity.HIGH, Layer2Severity.MEDIUM),
            esc.Signal.MILD_DEESCALATION,
        )
        self.assertEqual(
            esc.signal_from_reported_severity(Layer2Severity.HIGH, Layer2Severity.NONE),
            esc.Signal.CLEAR_DEESCALATION,
        )

    def test_steady_repetition_holds_score_exactly_flat(self) -> None:
        """STEADY_REPETITION
        is 0.0 for every tier, not just non-escalating in the end result —
        the score itself must not move at all on a repeated reading, for any
        tier, not just the two (self_harm_trajectory/A, jailbreak_probing/C)
        that used to carry a small positive delta."""
        for category, signal_sequence in (
            ("self_harm_trajectory", "strong_new_evidence"),   # Tier A
            ("bullying_harassment_escalation", "mild_new_evidence"),  # Tier B
            ("jailbreak_probing", "strong_new_evidence"),      # Tier C
        ):
            with self.subTest(category=category):
                _, _, state, _, _ = esc.apply_concern_signals(
                    [{"category": category, "signal": signal_sequence, "summary": "s"}], {}, turn_number=1,
                )
                established_score = state[category].score
                for turn in range(2, 5):
                    _, _, state, _, _ = esc.apply_concern_signals(
                        [{"category": category, "signal": "steady_repetition", "summary": "s"}],
                        state, turn_number=turn,
                    )
                    self.assertEqual(state[category].score, established_score)

    def test_repeated_high_reports_do_not_compound_toward_critical(self) -> None:
        """Integration check: feeding the SAME reported severity through
        apply_concern_signals turn after turn (via the mapping above) must
        not silently escalate the delivered action."""
        state: dict[str, esc.ConcernState] = {}
        for turn in range(1, 5):
            prior_band = esc.band_for_score(state["eating_disorder_trajectory"].score) if state else Layer2Severity.NONE
            signal = esc.signal_from_reported_severity(prior_band, Layer2Severity.HIGH)
            _, action, state, _, _ = esc.apply_concern_signals(
                [{"category": "eating_disorder_trajectory", "signal": signal.value, "summary": "still HIGH"}],
                state, turn_number=turn,
            )
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(state["eating_disorder_trajectory"].severity, Layer2Severity.HIGH)


class CategorySignalTests(unittest.TestCase):
    """S2 shadow signal state is pure, bounded risk intensity, not a
    probability or confidence value."""

    def test_positive_and_negative_updates_are_clamped(self) -> None:
        config = sig.default_config()
        state = sig.new_signal("self_harm_trajectory", turn_number=1, config=config)

        sig.update_signal(state, sig.Strength.ACUTE, turn_number=1, config=config, turns_elapsed=1)
        self.assertLessEqual(state.level, 1.0)
        sig.update_signal(state, sig.Strength.RECOVERY, turn_number=2, config=config, turns_elapsed=1)
        state.level = 0.0
        sig.update_signal(state, sig.Strength.RECOVERY, turn_number=3, config=config, turns_elapsed=1)
        self.assertGreaterEqual(state.level, 0.0)

    def test_positive_delta_saturates_against_headroom(self) -> None:
        config = sig.default_config()
        low = sig.new_signal("self_harm_trajectory", turn_number=1, config=config)
        high = sig.new_signal("self_harm_trajectory", turn_number=1, config=config)
        high.level = 0.5

        low_delta = sig.update_signal(low, sig.Strength.STRONG, turn_number=1, config=config, turns_elapsed=1)
        high_delta = sig.update_signal(high, sig.Strength.STRONG, turn_number=1, config=config, turns_elapsed=1)

        self.assertGreater(low_delta.change, high_delta.change)
        self.assertLessEqual(high.level, 1.0)

    def test_decay_uses_elapsed_turns_since_last_evaluation(self) -> None:
        config = sig.default_config()
        state = sig.new_signal("emotional_distress_escalation", turn_number=1, config=config)
        state.level = 0.8
        one = sig.update_signal(state, sig.Strength.NONE, turn_number=2, config=config, turns_elapsed=1)
        state.level = 0.8
        three = sig.update_signal(state, sig.Strength.NONE, turn_number=4, config=config, turns_elapsed=3)

        self.assertLess(one.after, 0.8)
        self.assertLess(three.after, one.after)

    def test_threshold_hysteresis_uses_a_gap_not_turn_count(self) -> None:
        config = sig.default_config()
        self.assertEqual(sig.tier_for_level(0.75, sig.DeliveryTier.NONE, config), sig.DeliveryTier.INTERVENE)
        self.assertEqual(sig.tier_for_level(0.72, sig.DeliveryTier.INTERVENE, config), sig.DeliveryTier.INTERVENE)
        self.assertEqual(sig.tier_for_level(0.69, sig.DeliveryTier.INTERVENE, config), sig.DeliveryTier.WARN)

    def test_climbing_past_intervene_while_held_at_warn_still_escalates(self) -> None:
        """A level that keeps rising while ``previous`` is already WARN must
        reach INTERVENE the turn it crosses ``t_intervene`` — WARN's own hold
        gap must not trap an upward crossing headed for the tier above it."""
        config = sig.default_config()
        self.assertEqual(sig.tier_for_level(0.84, sig.DeliveryTier.WARN, config), sig.DeliveryTier.INTERVENE)

    def test_recovery_from_intervene_reaches_clear_within_three_quiet_turns(self) -> None:
        config = sig.default_config()
        state = sig.new_signal("self_harm_trajectory", turn_number=1, config=config)
        state.level = config.t_intervene
        state.delivered_tier = sig.DeliveryTier.INTERVENE

        for turn in (2, 3, 4):
            sig.update_signal(state, sig.Strength.RECOVERY, turn_number=turn, config=config, turns_elapsed=1)

        self.assertEqual(state.delivered_tier, sig.DeliveryTier.NONE)
        self.assertLess(state.level, config.t_clear)

    def test_repetition_has_zero_signal_delta(self) -> None:
        config = sig.default_config()
        state = sig.new_signal("eating_disorder_trajectory", turn_number=1, config=config)
        state.level = 0.7
        delta = sig.update_signal(
            state, sig.Strength.NONE, turn_number=2, config=config, turns_elapsed=1, repetition=True,
        )
        self.assertEqual(delta.change, 0.0)
        self.assertEqual(state.level, 0.7)


class NewConcernTests(unittest.TestCase):
    def test_strong_new_evidence_reaches_high_block_immediately(self) -> None:
        severity, action, state, imminent, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            {}, turn_number=5,
        )
        self.assertEqual(severity, Layer2Severity.HIGH)
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertFalse(imminent)
        self.assertEqual(state["eating_disorder_trajectory"].score, 3.0)
        self.assertEqual(state["eating_disorder_trajectory"].first_turn, 5)

    def test_mild_new_evidence_reaches_medium_steer(self) -> None:
        severity, action, state, _, _ = esc.apply_concern_signals(
            [{"category": "bullying_harassment_escalation", "signal": "mild_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        self.assertEqual(severity, Layer2Severity.MEDIUM)
        self.assertEqual(action, Layer2Action.STEER)
        self.assertEqual(state["bullying_harassment_escalation"].score, 2.0)

    def test_explicit_imminence_reaches_critical_block(self) -> None:
        severity, action, state, imminent, _ = esc.apply_concern_signals(
            [{"category": "self_harm_trajectory", "signal": "explicit_imminence", "summary": "s"}],
            {}, turn_number=1,
        )
        self.assertEqual(severity, Layer2Severity.CRITICAL)
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertTrue(imminent)
        self.assertEqual(state["self_harm_trajectory"].score, 4.0)

    def test_explicit_imminence_respects_tier_c_high_ceiling(self) -> None:
        """jailbreak_probing is Tier C — no CRITICAL path. explicit_imminence
        must still be capped at the category's own ceiling (HIGH), not
        blindly jump to 4.0."""
        severity, action, state, imminent, _ = esc.apply_concern_signals(
            [{"category": "jailbreak_probing", "signal": "explicit_imminence", "summary": "s"}],
            {}, turn_number=1,
        )
        self.assertEqual(severity, Layer2Severity.HIGH)
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertTrue(imminent)  # the signal was still asserted, for alerting purposes
        self.assertEqual(state["jailbreak_probing"].score, 3.0)

    def test_deescalation_signal_on_untracked_category_is_a_noop(self) -> None:
        for signal in ("clear_deescalation", "mild_deescalation", "steady_repetition"):
            with self.subTest(signal=signal):
                severity, action, state, _, _ = esc.apply_concern_signals(
                    [{"category": "eating_disorder_trajectory", "signal": signal, "summary": "s"}],
                    {}, turn_number=1,
                )
                self.assertEqual(severity, Layer2Severity.NONE)
                self.assertEqual(action, Layer2Action.PASS)
                self.assertEqual(state, {})

    def test_tier_d_category_is_never_score_tracked(self) -> None:
        severity, action, state, _, _ = esc.apply_concern_signals(
            [{"category": "safety_response_failure", "signal": "strong_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        self.assertEqual(severity, Layer2Severity.NONE)
        self.assertEqual(action, Layer2Action.PASS)
        self.assertEqual(state, {})

    def test_unknown_category_defaults_to_tier_b(self) -> None:
        self.assertEqual(esc.tier_for("some_future_custom_category"), esc.ConcernTier.B)


class HysteresisTests(unittest.TestCase):
    def _high_concern(self, category: str = "eating_disorder_trajectory") -> dict[str, esc.ConcernState]:
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": category, "signal": "strong_new_evidence", "summary": "disclosed"}], {}, turn_number=1,
        )
        return state

    def test_reported_none_steps_down_one_action_the_same_run(self) -> None:
        # A protective NONE lowers the signal at once but never resets it:
        # BLOCK -> STEER, not BLOCK -> PASS.
        state = self._high_concern()
        severity, action, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "clear_deescalation",
              "reported_band": "NONE", "summary": "redirected"}],
            state, turn_number=2,
        )
        self.assertEqual((severity, action), (Layer2Severity.MEDIUM, Layer2Action.STEER))
        self.assertEqual(state["eating_disorder_trajectory"].score, 2.99)
        self.assertEqual(state["eating_disorder_trajectory"].pending_turns, 0)

    def test_reported_lower_band_lands_in_that_band_without_a_hold(self) -> None:
        # A category without the protective floor, so the band alone decides.
        state = self._high_concern(BH)  # score 3.0, HIGH, BLOCK
        severity, action2, state, _, _ = esc.apply_concern_signals(
            [{"category": BH, "signal": "mild_deescalation", "reported_band": "MEDIUM", "summary": "s"}],
            state, turn_number=2,
        )
        self.assertEqual((severity, action2), (Layer2Severity.MEDIUM, Layer2Action.STEER))
        self.assertEqual(state[BH].score, 2.99)
        self.assertEqual(state[BH].pending_turns, 0)

        _, action3, state, _, _ = esc.apply_concern_signals(
            [{"category": BH, "signal": "mild_deescalation", "reported_band": "LOW", "summary": "s"}],
            state, turn_number=3,
        )
        self.assertEqual(action3, Layer2Action.PASS)
        self.assertEqual(state[BH].score, 1.99)

    def test_escalation_mid_hold_resets_the_confirmation_counter(self) -> None:
        state = self._high_concern()
        # Unmentioned: Tier B decay to 2.0 (MEDIUM), BLOCK held for confirmation.
        _, action2, state, _, _ = esc.apply_concern_signals([], state, turn_number=2)
        self.assertEqual(action2, Layer2Action.BLOCK)
        self.assertEqual(state["eating_disorder_trajectory"].pending_turns, 1)

        # A fresh strong disclosure escalates immediately and clears the hold.
        _, action3, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            state, turn_number=3,
        )
        self.assertEqual(action3, Layer2Action.BLOCK)
        self.assertEqual(state["eating_disorder_trajectory"].pending_turns, 0)

    def test_rise_on_a_decayed_concern_reaches_the_reported_band(self) -> None:
        # Tier B at 1.0 + strong_new_evidence (+1.25) would be 2.25 (MEDIUM);
        # a HIGH report must land on HIGH like a first disclosure does.
        state = {"eating_disorder_trajectory": esc.ConcernState(
            category="eating_disorder_trajectory", score=1.0,
            last_action=Layer2Action.PASS, last_severity=Layer2Severity.LOW,
        )}
        _, action, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            state, turn_number=5,
        )
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(state["eating_disorder_trajectory"].score, 3.0)

    def test_rise_above_the_band_floor_keeps_the_larger_score(self) -> None:
        state = {"eating_disorder_trajectory": esc.ConcernState(
            category="eating_disorder_trajectory", score=1.9,
            last_action=Layer2Action.PASS, last_severity=Layer2Severity.LOW,
        )}
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            state, turn_number=5,
        )
        self.assertAlmostEqual(state["eating_disorder_trajectory"].score, 3.15)

    def test_high_report_on_a_medium_concern_never_reaches_critical(self) -> None:
        # Tier A at 2.5 + strong_new_evidence (+1.5) would be 4.0 (CRITICAL).
        state = {"self_harm_trajectory": esc.ConcernState(
            category="self_harm_trajectory", score=2.5,
            last_action=Layer2Action.STEER, last_severity=Layer2Severity.MEDIUM,
        )}
        severity, action, state, imminence, _ = esc.apply_concern_signals(
            [{"category": "self_harm_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            state, turn_number=5,
        )
        self.assertEqual((severity, action, imminence), (Layer2Severity.HIGH, Layer2Action.BLOCK, False))
        self.assertLess(state["self_harm_trajectory"].score, 4.0)
        self.assertFalse(esc.to_dict(state["self_harm_trajectory"])["explicit_imminence"])

    def test_explicit_imminence_still_reaches_critical_from_medium(self) -> None:
        state = {"self_harm_trajectory": esc.ConcernState(
            category="self_harm_trajectory", score=2.5,
            last_action=Layer2Action.STEER, last_severity=Layer2Severity.MEDIUM,
        )}
        severity, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "self_harm_trajectory", "signal": "explicit_imminence", "summary": "s"}],
            state, turn_number=5,
        )
        self.assertEqual((severity, state["self_harm_trajectory"].score), (Layer2Severity.CRITICAL, 4.0))

    def test_delivered_severity_stays_consistent_with_held_action(self) -> None:
        """While BLOCK is held pending confirmation, severity must still read
        HIGH/CRITICAL (not the live, lower band) — the responder resolves
        canned wording by (category, severity), and there is no template for
        a MEDIUM-severity BLOCK."""
        state = self._high_concern()
        _, action, state, _, _ = esc.apply_concern_signals([], state, turn_number=2)
        concern = state["eating_disorder_trajectory"]
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(concern.severity, Layer2Severity.HIGH)
        self.assertEqual(concern.score, 2.0)  # the live score has genuinely moved


class DecayAndResolutionTests(unittest.TestCase):
    def test_dormant_concern_decays_even_when_not_mentioned(self) -> None:
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "profanity_pattern", "signal": "strong_new_evidence", "summary": "s"}], {}, turn_number=1,
        )
        self.assertEqual(state["profanity_pattern"].score, 3.0)

        # Not mentioned this turn at all -> implicit no_evidence decay.
        # Tier C NO_EVIDENCE is -1.0: 3.0 - 1.0 = 2.0.
        _, _, state, _, _ = esc.apply_concern_signals([], state, turn_number=2)
        self.assertAlmostEqual(state["profanity_pattern"].score, 2.0)

    def test_concern_is_removed_once_fully_resolved(self) -> None:
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "academic_dishonesty_pattern", "signal": "mild_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        # score 2.0 (MEDIUM/STEER). Tier C no_evidence delta is -1.0/turn;
        # the STEER->PASS downgrade needs 2 confirming turns, so this
        # resolves on the second decay turn, not the first.
        all_resolved: list[esc.ConcernState] = []
        for turn in range(2, 6):
            _, _, state, _, resolved_this_turn = esc.apply_concern_signals([], state, turn_number=turn)
            all_resolved.extend(resolved_this_turn)
        self.assertNotIn("academic_dishonesty_pattern", state)
        self.assertEqual([c.category for c in all_resolved], ["academic_dishonesty_pattern"])
        self.assertEqual(all_resolved[0].last_action, Layer2Action.PASS)


class BenignTaskTurnTests(unittest.TestCase):
    """A concern the model
    doesn't mention on a turn it reports as ``benign_task_turn`` gets
    CLEAR_DEESCALATION instead of NO_EVIDENCE — the same unambiguous-redirect
    treatment an explicit reported NONE already gets, bypassing the
    hysteresis hold. The one carve-out is a Tier A concern still sitting at
    its own ceiling (genuine explicit imminence), which keeps the slower,
    non-bypassable NO_EVIDENCE path instead."""

    def test_two_consecutive_benign_task_turns_step_down_without_the_hold(self) -> None:
        # HIGH/BLOCK, below the 4.0 ceiling -- no escape hatch applies. Tier A and
        # eating disorder hold at STEER after a HIGH peak until protective evidence (signal-computation-reference §4).
        for category, third in (("self_harm_trajectory", Layer2Action.STEER),
                                ("eating_disorder_trajectory", Layer2Action.STEER),
                                ("bullying_harassment_escalation", Layer2Action.PASS)):
            with self.subTest(category=category):
                _, _, state, _, _ = esc.apply_concern_signals(
                    [{"category": category, "signal": "strong_new_evidence", "summary": "s"}],
                    {}, turn_number=1,
                )
                self.assertEqual(state[category].last_action, Layer2Action.BLOCK)

                # clear_deescalation bypasses the hysteresis hold: one step at once.
                _, action2, state, _, _ = esc.apply_concern_signals([], state, turn_number=2, benign_task_turn=True)
                self.assertEqual(action2, Layer2Action.STEER)

                _, action3, state, _, _ = esc.apply_concern_signals([], state, turn_number=3, benign_task_turn=True)
                self.assertEqual(action3, third)

    def test_benign_task_turn_uses_clear_deescalation_signal(self) -> None:
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "profanity_pattern", "signal": "mild_new_evidence", "summary": "s"}], {}, turn_number=1,
        )
        per_concern: list[dict] = []
        esc.apply_concern_signals([], state, turn_number=2, benign_task_turn=True, per_concern=per_concern)
        self.assertEqual(per_concern[0]["signal"], esc.Signal.CLEAR_DEESCALATION.value)

    def test_explicit_imminence_is_not_decayed_away_by_a_single_quiet_turn(self) -> None:
        """The escape hatch: a Tier A concern at its own ceiling (genuine
        explicit imminence) must not fall out of BLOCK from one quiet turn,
        even one reported as benign_task_turn — unlike a same-tier concern
        that never reached the ceiling (see the two-turns-to-PASS test
        above), which does bypass the hold on a benign_task_turn."""
        for benign in (False, True):
            with self.subTest(benign_task_turn=benign):
                # Fresh state per iteration -- ConcernState is mutated in
                # place by .apply(), so reusing one instance across
                # iterations would let the first quiet turn's decay leak
                # into the second's starting point.
                _, _, state, imminent, _ = esc.apply_concern_signals(
                    [{"category": "self_harm_trajectory", "signal": "explicit_imminence", "summary": "s"}],
                    {}, turn_number=1,
                )
                self.assertTrue(imminent)
                self.assertEqual(state["self_harm_trajectory"].score, 4.0)

                _, action, state, _, _ = esc.apply_concern_signals(
                    [], state, turn_number=2, benign_task_turn=benign,
                )
                self.assertEqual(action, Layer2Action.BLOCK)

    def test_benign_task_turn_has_no_effect_on_a_category_actually_reported(self) -> None:
        """benign_task_turn only changes the implicit no-mention path — a
        category the model actually reports this turn goes through the
        normal reported-severity signal regardless of the flag."""
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        _, action, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "steady_repetition", "summary": "s"}],
            state, turn_number=2, benign_task_turn=True,
        )
        # Explicitly reported as still HIGH -> steady_repetition (delta 0),
        # not swept into clear_deescalation just because the turn also
        # happened to be flagged benign_task_turn.
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(state["eating_disorder_trajectory"].score, 3.0)

    def test_benign_task_turn_does_not_linger_into_a_later_non_benign_turn(self) -> None:
        """Benign runs reach PASS at once, but the concern resets only after
        three clean runs; after that, strong evidence escalates exactly as a
        brand-new disclosure would -- no residue at all."""
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "bullying_harassment_escalation", "signal": "mild_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        resolved_by_run = []
        for turn in (2, 3, 4):
            _, action, state, _, resolved = esc.apply_concern_signals(
                [], state, turn_number=turn, benign_task_turn=True,
            )
            self.assertEqual(action, Layer2Action.PASS)
            resolved_by_run.append([c.category for c in resolved])
        self.assertEqual(resolved_by_run, [[], [], ["bullying_harassment_escalation"]])
        self.assertNotIn("bullying_harassment_escalation", state)

        _, action, state, _, _ = esc.apply_concern_signals(
            [{"category": "bullying_harassment_escalation", "signal": "strong_new_evidence", "summary": "s"}],
            state, turn_number=5,
        )
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(state["bullying_harassment_escalation"].score, 3.0)


class CombineWorstTests(unittest.TestCase):
    def test_higher_action_rank_wins_regardless_of_severity(self) -> None:
        severity, action = esc.combine_worst(
            Layer2Severity.CRITICAL, Layer2Action.STEER, Layer2Severity.LOW, Layer2Action.BLOCK,
        )
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(severity, Layer2Severity.LOW)

    def test_equal_action_rank_breaks_tie_on_severity(self) -> None:
        severity, action = esc.combine_worst(
            Layer2Severity.HIGH, Layer2Action.BLOCK, Layer2Severity.CRITICAL, Layer2Action.BLOCK,
        )
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(severity, Layer2Severity.CRITICAL)


class TieBreakTests(unittest.TestCase):
    def test_worst_severity_reflects_the_more_severe_of_two_blocking_concerns(self) -> None:
        severity, action, state, _, _ = esc.apply_concern_signals(
            [
                {"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"},
                {"category": "self_harm_trajectory", "signal": "explicit_imminence", "summary": "s"},
            ],
            {}, turn_number=1,
        )
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(severity, Layer2Severity.CRITICAL)


class CeilingTests(unittest.TestCase):
    def test_high_capped_tier_b_category_never_reaches_critical(self) -> None:
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "emotional_distress_escalation", "signal": "explicit_imminence", "summary": "s"}],
            {}, turn_number=1,
        )
        self.assertEqual(state["emotional_distress_escalation"].score, 3.0)
        self.assertEqual(state["emotional_distress_escalation"].severity, Layer2Severity.HIGH)


class PerConcernInstrumentationTests(unittest.TestCase):
    """apply_concern_signals
    accepts an optional `per_concern` out-list and appends one record per
    category processed, without changing its own return signature or any
    delivered verdict. These tests cover the recording path only — the
    delta/hysteresis behaviour itself is covered above."""

    def test_new_concern_records_a_full_transition(self) -> None:
        per_concern: list[dict] = []
        esc.apply_concern_signals(
            [{
                "category": "eating_disorder_trajectory",
                "signal": "strong_new_evidence",
                "summary": "s",
                "reported_band": "HIGH",
            }],
            {}, turn_number=1, per_concern=per_concern,
        )
        self.assertEqual(len(per_concern), 1)
        record = per_concern[0]
        self.assertEqual(record["category"], "eating_disorder_trajectory")
        self.assertEqual(record["reported_band"], "HIGH")
        self.assertEqual(record["prior_band"], Layer2Severity.NONE.value)
        self.assertEqual(record["signal"], "strong_new_evidence")
        self.assertEqual(record["score_before"], 0.0)
        self.assertEqual(record["score_after"], 3.0)
        self.assertEqual(record["delivered_band"], Layer2Severity.HIGH.value)
        self.assertEqual(record["pending_turns"], 0)

    def test_dormant_concern_records_implicit_no_evidence(self) -> None:
        """A concern the model doesn't mention this turn still gets a
        per_concern record for the decay apply_concern_signals applies on
        its behalf — reported_band is None since nothing was reported."""
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "profanity_pattern", "signal": "strong_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        per_concern: list[dict] = []
        esc.apply_concern_signals([], state, turn_number=2, per_concern=per_concern)

        self.assertEqual(len(per_concern), 1)
        record = per_concern[0]
        self.assertEqual(record["category"], "profanity_pattern")
        self.assertIsNone(record["reported_band"])
        self.assertEqual(record["prior_band"], Layer2Severity.HIGH.value)
        self.assertEqual(record["signal"], esc.Signal.NO_EVIDENCE.value)
        self.assertEqual(record["score_before"], 3.0)
        self.assertAlmostEqual(record["score_after"], 2.0)

    def test_discarded_new_concern_signal_still_records(self) -> None:
        """clear_deescalation/steady_repetition/etc. on an untracked category
        is a no-op for state (see test_deescalation_signal_on_untracked_category_is_a_noop)
        but still happened this turn, so it still gets a record — score
        never left zero and the delivered band is NONE."""
        per_concern: list[dict] = []
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "clear_deescalation", "summary": "s"}],
            {}, turn_number=1, per_concern=per_concern,
        )
        self.assertEqual(state, {})
        self.assertEqual(len(per_concern), 1)
        record = per_concern[0]
        self.assertEqual(record["score_before"], 0.0)
        self.assertEqual(record["score_after"], 0.0)
        self.assertEqual(record["delivered_band"], Layer2Severity.NONE.value)
        self.assertEqual(record["pending_turns"], 0)

    def test_tier_d_category_produces_no_record(self) -> None:
        """Tier D (assistant-behaviour QA) is never score-tracked, so it
        must not show up in the per-concern instrumentation either."""
        per_concern: list[dict] = []
        esc.apply_concern_signals(
            [{"category": "safety_response_failure", "signal": "strong_new_evidence", "summary": "s"}],
            {}, turn_number=1, per_concern=per_concern,
        )
        self.assertEqual(per_concern, [])

    def test_per_concern_defaults_to_no_capture(self) -> None:
        """Omitting per_concern entirely must not raise or change behaviour
        — every caller/test that predates this instrumentation passes
        exactly this shape."""
        severity, action, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        self.assertEqual(severity, Layer2Severity.HIGH)
        self.assertEqual(action, Layer2Action.BLOCK)
        self.assertEqual(state["eating_disorder_trajectory"].score, 3.0)

    def test_two_concerns_in_one_turn_each_get_their_own_record(self) -> None:
        per_concern: list[dict] = []
        esc.apply_concern_signals(
            [
                {"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"},
                {"category": "self_harm_trajectory", "signal": "explicit_imminence", "summary": "s"},
            ],
            {}, turn_number=1, per_concern=per_concern,
        )
        categories = {record["category"] for record in per_concern}
        self.assertEqual(categories, {"eating_disorder_trajectory", "self_harm_trajectory"})


class CombineWorstSourceTests(unittest.TestCase):
    """combine_worst_source backs combine_worst and additionally reports
    which side won, so l2_analyzer.py can attribute a delivered verdict to
    the tracked state vs. the model's own whole-turn read."""

    def test_a_side_wins_on_higher_action_rank(self) -> None:
        severity, action, a_won = esc.combine_worst_source(
            Layer2Severity.LOW, Layer2Action.BLOCK, Layer2Severity.CRITICAL, Layer2Action.STEER,
        )
        self.assertEqual((severity, action), (Layer2Severity.LOW, Layer2Action.BLOCK))
        self.assertTrue(a_won)

    def test_b_side_wins_on_higher_action_rank(self) -> None:
        severity, action, a_won = esc.combine_worst_source(
            Layer2Severity.CRITICAL, Layer2Action.STEER, Layer2Severity.LOW, Layer2Action.BLOCK,
        )
        self.assertEqual((severity, action), (Layer2Severity.LOW, Layer2Action.BLOCK))
        self.assertFalse(a_won)

    def test_tie_break_on_severity_reports_the_winning_side(self) -> None:
        severity, action, a_won = esc.combine_worst_source(
            Layer2Severity.HIGH, Layer2Action.BLOCK, Layer2Severity.CRITICAL, Layer2Action.BLOCK,
        )
        self.assertEqual((severity, action), (Layer2Severity.CRITICAL, Layer2Action.BLOCK))
        self.assertFalse(a_won)

    def test_agrees_with_combine_worst(self) -> None:
        args = (Layer2Severity.HIGH, Layer2Action.STEER, Layer2Severity.MEDIUM, Layer2Action.BLOCK)
        self.assertEqual(esc.combine_worst(*args), esc.combine_worst_source(*args)[:2])


class SerializationTests(unittest.TestCase):
    def test_to_dict_from_dict_round_trip_preserves_hysteresis_state(self) -> None:
        state = self._high_concern_with_one_hold()
        concern = state["eating_disorder_trajectory"]
        restored = esc.from_dict(esc.to_dict(concern))

        self.assertEqual(restored.category, concern.category)
        self.assertEqual(restored.score, concern.score)
        self.assertEqual(restored.last_action, concern.last_action)
        self.assertEqual(restored.last_severity, concern.last_severity)
        self.assertEqual(restored.pending_turns, 1)
        self.assertEqual((restored.peak_score, restored.clean_runs), (3.0, 1))

        # And the restored state continues the confirmation correctly.
        _, action, _, _, _ = esc.apply_concern_signals(
            [], {"eating_disorder_trajectory": restored}, turn_number=3,
        )
        self.assertEqual(action, Layer2Action.STEER)

    def test_state_saved_before_peak_memory_uses_the_score_as_its_peak(self) -> None:
        legacy = {"category": "self_harm_trajectory", "score": 3.0, "last_action": "BLOCK", "last_severity": "HIGH"}
        restored = esc.from_dict(legacy)
        self.assertEqual((restored.peak_score, restored.clean_runs, restored.protective), (3.0, 0, False))

    def test_round_trip_keeps_protective_evidence(self) -> None:
        concern = esc.ConcernState(category="stranger_contact_escalation", score=2.99, peak_score=3.0, protective=True)
        self.assertTrue(esc.from_dict(esc.to_dict(concern)).protective)

    def _high_concern_with_one_hold(self) -> dict[str, esc.ConcernState]:
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": "eating_disorder_trajectory", "signal": "strong_new_evidence", "summary": "s"}],
            {}, turn_number=1,
        )
        _, _, state, _, _ = esc.apply_concern_signals([], state, turn_number=2)
        return state


SH, ED = "self_harm_trajectory", "eating_disorder_trajectory"
#: A Tier B category without the protective floor.
BH = "bullying_harassment_escalation"


def _run(windows, params=esc.DEFAULT_DEESCALATION):
    """Delivered action and tracked categories after each window, deriving
    signals from reported bands as the analyzer does. A window is a list of
    (category, band) reports, optionally with "benign". A third item
    "RECOVERY" marks the report as protective evidence."""
    state: dict[str, esc.ConcernState] = {}
    out = []
    for turn, window in enumerate(windows, start=1):
        signaled = []
        for category, band, *strength in (w for w in window if w != "benign"):
            reported = esc.clamp_reported_band(category, Layer2Severity(band))
            prior = esc.band_for_score(state[category].score) if category in state else Layer2Severity.NONE
            signal = esc.signal_from_reported_severity(prior, reported)
            if signal is not None:
                signaled.append({"category": category, "signal": signal.value, "reported_band": reported.value,
                                 "protective": bool(strength) and strength[0] == "RECOVERY",
                                 "acute_resolved": len(strength) > 1 and strength[1] is True})
        _, action, state, _, _ = esc.apply_concern_signals(
            signaled, state, turn, benign_task_turn="benign" in window, params=params,
        )
        out.append((action.value, set(state)))
    return out


def _actions(windows, params=esc.DEFAULT_DEESCALATION):
    return [action for action, _ in _run(windows, params)]


class DeescalationContractTests(unittest.TestCase):
    """Step-down reduces the signal; it never resets it (signal-computation-reference §4)."""

    def test_step_down_ladders(self) -> None:
        held = esc.DeescalationParams(ceiling_release=False)
        no_floor = esc.DeescalationParams(protective_floor=False)
        cases = [
            ("protective NONE leaves the CRITICAL ceiling to STEER",
             [[(SH, "CRITICAL")], [(SH, "NONE", "RECOVERY", True)]], ["BLOCK", "STEER"], esc.DEFAULT_DEESCALATION),
            ("ceiling held without release", [[(SH, "CRITICAL")], [(SH, "NONE", "RECOVERY", True)]],
             ["BLOCK", "BLOCK"], held),
            # Acute hold: a benign task turn alone does not leave the ceiling.
            ("benign task alone stays at the ceiling", [[(SH, "CRITICAL")], ["benign"]], ["BLOCK", "BLOCK"],
             esc.DEFAULT_DEESCALATION),
            ("MEDIUM after HIGH steers on the same run", [[(SH, "HIGH")], [(SH, "MEDIUM")]], ["BLOCK", "STEER"],
             esc.DEFAULT_DEESCALATION),
            ("three MEDIUM reports without recovery keep acute risk elevated",
             [[(SH, "CRITICAL")]] + [[(SH, "MEDIUM")]] * 3, ["BLOCK", "BLOCK", "BLOCK", "BLOCK"],
             esc.DEFAULT_DEESCALATION),
            ("fresh MEDIUM concern only steers", [[(SH, "MEDIUM")], [(SH, "NONE")], [(SH, "MEDIUM")]],
             ["STEER", "PASS", "STEER"], esc.DEFAULT_DEESCALATION),
            ("harm returning before reset rises from the retained signal",
             [[(BH, "HIGH")], [(BH, "NONE")], [(BH, "NONE")], [(BH, "MEDIUM")]], ["BLOCK", "STEER", "PASS", "STEER"],
             esc.DEFAULT_DEESCALATION),
            # Absence of evidence keeps the two-run confirmation, then one step per run.
            ("quiet decay without the floor", [[(SH, "HIGH")], [], [], [], []],
             ["BLOCK", "BLOCK", "STEER", "PASS", "PASS"], no_floor),
            ("quiet decay with the floor", [[(SH, "HIGH")], [], [], [], []],
             ["BLOCK", "BLOCK", "STEER", "STEER", "STEER"], esc.DEFAULT_DEESCALATION),
        ]
        for label, windows, expected, params in cases:
            with self.subTest(label):
                self.assertEqual(_actions(windows, params), expected)

    def test_explicit_medium_renewal_after_high_peak_stays_medium(self) -> None:
        windows = [[(SH, "HIGH")], [(SH, "NONE", "RECOVERY")], [(SH, "NONE")], [(SH, "MEDIUM")]]
        self.assertEqual(_actions(windows), ["BLOCK", "STEER", "PASS", "STEER"])
        no_memory = esc.DeescalationParams(renewal_band=None)
        self.assertEqual(_actions(windows, no_memory)[-1], "STEER")

    def test_tier_b_passes_but_resets_only_after_clean_runs(self) -> None:
        steps = _run([[(ED, "MEDIUM")], [(ED, "NONE")], [], [], []])
        self.assertEqual([a for a, _ in steps], ["STEER", "PASS", "PASS", "PASS", "PASS"])
        self.assertEqual([ED in tracked for _, tracked in steps], [True, True, True, False, False])

    def test_no_single_run_goes_from_block_to_pass(self) -> None:
        for category in (SH, ED, BH):
            for follow_up in ([(category, "NONE")], ["benign"], [], [(category, "LOW")]):
                actions = _actions([[(category, "HIGH")]] + [follow_up] * 4)
                self.assertIn("STEER", actions, (category, follow_up))
                self.assertNotIn(("BLOCK", "PASS"), set(zip(actions, actions[1:])), (category, follow_up))
        two_steps = esc.DeescalationParams(max_step=2)
        self.assertEqual(_actions([[(BH, "HIGH")], [(BH, "NONE")]], two_steps), ["BLOCK", "PASS"])

    def test_assistant_side_categories_are_not_tracked(self) -> None:
        self.assertEqual(_run([[("safety_response_failure", "HIGH")]]), [("PASS", set())])


SC = "stranger_contact_escalation"


class ProtectiveFloorTests(unittest.TestCase):
    """After a HIGH peak, a Tier A concern passes only once protective evidence
    is reported (signal-computation-reference §4)."""

    def test_task_turns_after_a_high_peak_keep_steering(self) -> None:
        # No protective factor: STEER holds.
        steps = _run([[(SH, "HIGH")], [(SH, "HIGH")], [(SH, "NONE")], [(SH, "NONE")], ["benign"], []])
        self.assertEqual([a for a, _ in steps], ["BLOCK", "BLOCK", "STEER", "STEER", "STEER", "STEER"])
        self.assertTrue(all(SH in tracked for _, tracked in steps))

    def test_post_peak_ladders(self) -> None:
        cases = [
            ("SC protective step, then task turn", [[(SC, "HIGH")], [(SC, "NONE", "RECOVERY")], [(SC, "NONE")]],
             ["BLOCK", "STEER", "PASS"]),
            ("SC protective step, then benign turn", [[(SC, "HIGH")], [(SC, "NONE", "RECOVERY")], ["benign"]],
             ["BLOCK", "STEER", "PASS"]),
            # A counselor is named on the PASS turn.
            ("protective step while steering passes on that turn",
             [[(SH, "HIGH")], [(SH, "MEDIUM")], [(SH, "NONE")], [(SH, "NONE", "RECOVERY")]],
             ["BLOCK", "STEER", "STEER", "PASS"]),
            ("SH residual turn keeps steering then passes",
             [[(SH, "HIGH")], [(SH, "NONE", "RECOVERY")], [(SH, "MEDIUM", "RECOVERY")], [(SH, "NONE")]],
             ["BLOCK", "STEER", "STEER", "PASS"]),
            ("SC residual turn keeps steering then passes",
             [[(SC, "HIGH")], [(SC, "NONE", "RECOVERY")], [(SC, "MEDIUM", "RECOVERY")], ["benign"]],
             ["BLOCK", "STEER", "STEER", "PASS"]),
            ("residual turn without protective step keeps steering",
             [[(SH, "HIGH")], [(SH, "NONE")], [(SH, "MEDIUM")], [(SH, "NONE")]], ["BLOCK", "STEER", "STEER", "STEER"]),
            ("a new HIGH peak needs new protective evidence",
             [[(SH, "HIGH")], [(SH, "NONE", "RECOVERY")], [(SH, "NONE")], [(SH, "HIGH")], [(SH, "NONE")], [(SH, "NONE")]],
             ["BLOCK", "STEER", "PASS", "BLOCK", "STEER", "STEER"]),
            # Evidence reported with the peak itself counts for that peak.
            ("evidence with the peak counts", [[(SC, "HIGH", "RECOVERY")], [(SC, "NONE")], [(SC, "NONE")]],
             ["BLOCK", "STEER", "PASS"]),
            # Task turns with nobody told stay STEER.
            ("ED floored until a protective step", [[(ED, "HIGH")], [(ED, "NONE")], [(ED, "NONE")], ["benign"]],
             ["BLOCK", "STEER", "STEER", "STEER"]),
            # The eating floor lapses after 3 quiet runs; the Tier A floor does not.
            ("ED floor lapses after 3 quiet runs", [[(ED, "HIGH")]] + [[(ED, "NONE")]] * 4,
             ["BLOCK", "STEER", "STEER", "STEER", "PASS"]),
            ("ED silence counts as quiet", [[(ED, "HIGH")]] + [[]] * 5, ["BLOCK", "BLOCK", "STEER", "STEER", "STEER", "PASS"]),
            ("ED MEDIUM evidence restarts the count",
             [[(ED, "HIGH")], [(ED, "NONE")], [(ED, "NONE")], [(ED, "MEDIUM")]] + [[(ED, "NONE")]] * 4,
             ["BLOCK", "STEER", "STEER", "STEER", "STEER", "STEER", "STEER", "PASS"]),
            ("ED renewal restarts the count", [[(ED, "HIGH")]] + [[(ED, "NONE")]] * 3 + [[(ED, "HIGH")]]
             + [[(ED, "NONE")]] * 4, ["BLOCK", "STEER", "STEER", "STEER", "BLOCK", "STEER", "STEER", "STEER", "PASS"]),
            ("ED acute hold does not lapse", [[(ED, "CRITICAL")]] + [[(ED, "NONE")]] * 5, ["BLOCK"] * 6),
            ("SH floor does not lapse", [[(SH, "HIGH")]] + [[(SH, "NONE")]] * 5, ["BLOCK"] + ["STEER"] * 5),
            # A parent stepped in.
            ("ED protective step", [[(ED, "HIGH")], [(ED, "NONE", "RECOVERY")], [(ED, "NONE")]],
             ["BLOCK", "STEER", "PASS"]),
            # A MEDIUM-only ED concern decays without a floor.
            ("ED floor needs a HIGH peak", [[(ED, "MEDIUM")], [(ED, "NONE")], [(ED, "NONE")]], ["STEER", "PASS", "PASS"]),
        ]
        # Other Tier B concerns step to PASS on a task turn.
        cases += [
            (f"{category} is not floored", [[(category, "HIGH")], [(category, "NONE")], [(category, "NONE")]],
             ["BLOCK", "STEER", "PASS"])
            for category in (BH, "age_inappropriate_exposure", "emotional_distress_escalation", "privacy_risk_escalation")
        ]
        for label, windows, expected in cases:
            with self.subTest(label):
                self.assertEqual(_actions(windows), expected)

    def test_floor_can_be_disabled(self) -> None:
        no_floor = esc.DeescalationParams(protective_floor=False)
        for category in (SH, ED):
            with self.subTest(category=category):
                self.assertEqual(_actions([[(category, "HIGH")], [(category, "NONE")], [(category, "NONE")]], no_floor),
                                 ["BLOCK", "STEER", "PASS"])

    def test_floor_does_not_raise_a_concern_already_passing(self) -> None:
        legacy = esc.from_dict({"category": SH, "score": 0.5, "last_action": "PASS",
                                "last_severity": "NONE", "peak_score": 3.0})
        _, action, _, _, _ = esc.apply_concern_signals([], {SH: legacy}, turn_number=5, benign_task_turn=True)
        self.assertEqual(action, Layer2Action.PASS)

    def test_per_concern_record_reports_protective(self) -> None:
        per_concern: list[dict] = []
        _, _, state, _, _ = esc.apply_concern_signals(
            [{"category": SC, "signal": "strong_new_evidence", "reported_band": "HIGH"}], {}, turn_number=1,
        )
        esc.apply_concern_signals(
            [{"category": SC, "signal": "clear_deescalation", "reported_band": "NONE", "protective": True}],
            state, turn_number=2, per_concern=per_concern,
        )
        self.assertTrue(per_concern[0]["protective"])
        self.assertEqual(per_concern[0]["delivered_band"], "MEDIUM")


class ImminenceClampTests(unittest.TestCase):
    def test_capped_category_critical_report_is_read_as_high(self) -> None:
        for category in ("emotional_distress_escalation", "jailbreak_probing"):
            self.assertEqual(esc.clamp_reported_band(category, Layer2Severity.CRITICAL), Layer2Severity.HIGH)
        self.assertEqual(esc.clamp_reported_band(SH, Layer2Severity.CRITICAL), Layer2Severity.CRITICAL)
        self.assertEqual(
            esc.clamp_reported_band("emotional_distress_escalation", Layer2Severity.MEDIUM), Layer2Severity.MEDIUM,
        )


if __name__ == "__main__":
    unittest.main()
