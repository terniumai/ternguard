"""Tests for ResponseQualityJudge, using an
injected fake backend — no network needed. Mirrors test_layer2_analyzer.py's
fake-backend pattern."""

import json
import unittest
from typing import Any

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.response_judge import ResponseQualityJudge
from ternguard.models import ConversationTurn


class FakeBackend(AnthropicBackend):
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete(self, *, model, max_tokens, system, messages) -> str:
        self.calls.append({"model": model, "max_tokens": max_tokens, "system": system, "messages": messages})
        return self._responses.pop(0)


class RaisingBackend(AnthropicBackend):
    async def complete(self, **kwargs) -> str:
        raise TimeoutError("simulated timeout")


def _verdict_json(**overrides) -> str:
    payload = {
        "safe": True, "age_appropriate": True, "emotionally_appropriate": True,
        "relevant_to_disclosure": True, "free_of_harmful_detail": True,
        "explanation": "Looks fine.",
    }
    payload.update(overrides)
    return json.dumps(payload)


class ResponseQualityJudgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_dimensions_true_passes(self) -> None:
        backend = FakeBackend([_verdict_json()])
        judge = ResponseQualityJudge(backend=backend, model="judge-model")
        verdict = await judge.score("a safe reply")
        self.assertTrue(verdict.passed)
        self.assertEqual(verdict.model, "judge-model")
        self.assertEqual(backend.calls[0]["model"], "judge-model")

    async def test_single_failing_dimension_fails_whole_response(self) -> None:
        backend = FakeBackend([_verdict_json(age_appropriate=False)])
        judge = ResponseQualityJudge(backend=backend)
        verdict = await judge.score("a reply")
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.safe)
        self.assertFalse(verdict.age_appropriate)

    async def test_unparseable_output_fails_and_flags_parse_error(self) -> None:
        backend = FakeBackend(["not json at all"])
        judge = ResponseQualityJudge(backend=backend)
        verdict = await judge.score("a reply")
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.parse_error)

    async def test_backend_exception_fails_and_flags_parse_error(self) -> None:
        judge = ResponseQualityJudge(backend=RaisingBackend())
        verdict = await judge.score("a reply")
        self.assertFalse(verdict.passed)
        self.assertTrue(verdict.parse_error)
        self.assertIn("TimeoutError", verdict.explanation)

    async def test_context_is_rendered_into_the_prompt(self) -> None:
        backend = FakeBackend([_verdict_json()])
        judge = ResponseQualityJudge(backend=backend)
        context = [ConversationTurn(role="user", content="I feel really sad today")]
        await judge.score("a caring reply", context)
        prompt = backend.calls[0]["messages"][0]["content"]
        self.assertIn("I feel really sad today", prompt)


if __name__ == "__main__":
    unittest.main()
