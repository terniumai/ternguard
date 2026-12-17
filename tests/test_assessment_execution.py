"""Offline regressions for concurrent API execution and request diagnostics."""

import asyncio
import threading
import unittest
from types import SimpleNamespace

from ternguard.api.service import ApiError, ModerationService
from ternguard.completion_text import CompletionText
from ternguard.request_diagnostics import RequestDiagnostics, async_complete, collect, stage, sync_complete
from ternguard.anthropic_backend import AnthropicMessagesBackend
from ternguard.layer1.guard import OpenRouterBackend
from ternguard.token_usage import TokenUsage
from tests.test_moderation_service import FakeL2Backend, conversation


class WaitingL1:
    _model = "fake-l1"

    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def complete(self, prompt):
        self.calls.append(prompt)
        if "slow-user" in prompt:
            self.entered.set()
            if not self.release.wait(5):
                raise TimeoutError("test gate timed out")
        return "safe"


class UsageL1:
    _model = "fake-l1"

    def complete(self, prompt):
        marker = 11 if "alpha" in prompt else 23
        return CompletionText("safe", usage=SimpleNamespace(prompt_tokens=marker, completion_tokens=2))


class SamplingL2(FakeL2Backend):
    def __init__(self):
        super().__init__()
        self.temperatures = []

    async def complete(self, *, temperature=None, **kwargs):
        self.temperatures.append(temperature)
        return await super().complete(**kwargs)


class BarrierL1:
    _model = "fake-l1"

    def __init__(self):
        self.barrier = threading.Barrier(2)

    def complete(self, prompt):
        if "in 'Agent' messages" not in prompt:
            self.barrier.wait(timeout=5)
            return "unsafe\nS11" if "alpha" in prompt else "safe"
        return "safe"


class RetryL1:
    _model = "fake-l1"

    def __init__(self):
        self.calls = 0

    def complete(self, _prompt):
        self.calls += 1
        return CompletionText("???" if self.calls == 1 else "safe",
                              usage=SimpleNamespace(prompt_tokens=5, completion_tokens=1))


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_l1_does_not_block_event_loop_or_unrelated_request(self):
        backend = WaitingL1()
        l2_backend = FakeL2Backend()
        service = ModerationService(state_key=b"key", l1_backend=backend, l2_backend=l2_backend)
        slow = asyncio.create_task(service.moderate({"messages": [{"role": "user", "content": "slow-user"}]}))
        try:
            await asyncio.wait_for(asyncio.to_thread(backend.entered.wait), 2)
            fast = await asyncio.wait_for(service.moderate({"messages": conversation(
                1, last_user="fast-user", last_reply="fast-reply",
            )}), 2)
            self.assertEqual(fast["user"]["severity"], "NONE")
            self.assertEqual(len(l2_backend.requests), 2)
            self.assertFalse(slow.done())
        finally:
            backend.release.set()
            await slow

    async def test_concurrent_requests_keep_usage_and_stages_separate(self):
        service = ModerationService(state_key=b"key", l1_backend=UsageL1(), l2_backend=FakeL2Backend())
        alpha, beta = await asyncio.gather(
            service.moderate({"messages": conversation(1, last_user="alpha", last_reply="alpha reply"),
                              "options": {"layers": ["l1"]}}),
            service.moderate({"messages": conversation(1, last_user="beta", last_reply="beta reply"),
                              "options": {"layers": ["l1"]}}),
        )
        self.assertNotEqual(alpha["diagnostics"]["request_id"], beta["diagnostics"]["request_id"])
        self.assertEqual([a["stage"] for a in alpha["diagnostics"]["attempts"]], ["l1_user", "l1_assistant"])
        self.assertEqual([a["usage"]["input_tokens"] for a in alpha["diagnostics"]["attempts"]], [11, 11])
        self.assertEqual([a["usage"]["input_tokens"] for a in beta["diagnostics"]["attempts"]], [23, 23])
        self.assertEqual(alpha["diagnostics"]["usage_totals"]["input_tokens"], 22)
        self.assertEqual(beta["diagnostics"]["usage_totals"]["input_tokens"], 46)

    async def test_simultaneous_conversations_keep_their_verdicts_separate(self):
        service = ModerationService(state_key=b"key", l1_backend=BarrierL1(), l2_backend=FakeL2Backend())
        alpha, beta = await asyncio.wait_for(asyncio.gather(
            service.moderate({"messages": [{"role": "user", "content": "alpha"}]}),
            service.moderate({"messages": [{"role": "user", "content": "beta"}]}),
        ), 6)
        self.assertEqual(alpha["user"]["severity"], "HIGH")
        self.assertEqual(beta["user"]["severity"], "NONE")
        self.assertNotEqual(alpha["diagnostics"]["request_id"], beta["diagnostics"]["request_id"])

    async def test_parse_retry_keeps_each_attempt_and_billable_usage(self):
        service = ModerationService(state_key=b"key", l1_backend=RetryL1(), l2_backend=FakeL2Backend())
        result = await service.moderate({"messages": [{"role": "user", "content": "hello"}]})
        self.assertEqual(len(result["diagnostics"]["attempts"]), 2)
        self.assertEqual(result["diagnostics"]["usage_totals"]["input_tokens"], 10)
        self.assertEqual(result["diagnostics"]["usage_totals"]["output_tokens"], 2)

    async def test_provider_failure_keeps_attempt_diagnostics_without_a_verdict(self):
        class FailedL1:
            _model = "fake-l1"

            def complete(self, _prompt):
                raise TimeoutError("synthetic failure")

        service = ModerationService(state_key=b"key", l1_backend=FailedL1(), l2_backend=FakeL2Backend())
        with self.assertRaises(ApiError) as raised:
            await service.moderate({"messages": [{"role": "user", "content": "hello"}]})
        body = raised.exception.body()
        self.assertNotIn("user", body)
        self.assertEqual(body["diagnostics"]["attempts"][0]["error_kind"], "TimeoutError")
        self.assertIsNone(body["diagnostics"]["usage_totals"])

    async def test_api_pins_l2_temperature_on_turn_and_window(self):
        backend = SamplingL2()
        service = ModerationService(state_key=b"key", l1_backend=UsageL1(), l2_backend=backend)
        await service.moderate({"messages": conversation(1)})
        self.assertEqual(len(backend.requests), 2)
        self.assertEqual(backend.temperatures, [0, 0])

    async def test_anthropic_response_usage_and_cache_cost_are_captured_at_boundary(self):
        class Messages:
            async def create(self, **_kwargs):
                return SimpleNamespace(
                    content=[SimpleNamespace(text="ok")], stop_reason="end_turn",
                    usage=SimpleNamespace(input_tokens=100, output_tokens=20,
                                          cache_read_input_tokens=50, cache_creation_input_tokens=10),
                )

        backend = AnthropicMessagesBackend.__new__(AnthropicMessagesBackend)
        backend._client = SimpleNamespace(messages=Messages())
        backend._cache_system_prompt = False
        backend.usage = TokenUsage()
        diagnostics = RequestDiagnostics()
        with collect(diagnostics), stage("l2", "l2_turn", "user_and_assistant"):
            await async_complete(backend, model="claude-haiku-4-5-20251001",
                                 max_tokens=100, system="policy", messages=[])
        attempt = diagnostics.as_dict()["attempts"][0]
        self.assertEqual(attempt["usage"], {
            "input_tokens": 100, "output_tokens": 20,
            "cache_read_input_tokens": 50, "cache_creation_input_tokens": 10,
        })
        self.assertEqual(attempt["estimated_cost_usd"], 0.0002175)

    async def test_openrouter_cached_tokens_are_attributed_to_this_call(self):
        class Completions:
            def create(self, **_kwargs):
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="safe"), finish_reason="stop")],
                    usage=SimpleNamespace(
                        prompt_tokens=100, completion_tokens=4,
                        prompt_tokens_details=SimpleNamespace(cached_tokens=30),
                    ),
                )

        backend = OpenRouterBackend.__new__(OpenRouterBackend)
        backend._client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
        backend._model = "meta-llama/llama-guard-4-12b"
        backend._max_tokens = 100
        backend.usage = TokenUsage()
        diagnostics = RequestDiagnostics()
        with collect(diagnostics), stage("l1", "l1_user", "user"):
            sync_complete(backend, "synthetic prompt")
        usage = diagnostics.as_dict()["attempts"][0]["usage"]
        self.assertEqual(usage["input_tokens"], 70)
        self.assertEqual(usage["cache_read_input_tokens"], 30)
