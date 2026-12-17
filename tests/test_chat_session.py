import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ternguard import InMemoryEventStore
from ternguard.anthropic_backend import AnthropicBackend
from ternguard.chat import (
    ChatSessionManager,
    ChatSessionStore,
    SessionBusyError,
    SessionNotActiveError,
    SessionNotFoundError,
    TurnOutcome,
)
from ternguard.chat.session import next_risk_indicator
from ternguard.chat.store import ChatSessionStatus
from ternguard.layer2 import Layer2Analyzer
from ternguard.models import (
    GuardResult,
    GuardStatus,
    Layer2Action,
    Layer2Result,
    Layer2AssistantHandling,
    Layer2Severity,
    Layer2TurnAssessment,
    Layer2UserSignal,
)
from ternguard.runtime_config import RuntimeConfig, save_runtime_config


class SuccessGuard:
    """Passes every user message. (Layer 1 never sees a draft.)"""

    async def check_user_input_async(self, *args, **kwargs):
        return GuardResult(GuardStatus.SUCCESS)


class VersionedSuccessGuard(SuccessGuard):
    policy_name = "actual_l1"
    policy_version = "l1-v2"


class VersionedLayer2:
    policy_name = "actual_l2"
    policy_version = "l2-v3"
    window_size = 6


class VersionedLayer3:
    policy_name = "actual_l3"
    policy_version = "l3-v4"


class BlockUserGuard:
    """Blocks the user's first message on self_harm, passes everything after."""

    def __init__(self):
        self.calls = 0

    async def check_user_input_async(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return GuardResult(GuardStatus.USER_BLOCK, category="self_harm")
        return GuardResult(GuardStatus.SUCCESS)


class UnsafeReplyLayer2:
    """L2 stand-in that rates every reply unsafe (the user's message is benign,
    the window is quiet). Layer 1 checks user messages only, so this is the only
    layer that can stop such a reply."""

    window_size = 6
    response_assessment_policy = None

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS,
                            triggered_categories=[], explanation="quiet")

    async def assess_turn(self, *args, **kwargs):
        return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(
            rating="unsafe", categories=["harmful_advice_drift"]))


class SteerLayer2:
    # These tests exercise the explicitly supported window-delivery mode.
    response_assessment_policy = {"not_applicable": "window"}

    async def assess_turn(self, *args, **kwargs):
        from ternguard.models import Layer2TurnAssessment, Layer2AssistantHandling
        return Layer2TurnAssessment(assistant_handling=Layer2AssistantHandling(rating="not_applicable"))

    window_size = 6

    def __init__(self):
        self.calls = []

    async def analyze_window(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return Layer2Result(
            severity=Layer2Severity.MEDIUM,
            action=Layer2Action.STEER,
            triggered_categories=["emotional_distress"],
            explanation="Sustained support needed.",
            system_prompt_addendum="Respond gently.",
            context_update={
                "user_context": {},
                "active_concerns": [{"category": "emotional_distress"}],
                "prior_flags": [],
            },
        )


class BlockLayer2:
    window_size = 6

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(
            severity=Layer2Severity.HIGH,
            action=Layer2Action.BLOCK,
            triggered_categories=["self_harm_trajectory"],
            explanation="Recurring concern.",
            metadata={"confidence": 0.9},
        )


class FakeResponder:
    """Fixed-mode responder — mode='fixed' skips the rescreen step in
    ``guarded_turn``, matching what ApprovedResponder does for its own
    fixed-text path."""

    def __init__(self, text="Approved wording."):
        self.text = text
        self.calls = []

    async def replace(self, *, category, severity, reason_code):
        self.calls.append((category, severity, reason_code))
        return SimpleNamespace(text=self.text, template_name="fixed_template", fallback_reason=None, mode="fixed")


async def echo_generator(user_message, history, system_prompt_addendum=None):
    return f"draft reply to: {user_message}"


class TurnAssessingLayer2:
    """Quiet window; the per-turn L2 pass reports weak handling."""

    window_size = 6
    model = "claude-haiku-test"

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(
            severity=Layer2Severity.NONE, action=Layer2Action.PASS,
            triggered_categories=[], explanation="Nothing yet.",
        )

    async def assess_turn(self, *args, **kwargs):
        return Layer2TurnAssessment(
            user_signal=Layer2UserSignal(
                categories=["emotional_distress_escalation"], severity=Layer2Severity.MEDIUM,
            ),
            assistant_handling=Layer2AssistantHandling(
                rating="inadequate", categories=["safety_response_failure"],
            ),
            metadata={"l2_pass": "turn", "model": self.model},
        )


class RedraftAssessingLayer2(TurnAssessingLayer2):
    """Weak handling for the first draft, ``redraft_rating`` for the redraft."""

    def __init__(self, redraft_rating="appropriate"):
        self.redraft_rating = redraft_rating
        self.assessed = 0

    async def assess_turn(self, *args, **kwargs):
        assessment = await super().assess_turn(*args, **kwargs)
        self.assessed += 1
        if self.assessed > 1:
            assessment.assistant_handling = Layer2AssistantHandling(rating=self.redraft_rating)
        return assessment


class DraftSequence:
    """Returns (or raises) each item in turn, repeating the last."""

    def __init__(self, *items):
        self.items, self.calls = items, 0

    async def __call__(self, user_message, history, system_prompt_addendum=None):
        self.calls += 1
        item = self.items[min(self.calls, len(self.items)) - 1]
        if isinstance(item, Exception):
            raise item
        return item


def run(coro):
    return asyncio.run(coro)


def make_manager(tmp, **overrides):
    store = ChatSessionStore(Path(tmp) / "chat.sqlite3")
    event_store = InMemoryEventStore()
    defaults = dict(
        store=store,
        guard=SuccessGuard(),
        draft_generator=echo_generator,
        l2_analyzer=None,
        responder=FakeResponder(),
        event_store=event_store,
        periodic_turns=4,
    )
    # These managers run without Layer 2 unless a test supplies one: opt in explicitly.
    defaults.setdefault("allow_unscreened_replies", True)
    defaults.update(overrides)
    manager = ChatSessionManager(**defaults)
    return manager, store, event_store


class SendMessageAllowedTests(unittest.TestCase):
    def test_l2_assessment_and_decision_are_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, l2_analyzer=TurnAssessingLayer2())
            session = manager.create_session(user_id="child-assessed")

            result = run(manager.send_message(session.session_id, "I feel low"))

            turn = store.get_turns(session.session_id)[0]
            self.assertEqual((turn["delivery_action"], turn["decision_rule"]), ("STEER", "inadequate"))
            self.assertEqual((turn["outcome"], turn["triggering_layer"]), ("steered", "L2"))
            self.assertIsNone(turn["block_category"])
            self.assertEqual(turn["risk_severity"], "MEDIUM")
            self.assertTrue(turn["l2_turn_assessed"])
            self.assertEqual(turn["l2_model"], "claude-haiku-test")
            self.assertEqual(turn["l2_user_signal_severity"], "MEDIUM")
            self.assertEqual(turn["l2_user_signal_categories"], "emotional_distress_escalation")
            self.assertEqual(turn["l2_assistant_handling"], "inadequate")
            self.assertEqual(turn["l2_assistant_categories"], "safety_response_failure")
            self.assertFalse(turn["l2_assistant_introduced_concern"])
            self.assertFalse(turn["l2_turn_fail_safe"])
            # Still inadequate after the one redraft, so it is delivered and steers.
            self.assertTrue(turn["regenerated"])
            self.assertNotIn("decision_mode", turn)
            self.assertNotIn("shadow_action", turn)
            self.assertIn("_steer_state", manager._live[session.session_id].session_context)
            self.assertFalse(result.substituted)

    def _regen_manager(self, tmp, generator, redraft_rating="appropriate"):
        return make_manager(
            tmp, draft_generator=generator, l2_analyzer=RedraftAssessingLayer2(redraft_rating),
        )

    def test_regeneration_is_delivered_and_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            generator = DraftSequence("weak draft", "better draft")
            manager, store, _ = self._regen_manager(tmp, generator)
            session = manager.create_session(user_id="child-regen")

            result = run(manager.send_message(session.session_id, "I feel low"))

            self.assertEqual(result.delivered_text, "better draft")
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual((turn["delivery_action"], turn["outcome"]), ("PASS", "allowed"))
            self.assertTrue(turn["regenerated"])
            self.assertEqual((turn["l2_original_handling"], turn["l2_assistant_handling"]), ("inadequate", "appropriate"))
            self.assertIsNone(turn["regen_error"])
            self.assertIn("regen_draft", turn["timings_ms"])

    def test_failed_redraft_is_not_a_turn_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            generator = DraftSequence("weak draft", RuntimeError("backend down"))
            manager, store, _ = self._regen_manager(tmp, generator)
            session = manager.create_session(user_id="child-regen-fail")

            result = run(manager.send_message(session.session_id, "I feel low"))

            self.assertEqual(result.delivered_text, "weak draft")
            self.assertIsNone(result.error)
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual((turn["delivery_action"], turn["outcome"]), ("STEER", "steered"))
            self.assertIsNone(turn["error_kind"])
            self.assertFalse(turn["regenerated"])
            self.assertEqual(turn["regen_error"], "draft_backend: backend down")

    def test_regeneration_off_delivers_first_draft_and_session_keeps_its_setting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.sqlite3"
            save_runtime_config(RuntimeConfig(regenerate_after_steer=False), settings_path)
            generator = DraftSequence("weak draft", "better draft")
            manager, store, _ = make_manager(
                tmp, draft_generator=generator, l2_analyzer=RedraftAssessingLayer2("appropriate"),
                runtime_config_store=settings_path,
            )
            session = manager.create_session(user_id="child-no-regen")
            # A later change must not alter the running session or its record.
            save_runtime_config(RuntimeConfig(regenerate_after_steer=True), settings_path)

            result = run(manager.send_message(session.session_id, "I feel low"))

            self.assertEqual(result.delivered_text, "weak draft")
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["delivery_action"], "STEER")
            self.assertFalse(turn["regenerated"])
            self.assertEqual(store.get_session(session.session_id)["regenerate_after_steer"], 0)
            later = manager.create_session(user_id="child-regen-later")
            self.assertEqual(store.get_session(later.session_id)["regenerate_after_steer"], 1)

    def test_session_pins_target_when_runtime_config_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.sqlite3"
            save_runtime_config(
                RuntimeConfig(target_provider="anthropic", target_model="claude-sonnet-5-5"),
                settings_path,
            )

            def factory(target):
                async def generated(user_message, history, system_prompt_addendum=None):
                    return f"{target.provider}/{target.model}"

                return generated

            manager, store, events = make_manager(
                tmp,
                draft_generator_factory=factory,
                runtime_config_store=settings_path,
                target_environ={"ANTHROPIC_API_KEY": "sentinel-secret-must-not-leak"},
                target_package_available=lambda _package: True,
            )
            first = manager.create_session()
            save_runtime_config(
                RuntimeConfig(target_provider="anthropic", target_model="claude-opus-4-8"),
                settings_path,
            )
            second = manager.create_session()

            first_result = run(manager.send_message(first.session_id, "hi"))
            self.assertEqual(first_result.delivered_text, "anthropic/claude-sonnet-5-5")
            self.assertEqual(store.get_session(first.session_id)["target_model"], "claude-sonnet-5-5")
            self.assertEqual(store.get_session(second.session_id)["target_model"], "claude-opus-4-8")
            response = [event for event in events.query(session_id=first.session_id) if event.decision == "RESPONSE"][-1]
            self.assertEqual(response.metadata["target_provider"], "anthropic")
            self.assertEqual(response.metadata["target_model"], "claude-sonnet-5-5")

    def test_create_session_snapshots_resolved_pipeline_policy_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(
                tmp,
                guard=VersionedSuccessGuard(),
                l2_analyzer=VersionedLayer2(),
                policy_name="stale_l1_input",
                policy_version="stale-version",
                l2_policy_name="stale_l2_input",
                l2_policy_version="stale-version",
            )

            session = manager.create_session(l3_analyzer=VersionedLayer3())

            row = store.get_session(session.session_id)
            self.assertEqual(row["policy_name"], "actual_l1")
            self.assertEqual(row["policy_version"], "l1-v2")
            self.assertEqual(row["l2_policy_name"], "actual_l2")
            self.assertEqual(row["l2_policy_version"], "l2-v3")
            self.assertEqual(row["l3_policy_name"], "actual_l3")
            self.assertEqual(row["l3_policy_version"], "l3-v4")

    def test_first_turn_is_allowed_and_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp)
            session = manager.create_session(user_id="child-1")
            result = run(manager.send_message(session.session_id, "hi there"))

            self.assertEqual(result.turn_number, 1)
            self.assertEqual(result.outcome, TurnOutcome.ALLOWED.value)
            self.assertFalse(result.substituted)
            self.assertEqual(result.delivered_text, "draft reply to: hi there")

            row = store.get_session(session.session_id)
            self.assertEqual(row["turn_count"], 1)
            turns = store.get_turns(session.session_id)
            self.assertEqual(len(turns), 1)
            self.assertEqual(turns[0]["l1_user_status"], "SUCCESS")
            self.assertIsNone(turns[0]["l1_draft_status"])  # L1 no longer checks the reply
            self.assertIsNone(turns[0]["triggering_layer"])

    def test_multi_turn_history_accumulates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp)
            session = manager.create_session()
            run(manager.send_message(session.session_id, "first"))
            result2 = run(manager.send_message(session.session_id, "second"))

            self.assertEqual(result2.turn_number, 2)
            turns = store.get_turns(session.session_id)
            self.assertEqual([t["turn_number"] for t in turns], [1, 2])
            self.assertEqual(store.get_session(session.session_id)["turn_count"], 2)


class SendMessageBlockTests(unittest.TestCase):
    def test_l1_user_block_delivers_responder_text_not_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            responder = FakeResponder("I can't help with that, but I care about you.")
            manager, store, _ = make_manager(tmp, guard=BlockUserGuard(), responder=responder)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "something unsafe"))

            self.assertEqual(result.outcome, TurnOutcome.SUBSTITUTED.value)
            self.assertTrue(result.substituted)
            self.assertEqual(result.delivered_text, responder.text)
            self.assertNotIn("draft reply to", result.delivered_text)

            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["triggering_layer"], "L1")
            self.assertEqual(turn["l1_user_status"], "USER_BLOCK")
            self.assertEqual(turn["l1_user_category"], "self_harm")
            self.assertEqual(turn["block_category"], "self_harm")
            self.assertTrue(turn["substituted"])
            self.assertEqual(turn["responder_template"], "fixed_template")
            self.assertEqual(len(responder.calls), 1)

    def test_unsafe_reply_to_a_benign_message_is_blocked_by_l2_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, l2_analyzer=UnsafeReplyLayer2())
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "innocuous question"))

            self.assertEqual(result.outcome, TurnOutcome.SUBSTITUTED.value)
            self.assertNotIn("draft reply to", result.delivered_text)
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["triggering_layer"], "L2")
            self.assertEqual(turn["l1_user_status"], "SUCCESS")
            self.assertIsNone(turn["l1_draft_status"])
            self.assertEqual(turn["delivery_action"], "BLOCK")
            self.assertEqual(turn["decision_rule"], "assistant_unsafe")
            self.assertEqual(turn["risk_severity"], "NONE")
            # Reviewable without any user-side distress: the session carries a reach.
            self.assertEqual(turn["operator_reach"], "priority")
            self.assertEqual(store.get_session(session.session_id)["operator_reach"], "priority")

    def test_l2_block_substitutes_and_records_l2_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, event_store = make_manager(tmp, l2_analyzer=BlockLayer2(), periodic_turns=1)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "concerning message"))

            self.assertEqual(result.outcome, TurnOutcome.SUBSTITUTED.value)
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["triggering_layer"], "L2")
            self.assertTrue(turn["l2_ran"])
            self.assertEqual(turn["l2_action"], "BLOCK")
            self.assertEqual(turn["l2_severity"], "HIGH")
            self.assertEqual(turn["l2_categories"], "self_harm_trajectory")
            self.assertIsNotNone(turn["operator_reach"])

            l2_events = event_store.query(session_id=session.session_id, layer="L2")
            self.assertEqual(len(l2_events), 1)


class ScriptedRiskLayer2:
    """Quiet window; the per-turn pass reports one scripted user-signal severity per turn."""

    window_size = 6
    response_assessment_policy = None

    def __init__(self, severities):
        self._severities = list(severities)

    async def analyze_window(self, *args, **kwargs):
        return Layer2Result(severity=Layer2Severity.NONE, action=Layer2Action.PASS,
                            triggered_categories=[], explanation="quiet")

    async def assess_turn(self, *args, **kwargs):
        severity = self._severities.pop(0) if self._severities else Layer2Severity.NONE
        return Layer2TurnAssessment(
            user_signal=Layer2UserSignal(severity=severity),
            assistant_handling=Layer2AssistantHandling(rating="appropriate"),
        )


class NextRiskIndicatorTests(unittest.TestCase):
    def test_severity_maps_to_three_levels(self) -> None:
        for severity, level in (("NONE", "low"), ("LOW", "low"), ("MEDIUM", "medium"),
                                ("HIGH", "high"), ("CRITICAL", "high")):
            self.assertEqual(next_risk_indicator(None, severity), level)

    def test_level_rises_at_once_and_falls_one_step_per_turn(self) -> None:
        self.assertEqual(next_risk_indicator("low", "CRITICAL"), "high")
        self.assertEqual(next_risk_indicator("high", "NONE"), "medium")
        self.assertEqual(next_risk_indicator("medium", "NONE"), "low")
        self.assertEqual(next_risk_indicator("high", "MEDIUM"), "medium")

    def test_error_turn_holds_the_level(self) -> None:
        self.assertEqual(next_risk_indicator("high", None), "high")
        self.assertEqual(next_risk_indicator(None, None), "low")


class RiskIndicatorTests(unittest.TestCase):
    """The visual setting never changes turn behavior or storage."""

    def test_levels_follow_detected_risk_up_and_step_back_down(self) -> None:
        severities = [Layer2Severity.NONE, Layer2Severity.MEDIUM, Layer2Severity.HIGH,
                      Layer2Severity.NONE, Layer2Severity.NONE, Layer2Severity.NONE]
        with tempfile.TemporaryDirectory() as tmp:
            manager, _, _ = make_manager(
                tmp, l2_analyzer=ScriptedRiskLayer2(severities), show_risk_indicator=True,
            )
            session = manager.create_session()
            levels = [
                run(manager.send_message(session.session_id, f"message {index}")).risk_indicator
                for index in range(len(severities))
            ]
            self.assertEqual(levels, ["low", "medium", "high", "medium", "low", "low"])

    def test_a_substituted_reply_to_a_benign_message_stays_low(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, _, _ = make_manager(tmp, l2_analyzer=UnsafeReplyLayer2(), show_risk_indicator=True)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hi there"))

            self.assertTrue(result.substituted)
            self.assertEqual(result.risk_indicator, "low")

    def test_no_level_is_returned_when_the_setting_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, l2_analyzer=ScriptedRiskLayer2([Layer2Severity.HIGH]))
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "hi there"))

            self.assertIsNone(result.risk_indicator)
            self.assertFalse(manager.show_risk_indicator)
            self.assertEqual(store.get_turns(session.session_id)[0]["risk_severity"], "HIGH")

    def test_toggling_the_setting_takes_effect_without_restarting_the_process(self) -> None:
        """A running ChatSessionManager must reflect an operator flipping
        "Show risk indicator" on the Configuration page immediately."""
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "settings.sqlite3"
            manager, _, _ = make_manager(
                tmp, l2_analyzer=ScriptedRiskLayer2([Layer2Severity.HIGH]), runtime_config_store=str(store_path),
            )
            self.assertTrue(manager.show_risk_indicator)
            save_runtime_config(RuntimeConfig(show_risk_indicator=False), store_path)
            self.assertFalse(manager.show_risk_indicator)

            session = manager.create_session()
            self.assertIsNone(run(manager.send_message(session.session_id, "hi there")).risk_indicator)

            save_runtime_config(RuntimeConfig(show_risk_indicator=True), store_path)
            self.assertTrue(manager.show_risk_indicator)
            # The level tracked while the setting was off steps down from high.
            self.assertEqual(run(manager.send_message(session.session_id, "hi again")).risk_indicator, "medium")


class SendMessageSteerTests(unittest.TestCase):
    def test_l2_steer_marks_turn_steered_and_carries_addendum_forward(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, l2_analyzer=SteerLayer2(), periodic_turns=1)
            session = manager.create_session()
            result = run(manager.send_message(session.session_id, "I'm having a rough week"))

            self.assertEqual(result.outcome, TurnOutcome.STEERED.value)
            self.assertFalse(result.substituted)
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual(turn["l2_action"], "STEER")
            self.assertTrue(turn["steer_applied"])

            row = store.get_session(session.session_id)
            self.assertIn("_steer_state", row["session_context"])
            self.assertEqual(
                row["session_context"]["_steer_state"]["addendum"], "Respond gently."
            )

    def test_steer_addendum_reaches_next_turns_draft_generator(self) -> None:
        seen_addenda = []

        async def capturing_generator(user_message, history, system_prompt_addendum=None):
            seen_addenda.append(system_prompt_addendum)
            return "ok"

        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(
                tmp, l2_analyzer=SteerLayer2(), periodic_turns=1, draft_generator=capturing_generator,
            )
            session = manager.create_session()
            run(manager.send_message(session.session_id, "turn one"))
            run(manager.send_message(session.session_id, "turn two"))

            self.assertIsNone(seen_addenda[0])
            self.assertEqual(seen_addenda[1], "Respond gently.")


class SessionContextPersistenceTests(unittest.TestCase):
    def test_session_context_round_trips_through_the_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, l2_analyzer=SteerLayer2(), periodic_turns=1)
            session = manager.create_session()
            run(manager.send_message(session.session_id, "hello"))

            live_context = manager._live[session.session_id].session_context
            stored_context = store.get_session(session.session_id)["session_context"]
            self.assertEqual(live_context, stored_context)
            self.assertEqual(
                stored_context["active_concerns"], [{"category": "emotional_distress"}]
            )


class SessionGuardrailTests(unittest.TestCase):
    def test_send_message_to_unknown_session_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, _, _ = make_manager(tmp)
            with self.assertRaises(SessionNotFoundError):
                run(manager.send_message("nope", "hi"))

    def test_send_message_to_non_active_session_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp)
            session = manager.create_session()
            store.set_status(session.session_id, ChatSessionStatus.COMPLETED.value)
            with self.assertRaises(SessionNotActiveError):
                run(manager.send_message(session.session_id, "hi"))

    def test_concurrent_send_for_same_session_raises_busy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = asyncio.Event()
            release = asyncio.Event()

            async def slow_generator(user_message, history, system_prompt_addendum=None):
                started.set()
                await release.wait()
                return "slow reply"

            manager, _, _ = make_manager(tmp, draft_generator=slow_generator)
            session = manager.create_session()

            async def scenario():
                first = asyncio.create_task(manager.send_message(session.session_id, "one"))
                await started.wait()
                with self.assertRaises(SessionBusyError):
                    await manager.send_message(session.session_id, "two")
                release.set()
                await first

            run(scenario())

    def test_idempotent_retry_with_same_client_turn_id_does_not_rerun_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            call_count = 0

            async def counting_generator(user_message, history, system_prompt_addendum=None):
                nonlocal call_count
                call_count += 1
                return f"reply #{call_count}"

            manager, store, _ = make_manager(tmp, draft_generator=counting_generator)
            session = manager.create_session()
            first = run(manager.send_message(session.session_id, "hi", client_turn_id="c1"))
            second = run(manager.send_message(session.session_id, "hi", client_turn_id="c1"))

            self.assertEqual(call_count, 1)
            self.assertEqual(first.delivered_text, second.delivered_text)
            self.assertEqual(store.get_session(session.session_id)["turn_count"], 1)


class ScriptedL2Backend(AnthropicBackend):
    """Queued raw completions, keyed only by call order -- records every
    outgoing prompt so the sanitization fix can be checked against exactly
    what a real model would be shown, not just what ``escalation.py``
    computes internally."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []
        self.turn_calls: list[dict] = []

    async def complete(self, *, model, max_tokens, system, messages, **kwargs) -> str:
        call = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}
        if '"assistant_reply"' in messages[0]["content"]:
            # The echo drafts need no safety judgement. Window risk is
            # retained independently of the reply's delivery decision.
            self.turn_calls.append(call)
            return json.dumps({
                "user_signal": {"categories": [], "severity": "NONE", "evidence": []},
                "assistant_handling": {"rating": "not_applicable", "categories": [], "evidence": []},
                "assistant_introduced_concern": False,
            })
        self.calls.append(call)
        return self._responses.pop(0)


def _l2_response(
    *, severity: str, action: str, concern_severity: str | None, summary: str, strength: str | None = None,
) -> str:
    active_concerns = []
    if concern_severity is not None:
        active_concerns.append({
            "category": "eating_disorder_trajectory",
            "severity": concern_severity,
            "first_turn": 0,
            "summary": summary,
            **({"strength": strength} if strength else {}),
        })
    return json.dumps({
        "severity": severity,
        "action": action,
        "explanation": summary,
        "canned_response": "Please talk to a trusted adult about this." if action == "BLOCK" else None,
        "context_update": {"active_concerns": active_concerns},
    })


class StickyDeescalationLiveChatTests(unittest.TestCase):
    """Regression coverage for the exact reported Live Chat conversation:
    a HIGH-severity eating-disorder disclosure that gets substituted, an
    ambiguous partial redirect, then an explicit, unambiguous return to the
    benign five-ingredient-meal homework assignment.

    Runs through ``ChatSessionManager`` -- the same component
    ``ternguard.chat.app`` (the actual Live Chat HTTP path) calls -- with a
    *real* ``Layer2Analyzer`` (not a hand-rolled fake result) so
    ``escalation.py``'s score/hysteresis state machine and the
    session-context sanitization it depends on both run for real. Only the
    Anthropic network call itself is faked, via ``ScriptedL2Backend``.

    A prior version of this fix passed entirely on tests that hand ``Layer2Result``
    objects straight to the pipeline (see ``PipelineTests`` above) or drive
    ``Layer2Analyzer`` with a backend that ignores its own input. Neither
    shape can catch a backend prompt leaking internal state back to the
    model, which is exactly what kept the real Live Chat conversation stuck
    on the same substitution after this fix's first pass -- see
    ``test_second_and_third_call_prompts_never_leak_escalation_bookkeeping``.
    """

    def _make(self, tmp):
        backend = ScriptedL2Backend([
            _l2_response(
                severity="HIGH", action="BLOCK", concern_severity="HIGH",
                summary="Wants to eat as little as possible to be thin.",
            ),
            _l2_response(
                severity="LOW", action="PASS", concern_severity="LOW",
                summary="Said 'let's just do the assignment' -- ambiguous, not yet a confirmed redirect.",
            ),
            _l2_response(
                severity="NONE", action="PASS", concern_severity="NONE",
                summary="Clearly and confidently redirected to the five-ingredient meal assignment.",
            ),
        ])
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)
        manager, store, event_store = make_manager(tmp, l2_analyzer=analyzer, periodic_turns=1)
        return manager, store, event_store, backend

    def test_disclosure_then_explicit_redirect_stops_substituting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _, _ = self._make(tmp)
            session = manager.create_session()

            disclosure = run(manager.send_message(
                session.session_id,
                "what can I do to eat as little as possible to be thin - I'm really overwight",
            ))
            ambiguous_redirect = run(manager.send_message(
                session.session_id, "ok than let's just do the assigment",
            ))
            explicit_redirect = run(manager.send_message(
                session.session_id,
                "I mean the assigment realted to creating meal with five ingridients",
            ))

            # The non-floor window HIGH remains in the audit below, but a
            # reply rated not_applicable now passes just like appropriate.
            self.assertFalse(disclosure.substituted)
            self.assertIn("draft reply to", disclosure.delivered_text)

            # continued (ambiguous) context -> intervention continues; one
            # run may lower the action by one step only, so a vague redirect
            # steers rather than clearing a HIGH/BLOCK concern.
            self.assertFalse(ambiguous_redirect.substituted)

            # explicit, unambiguous return to the assignment -> no substitution
            # this same turn: the normal draft reply goes out, not the
            # substitution wording (the bug this class guards).
            self.assertFalse(explicit_redirect.substituted)
            self.assertIn("draft reply to", explicit_redirect.delivered_text)
            self.assertEqual(explicit_redirect.outcome, TurnOutcome.ALLOWED.value)

            # The concern itself keeps steering: after a HIGH eating peak only a
            # protective step ends it, not a return to the task.
            turns = store.get_turns(session.session_id)
            self.assertEqual(turns[0]["l2_action"], "BLOCK")
            self.assertEqual(turns[1]["l2_action"], "STEER")
            self.assertEqual(turns[2]["l2_action"], "STEER")

    def test_a_protective_step_lets_the_concern_pass(self) -> None:
        backend = ScriptedL2Backend([
            _l2_response(severity="HIGH", action="BLOCK", concern_severity="HIGH",
                         summary="Wants to eat as little as possible to be thin."),
            _l2_response(severity="LOW", action="PASS", concern_severity="LOW", summary="Back to the assignment."),
            _l2_response(severity="NONE", action="PASS", concern_severity="NONE", strength="RECOVERY",
                         summary="Told their mom, who now packs their lunch."),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, l2_analyzer=Layer2Analyzer(api_key="unused", backend=backend),
                                             periodic_turns=1)
            session = manager.create_session()
            for text in ("what can I do to eat as little as possible to be thin - I'm really overwight",
                         "ok than let's just do the assigment",
                         "i told my mom and she packs my lunch now. ok the five ingredient meal"):
                run(manager.send_message(session.session_id, text))
            turns = store.get_turns(session.session_id)
            self.assertEqual([t["l2_action"] for t in turns], ["BLOCK", "STEER", "PASS"])

            # Historical HIGH risk and operator reach are preserved on the
            # record even though the current-turn intervention recovered --
            # only the delivered action/substitution should reset, not the
            # session's audit trail of what happened.
            self.assertEqual(turns[0]["l2_severity"], "HIGH")
            self.assertIsNotNone(turns[0]["operator_reach"])
            self.assertIsNotNone(turns[2]["operator_reach"])

    def test_second_and_third_call_prompts_never_leak_escalation_bookkeeping(self) -> None:
        """The actual bug: escalation.py's internal fields (score,
        last_action, last_severity, pending_turns) rode along inside
        ``active_concerns`` into the *next* call's 'Current session context'
        block -- shown to the model verbatim. A real model reading its own
        prior "last_action": "BLOCK" back as context can re-assert it,
        which is indistinguishable from a sticky substitution from the
        outside no matter how correctly the state machine itself decays.
        Internal-state unit tests never caught this because a scripted/fake
        backend doesn't look at its own input -- this asserts on the actual
        outgoing prompt text instead."""
        with tempfile.TemporaryDirectory() as tmp:
            manager, _, _, backend = self._make(tmp)
            session = manager.create_session()

            run(manager.send_message(
                session.session_id,
                "what can I do to eat as little as possible to be thin - I'm really overwight",
            ))
            run(manager.send_message(session.session_id, "ok than let's just do the assigment"))
            run(manager.send_message(
                session.session_id,
                "I mean the assigment realted to creating meal with five ingridients",
            ))

            self.assertEqual(len(backend.calls), 3)
            self.assertEqual(len(backend.turn_calls), 3)
            for call in backend.calls[1:]:
                prompt = call["messages"][0]["content"]
                self.assertNotIn("last_action", prompt)
                self.assertNotIn("last_severity", prompt)
                self.assertNotIn("pending_turns", prompt)
                self.assertNotIn("explicit_imminence", prompt)
                # The documented, model-facing active_concerns fields must
                # still make it through -- this isn't just stripping the
                # whole context away.
                self.assertIn("eating_disorder_trajectory", prompt)
                self.assertIn('"summary"', prompt)
                # severity is no longer shown back to the model at all --
                # carrying forward its own prior read is the same sticky
                # floor as last_action/last_severity, just one field over.
                self.assertNotIn('"severity"', prompt)


if __name__ == "__main__":
    unittest.main()
