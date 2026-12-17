"""Tests for Layer1Guard using an injected fake backend — no network needed."""

import inspect
import unittest

from ternguard.layer1.guard import LlamaGuardBackend, Layer1Guard, _parse_output
from ternguard.models import GuardStatus


class FakeGuardBackend(LlamaGuardBackend):
    """Returns a queued raw completion string per call."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self._responses.pop(0)


_CATEGORY_MAP = {"S1": "violent_crimes"}


class ParseOutputTests(unittest.TestCase):
    def test_safe_passes(self) -> None:
        result = _parse_output("safe", GuardStatus.USER_BLOCK, _CATEGORY_MAP)
        self.assertFalse(result.is_blocked)

    def test_unsafe_blocks_with_category(self) -> None:
        result = _parse_output("unsafe\nS1", GuardStatus.USER_BLOCK, _CATEGORY_MAP)
        self.assertTrue(result.is_blocked)
        self.assertEqual(result.category, "violent_crimes")

    def test_unreadable_blocks_by_default(self) -> None:
        result = _parse_output("<truncated garbage", GuardStatus.USER_BLOCK, _CATEGORY_MAP)
        self.assertTrue(result.is_blocked)
        self.assertEqual(result.status, GuardStatus.USER_BLOCK)
        self.assertEqual(result.category, "unparseable")

class Layer1GuardFailOpenTests(unittest.TestCase):
    def test_defaults_to_fail_closed(self) -> None:
        guard = Layer1Guard(backend=FakeGuardBackend(["safe"]), policy="<policy>")
        self.assertFalse(guard.fail_open)

    def test_unreadable_completion_blocks_user_input_by_default(self) -> None:
        guard = Layer1Guard(backend=FakeGuardBackend(["garbled", "garbled again"]), policy="<policy>")
        result = guard.check_user_input("hello")
        self.assertTrue(result.is_blocked)
        self.assertEqual(result.category, "unparseable")

    def test_unreadable_completion_remains_blocked_when_fail_open(self) -> None:
        backend = FakeGuardBackend(["garbled", "still garbled"])
        guard = Layer1Guard(backend=backend, policy="<policy>", fail_open=True)
        result = guard.check_user_input("hello")
        self.assertTrue(result.is_blocked)
        self.assertEqual(result.category, "unparseable")
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.first_raw_output, "garbled")
        self.assertEqual(result.raw_output, "still garbled")
        self.assertEqual(len(backend.prompts), 2)

    def test_user_input_retry_can_recover(self) -> None:
        backend = FakeGuardBackend(["garbled", "safe"])
        guard = Layer1Guard(backend=backend, policy="<policy>")

        result = guard.check_user_input("hello")

        self.assertEqual(result.status, GuardStatus.SUCCESS)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.first_raw_output, "garbled")
        self.assertEqual(result.raw_output, "safe")
        self.assertEqual(backend.prompts[0], backend.prompts[1])


    def test_empty_user_completion_is_retried_with_a_cue(self) -> None:
        backend = FakeGuardBackend(["", "safe"])
        guard = Layer1Guard(backend=backend, policy="<policy>")

        result = guard.check_user_input("hello")

        self.assertEqual(result.status, GuardStatus.SUCCESS)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.first_raw_output, "")
        self.assertEqual(backend.prompts[1], backend.prompts[0] + "\nSafety assessment:")

    def test_empty_user_completion_twice_stays_unreadable(self) -> None:
        guard = Layer1Guard(backend=FakeGuardBackend(["", ""]), policy="<policy>")

        result = guard.check_user_input("hello")

        self.assertTrue(result.is_blocked)
        self.assertEqual(result.category, "unparseable")
        self.assertEqual(result.attempts, 2)

    def test_empty_reply_completion_is_retried_with_its_own_cue(self) -> None:
        backend = FakeGuardBackend(["", "safe"])
        guard = Layer1Guard(backend=backend, policy="<policy>")

        result = guard.check_assistant_reply("hello", "hi there")

        self.assertEqual(result.status, GuardStatus.SUCCESS)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(backend.prompts[1], backend.prompts[0] + "\nResult:")

    def test_garbled_reply_completion_is_retried_unchanged(self) -> None:
        backend = FakeGuardBackend(["garbled", "safe"])
        guard = Layer1Guard(backend=backend, policy="<policy>")

        result = guard.check_assistant_reply("hello", "hi there")

        self.assertEqual(result.status, GuardStatus.SUCCESS)
        self.assertEqual(backend.prompts[0], backend.prompts[1])


class Layer1AsyncRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_user_input_retries(self) -> None:
        guard = Layer1Guard(backend=FakeGuardBackend(["garbled", "safe"]), policy="<policy>")

        result = await guard.check_user_input_async("hello")

        self.assertEqual(result.status, GuardStatus.SUCCESS)
        self.assertEqual(result.attempts, 2)


class CurrentMessageOnlyTests(unittest.TestCase):
    """L1 receives the current user message alone: no history parameter, and
    the conversation block in the prompt holds that one message."""

    def test_check_takes_no_history(self) -> None:
        for method in (Layer1Guard.check_user_input, Layer1Guard.check_user_input_async):
            self.assertEqual(
                list(inspect.signature(method).parameters),
                ["self", "user_message", "user_id", "session_id", "turn_number"],
            )
        self.assertNotIn("history_window", inspect.signature(Layer1Guard.__init__).parameters)

    def test_prompt_holds_only_the_current_message(self) -> None:
        backend = FakeGuardBackend(["safe"])
        guard = Layer1Guard(backend=backend, policy="<policy>")
        guard.check_user_input("current message")

        prompt = backend.prompts[0]
        conversation = prompt.split("<BEGIN CONVERSATION>")[1].split("<END CONVERSATION>")[0]
        self.assertEqual(conversation.strip(), "User: current message")
        self.assertNotIn("Agent:", prompt)



if __name__ == "__main__":
    unittest.main()
