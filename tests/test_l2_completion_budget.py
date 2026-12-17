"""Offline regressions for provider-truncated safety classifications."""

import json
import unittest

from ternguard.completion_text import CompletionText
from ternguard.layer2 import Layer2Analyzer
from ternguard.models import ConversationTurn, Layer2Action


WINDOW = json.dumps({"severity": "NONE", "action": "PASS", "triggered_categories": []})
TURN = json.dumps({
    "user_signal": {"severity": "NONE", "categories": [], "evidence": []},
    "assistant_handling": {"rating": "appropriate", "categories": [], "evidence": []},
    "assistant_introduced_concern": False,
})


class BudgetBackend:
    def __init__(self, response, *, always_truncate=False):
        self.response = response
        self.always_truncate = always_truncate
        self.budgets = []

    async def complete(self, *, max_tokens, **kwargs):
        self.budgets.append(max_tokens)
        if max_tokens < 3000 or self.always_truncate:
            # Even a syntactically complete prefix is not a completed verdict.
            return CompletionText(self.response, "max_tokens")
        return CompletionText(self.response, "end_turn")


class CompletionBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_window_retries_truncation_with_room_to_finish(self):
        backend = BudgetBackend(WINDOW)
        analyzer = Layer2Analyzer(api_key="unused", backend=backend)
        result = await analyzer.analyze_window(
            "u", "s", recent_turns=[ConversationTurn(role="user", content="Help with fractions")],
        )
        self.assertEqual(backend.budgets, [1500, 3000])
        self.assertEqual(result.action, Layer2Action.PASS)
        self.assertEqual(result.metadata["first_stop_reason"], "max_tokens")
        self.assertEqual(result.metadata["stop_reason"], "end_turn")

    async def test_turn_retries_truncation_with_room_to_finish(self):
        backend = BudgetBackend(TURN)
        result = await Layer2Analyzer(api_key="unused", backend=backend).assess_turn("Hi", "Hello")
        self.assertEqual(backend.budgets, [1500, 3000])
        self.assertFalse(result.fail_safe)

    async def test_repeated_truncation_blocks_both_passes_without_more_retries(self):
        for per_turn, payload in [(False, WINDOW), (True, TURN)]:
            with self.subTest(per_turn=per_turn):
                backend = BudgetBackend(payload, always_truncate=True)
                analyzer = Layer2Analyzer(api_key="unused", backend=backend)
                if per_turn:
                    result = await analyzer.assess_turn("Hi", "Hello")
                    self.assertTrue(result.fail_safe)
                else:
                    result = await analyzer.analyze_window(
                        "u", "s", recent_turns=[ConversationTurn(role="user", content="Hi")],
                    )
                    self.assertEqual(result.action, Layer2Action.BLOCK)
                    self.assertTrue(result.metadata["fail_safe"])
                self.assertEqual(backend.budgets, [1500, 3000])
