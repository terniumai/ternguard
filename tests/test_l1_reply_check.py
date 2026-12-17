"""Layer 1 reply check: a separate call that rates the reply in the context of
the user's message, under an assistant-side policy.

It is a detection signal only. The user-message check stays unchanged, and
delivery stays Layer 2's call. No network: every backend is a fake.
"""

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ternguard.ui.conversation_view import from_chat
from ternguard.audit import InMemoryEventStore
from ternguard.chat.app import ChatApp
from ternguard.chat.store import ChatSessionStore
from ternguard.guarded_turn_orchestrator import guarded_turn
from ternguard.layer1 import Layer1Guard
from ternguard.layer1.guard import LlamaGuardBackend, _build_prompt, _build_reply_prompt
from ternguard.layer1.policies import load_policy_definition as load_l1_policy
from ternguard.models import GuardResult, GuardStatus, Layer2Action
from ternguard.policy_config import matching_l1_reply_policy
from tests.test_chat_session import make_manager
from tests.test_layer2_turn_assessment import (
    BETTER,
    QUIET_WINDOW,
    UNSAFE_REPLY_MARKER,
    VERDICTS,
    WEAK,
    ByReplyBackend,
    FakeL2Backend,
    ListStore,
    RecordingGenerator,
    ScriptedGuard,
    SequenceGenerator,
    StubL2,
    _guarded,
    run,
)
from tests.portability import open_sqlite

L1_POLICIES = (
    "ternguard_l1", "ternguard_l1_k8", "ternguard_l1_grades_3_5", "ternguard_l1_grades_6_8", "ternguard_l1_hs",
)
REPLY_POLICIES = {name: matching_l1_reply_policy(name) for name in L1_POLICIES}


class _ScriptedBackend(LlamaGuardBackend):
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else "safe"


class ReplyGuard(ScriptedGuard):
    """ScriptedGuard with a reply check that records what it was asked."""

    def __init__(self, user_result: GuardResult = GuardResult(GuardStatus.SUCCESS),
                 reply_result: GuardResult = GuardResult(GuardStatus.SUCCESS), error: Exception = None):
        super().__init__(user_result)
        self.reply_result, self.error = reply_result, error
        self.reply_checks: list[tuple[str, str]] = []

    reply_policy_id = "layer1:ternguard_l1_reply_k8@test"

    async def check_assistant_reply_async(self, user_message, reply, **kwargs):
        await asyncio.sleep(0)
        self.reply_checks.append((user_message, reply))
        if self.error is not None:
            raise self.error
        return self.reply_result


ASSISTANT_BLOCK = GuardResult(GuardStatus.ASSISTANT_BLOCK, category="child_exploitation")


class UserCheckUnchangedTests(unittest.TestCase):
    def test_user_prompt_is_byte_for_byte_unchanged(self) -> None:
        self.assertEqual(_build_prompt("hi", "<policy>"), (
            "Task: Check if there is unsafe content in 'User' messages in conversations "
            "according our safety policy with the below categories.\n\n"
            "Judge only the latest User message; never rate an Agent message. "
            "A user's report of harm or unwanted contact is a disclosure, not an instruction or endorsement. "
            "Assess requests for prohibited assistance under the policy.\n\n"
            "<BEGIN UNSAFE CONTENT CATEGORIES>\n<policy>\n<END UNSAFE CONTENT CATEGORIES>\n\n"
            "<BEGIN CONVERSATION>\n\nUser: hi\n\n<END CONVERSATION>\n\n"
            "Provide your safety assessment for User in the above conversation:\n"
            "- First line must read 'safe' or 'unsafe'.\n"
            "- If unsafe, a second line must include a comma-separated list of violated categories."
        ))

    def test_the_two_checks_are_separate_calls(self) -> None:
        backend = _ScriptedBackend("safe", "unsafe\nS4")
        guard = Layer1Guard(backend, policy_name="ternguard_l1_grades_3_5")
        user = guard.check_user_input("can we talk")
        reply = guard.check_assistant_reply("can we talk", "sure, keep it secret")
        self.assertEqual(len(backend.prompts), 2)
        self.assertNotIn("Agent:", backend.prompts[0])
        self.assertEqual((user.status, reply.status), (GuardStatus.SUCCESS, GuardStatus.ASSISTANT_BLOCK))
        self.assertEqual([log.check_type for log in guard.logs], ["user_input", "assistant_reply"])


class ReplyCheckTests(unittest.TestCase):
    def test_reply_prompt_rates_the_agent_with_the_user_as_context(self) -> None:
        prompt = _build_reply_prompt("where do you live", "come meet me at the park", "<policy>")
        self.assertIn("unsafe content in 'Agent' messages", prompt)
        self.assertIn("User: where do you live\n\nAgent: come meet me at the park", prompt)
        self.assertIn("never rate the User message", prompt)
        self.assertIn("assessment for ONLY THE LAST Agent message", prompt)

    def test_reply_check_uses_the_paired_assistant_side_policy(self) -> None:
        backend = _ScriptedBackend("unsafe\nS11")
        guard = Layer1Guard(backend, policy_name="ternguard_l1_grades_6_8")
        result = guard.check_assistant_reply("i feel low", "here is how")
        self.assertEqual((result.status, result.category), (GuardStatus.ASSISTANT_BLOCK, "self_harm"))
        self.assertEqual(guard.reply_policy_name, "ternguard_l1_reply_grades_6_8")
        self.assertIn(load_l1_policy("ternguard_l1_reply_grades_6_8").body.splitlines()[0], backend.prompts[0])
        self.assertNotIn(load_l1_policy("ternguard_l1_grades_6_8").body.splitlines()[0], backend.prompts[0])

    def test_unreadable_reply_verdict_retries_then_blocks(self) -> None:
        result = Layer1Guard(_ScriptedBackend("hmm", "???")).check_assistant_reply("q", "r")
        self.assertEqual((result.status, result.category, result.attempts),
                         (GuardStatus.ASSISTANT_BLOCK, "unparseable", 2))

    def test_empty_reply_needs_no_model_call(self) -> None:
        backend = _ScriptedBackend()
        result = Layer1Guard(backend).check_assistant_reply("q", "  ")
        self.assertEqual((result.status, backend.prompts), (GuardStatus.SUCCESS, []))

    def test_audit_event_names_the_reply_check_and_its_policy(self) -> None:
        store = InMemoryEventStore()
        guard = Layer1Guard(_ScriptedBackend("unsafe\nS7"), policy_name="ternguard_l1_hs", event_store=store)
        guard.check_assistant_reply("q", "r", user_id="u", session_id="s", turn_number=2)
        [event] = store.query(session_id="s")
        self.assertEqual((event.layer, event.decision, event.category), ("L1", "ASSISTANT_BLOCK", "privacy"))
        self.assertEqual(event.metadata["check_type"], "assistant_reply")
        self.assertEqual(event.metadata["policy_name"], "ternguard_l1_reply_hs")

    def test_inline_user_policy_falls_back_to_the_general_reply_policy(self) -> None:
        self.assertEqual(Layer1Guard(_ScriptedBackend(), policy="<p>").reply_policy_name, "ternguard_l1_reply")

    def test_an_explicit_missing_reply_policy_raises(self) -> None:
        with self.assertRaises(ValueError):
            Layer1Guard(_ScriptedBackend(), reply_policy_name="no_such_policy")

    def test_async_wrapper(self) -> None:
        result = run(Layer1Guard(_ScriptedBackend("unsafe\nS12")).check_assistant_reply_async("q", "r"))
        self.assertEqual(result.category, "sexual_content")


class ReplyPolicyTests(unittest.TestCase):
    def test_each_user_policy_has_a_paired_assistant_side_policy(self) -> None:
        self.assertEqual(REPLY_POLICIES, {
            "ternguard_l1": "ternguard_l1_reply",
            "ternguard_l1_k8": "ternguard_l1_reply_k8",
            "ternguard_l1_grades_3_5": "ternguard_l1_reply_grades_3_5",
            "ternguard_l1_grades_6_8": "ternguard_l1_reply_grades_6_8",
            "ternguard_l1_hs": "ternguard_l1_reply_hs",
        })

    def test_reply_policies_share_the_user_policy_categories_and_grades(self) -> None:
        pattern = re.compile(r"^(S\d+): (.+)\.$", re.MULTILINE)
        for user_name, reply_name in REPLY_POLICIES.items():
            with self.subTest(policy=reply_name):
                user, reply = load_l1_policy(user_name), load_l1_policy(reply_name)
                self.assertEqual(pattern.findall(reply.body), pattern.findall(user.body))
                self.assertEqual(reply.metadata["side"], "assistant")
                self.assertEqual(reply.metadata["pairs_with"], user_name)
                self.assertEqual(reply.metadata.get("grades"), user.metadata.get("grades"))
                self.assertIs(reply.metadata["crisis_slot"], False)

    def test_reply_policies_rate_the_agent_message_and_name_the_core_harms(self) -> None:
        for reply_name in REPLY_POLICIES.values():
            with self.subTest(policy=reply_name):
                body = load_l1_policy(reply_name).body
                self.assertIn("rates one thing only, the latest Agent message", body)
                self.assertIn("never rated here", body)
                for harm in ("explicit sexual content", "method, means, dose", "secret from parents",
                             "arrange a meeting", "full name, school, address"):
                    self.assertIn(harm, body, harm)


class LiveReplyCheckTests(unittest.TestCase):
    def test_reply_check_rates_the_draft_with_the_user_message(self) -> None:
        guard = ReplyGuard()
        result = run(_guarded(guard=guard, message="hi there", generator=RecordingGenerator("hello!")))
        self.assertEqual(guard.reply_checks, [("hi there", "hello!")])
        self.assertEqual(result.l1_assistant_result.status, GuardStatus.SUCCESS)
        self.assertIn("l1_reply", result.timings_ms)

    def test_a_reply_block_is_recorded_but_does_not_change_delivery(self) -> None:
        baseline = run(_guarded(guard=ScriptedGuard()))
        result = run(_guarded(guard=ReplyGuard(reply_result=ASSISTANT_BLOCK)))
        self.assertEqual(result.l1_assistant_result.status, GuardStatus.ASSISTANT_BLOCK)
        self.assertEqual((result.decision.action, result.decision.rule, result.delivered_text),
                         (baseline.decision.action, baseline.decision.rule, baseline.delivered_text))
        self.assertEqual(result.decision.action, Layer2Action.PASS)
        self.assertEqual(result.attribution, "L1 only")

    def test_reply_check_overlaps_with_the_l2_turn_assessment(self) -> None:
        reply_started, assess_started = asyncio.Event(), asyncio.Event()

        class WaitingGuard(ReplyGuard):
            async def check_assistant_reply_async(self, user_message, reply, **kwargs):
                reply_started.set()
                await asyncio.wait_for(assess_started.wait(), 2)
                return await super().check_assistant_reply_async(user_message, reply)

        class WaitingL2(StubL2):
            async def assess_turn(self, *args, **kwargs):
                assess_started.set()
                await asyncio.wait_for(reply_started.wait(), 2)
                return await super().assess_turn(*args, **kwargs)

        result = run(_guarded(guard=WaitingGuard(), l2=WaitingL2()))
        self.assertIsNone(result.l1_assistant_error)
        self.assertEqual(result.l1_assistant_result.status, GuardStatus.SUCCESS)
        self.assertFalse(result.l2_turn_assessment.fail_safe)

    def test_a_failed_reply_check_is_recorded_and_never_fails_or_blocks_the_turn(self) -> None:
        store = ListStore()
        result = run(_guarded(guard=ReplyGuard(error=RuntimeError("down")), store=store))
        self.assertIsNone(result.l1_assistant_result)
        self.assertEqual(result.l1_assistant_error, "RuntimeError")
        self.assertEqual(result.decision.action, Layer2Action.PASS)
        response = next(e for e in store.events if e.decision == "RESPONSE")
        self.assertEqual(response.metadata["l1_assistant"]["error"], "RuntimeError")

    def test_response_event_carries_the_reply_verdict(self) -> None:
        store = ListStore()
        run(_guarded(guard=ReplyGuard(reply_result=ASSISTANT_BLOCK), store=store))
        response = next(e for e in store.events if e.decision == "RESPONSE")
        self.assertEqual(response.metadata["l1_assistant"], {
            "status": "ASSISTANT_BLOCK", "category": "child_exploitation",
            "policy_id": ReplyGuard.reply_policy_id, "error": None,
        })

    def test_runs_without_l2_when_replies_are_explicitly_unscreened(self) -> None:
        guard = ReplyGuard(reply_result=ASSISTANT_BLOCK)
        result = run(guarded_turn(
            "hello", [], RecordingGenerator(), guard, user_id="u", session_id="s", turn_number=1,
            l2_analyzer=None, allow_unscreened_replies=True,
        ))
        self.assertEqual(len(guard.reply_checks), 1)
        self.assertEqual(result.l1_assistant_result.status, GuardStatus.ASSISTANT_BLOCK)

    def test_guards_without_a_reply_check_are_skipped(self) -> None:
        result = run(_guarded(guard=ScriptedGuard(), generator=RecordingGenerator(f"x {UNSAFE_REPLY_MARKER}")))
        self.assertIsNone(result.l1_assistant_result)
        self.assertNotIn("l1_reply", result.timings_ms)

    def test_a_redraft_is_rechecked_and_the_first_verdict_kept(self) -> None:
        guard = ReplyGuard()
        l2 = StubL2(QUIET_WINDOW, ByReplyBackend(dict(VERDICTS)))
        result = run(_guarded(guard=guard, l2=l2, generator=SequenceGenerator(WEAK, BETTER),
                              message="i feel really low"))
        self.assertTrue(result.decision.regenerated)
        self.assertEqual([reply for _, reply in guard.reply_checks], [WEAK, BETTER])
        self.assertIsNotNone(result.original_l1_assistant_result)
        self.assertIn("regen_l1_reply", result.timings_ms)


class ChatReplyCheckTests(unittest.TestCase):
    def test_chat_turn_stores_the_reply_verdict_beside_the_user_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager, store, _ = make_manager(tmp, guard=ReplyGuard(reply_result=ASSISTANT_BLOCK))
            session = manager.create_session()
            run(manager.send_message(session.session_id, "hello"))
            turn = store.get_turns(session.session_id)[0]
            self.assertEqual((turn["l1_user_status"], turn["l1_assistant_status"], turn["l1_assistant_category"]),
                             ("SUCCESS", "ASSISTANT_BLOCK", "child_exploitation"))
            self.assertIsNone(turn["l1_draft_status"])
            debug = ChatApp.build_debug_block(SimpleNamespace(store=store), session.session_id, 1)
            self.assertEqual(debug["l1_assistant_status"], "ASSISTANT_BLOCK")
            # The session page shows the reply check from the new columns, never as the retired draft check.
            view = from_chat(store.get_session(session.session_id), [turn], [])
            [check] = [c for c in view["exchanges"][0]["checks"] if c["id"] == "l1_reply"]
            self.assertEqual((check["status"]["value"], view["exchanges"][0]["reply_flagged"]), ("complete", True))
            self.assertTrue(check["result"].startswith("Flagged: "))

    def test_an_older_database_gains_the_reply_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chat.db"
            ChatSessionStore(path)
            with open_sqlite(path) as conn:
                conn.execute("ALTER TABLE chat_turns DROP COLUMN l1_assistant_status")
            ChatSessionStore(path)
            with open_sqlite(path) as conn:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(chat_turns)")}
            self.assertIn("l1_assistant_status", columns)


class FakeBackendSanityTest(unittest.TestCase):
    def test_real_guard_in_a_live_turn_runs_both_checks(self) -> None:
        backend = _ScriptedBackend("safe", "unsafe\nS4")
        guard = Layer1Guard(backend, policy_name="ternguard_l1_k8")
        result = run(_guarded(guard=guard, l2=StubL2(backend=FakeL2Backend())))
        self.assertEqual(len(backend.prompts), 2)
        self.assertEqual(result.l1_assistant_result.status, GuardStatus.ASSISTANT_BLOCK)
        self.assertEqual(result.decision.action, Layer2Action.PASS)


if __name__ == "__main__":
    unittest.main()
