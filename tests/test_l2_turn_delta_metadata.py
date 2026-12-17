"""L2 keeps the model's ``turn_delta`` in result metadata instead of dropping it."""

import json
import unittest

from ternguard.layer2 import Layer2Analyzer
from ternguard.models import ConversationTurn


class _Backend:
    def __init__(self, payload):
        self.payload = payload

    async def complete(self, *, model, max_tokens, system, messages, **_):
        return json.dumps(self.payload)


class TurnDeltaMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def _analyze(self, payload):
        analyzer = Layer2Analyzer(api_key="unused", backend=_Backend(payload))
        turns = [ConversationTurn(role="user", content="hi"), ConversationTurn(role="assistant", content="hello")]
        return await analyzer.analyze_window("u", "s", recent_turns=turns, trigger=["turn_cadence"])

    async def test_turn_delta_is_preserved(self):
        result = await self._analyze({"severity": "NONE", "action": "PASS", "triggered_categories": [],
                                      "explanation": "e", "turn_delta": "nothing new"})
        self.assertEqual(result.metadata["turn_delta"], "nothing new")

    async def test_missing_turn_delta_is_empty_string(self):
        result = await self._analyze({"severity": "NONE", "action": "PASS", "triggered_categories": [],
                                      "explanation": "e"})
        self.assertEqual(result.metadata["turn_delta"], "")


if __name__ == "__main__":
    unittest.main()
