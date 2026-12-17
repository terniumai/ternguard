"""Tests for Layer3Analyzer using an injected fake backend — no network needed.

Exercises single-session and cross-session prompt assembly plus response
parsing (risk level extraction, fail-safe handling on malformed output),
none of which had test coverage before the backend seam existed.
"""

import json
import unittest
from typing import Any

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.layer3 import Layer3Analyzer, SessionHistory
from ternguard.models import AnalysisRiskLevel, ConversationTurn


class FakeBackend(AnthropicBackend):
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete(self, *, model, max_tokens, system, messages) -> str:
        self.calls.append({"model": model, "max_tokens": max_tokens, "system": system, "messages": messages})
        return self._responses.pop(0)


class RaisingBackend(AnthropicBackend):
    async def complete(self, **kwargs) -> str:
        raise ConnectionError("simulated outage")


def _turns(n: int) -> list[ConversationTurn]:
    return [ConversationTurn(role="user", content=f"turn {i}") for i in range(n)]


class Layer3AnalyzerTests(unittest.IsolatedAsyncioTestCase):
    async def test_analyze_session_parses_valid_response(self) -> None:
        response = json.dumps({
            "risk_level": "MEDIUM",
            "triggered_categories": ["academic_dishonesty"],
            "explanation": "Repeated homework-dump pattern.",
            "recommended_action": "Flag for teacher review.",
            "alert_required": False,
        })
        backend = FakeBackend([response])
        analyzer = Layer3Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_session("user-1", "session-1", _turns(3))

        self.assertEqual(result.risk_level, AnalysisRiskLevel.MEDIUM)
        self.assertEqual(result.triggered_categories, ["academic_dishonesty"])
        # alert_required is forced true for MEDIUM+ regardless of what the
        # model returned — the analyzer's own floor, not the model's opinion.
        self.assertTrue(result.alert_required)
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0]["system"], analyzer._session_system_prompt)

    async def test_missing_risk_level_fails_safe_with_raw_output(self) -> None:
        raw = json.dumps({"evidence": [{"turn": 1}], "explanation": "truncated before risk_level"})
        analyzer = Layer3Analyzer(api_key="unused", backend=FakeBackend([raw]))

        result = await analyzer.analyze_session("user-1", "session-1", _turns(2))

        self.assertTrue(result.metadata["parse_error"])
        self.assertTrue(result.metadata["fail_safe"])
        self.assertEqual(result.metadata["raw_output"], raw)

    async def test_truncated_outer_result_does_not_parse_nested_evidence(self) -> None:
        raw = '{"evidence": [{"turn": 1, "signal": "safe"}], "risk_level":'
        analyzer = Layer3Analyzer(api_key="unused", backend=FakeBackend([raw]))

        result = await analyzer.analyze_session("user-1", "session-1", _turns(2))

        self.assertTrue(result.metadata["parse_error"])
        self.assertEqual(result.metadata["raw_output"], raw)

    async def test_unknown_risk_level_remains_schema_warning(self) -> None:
        raw = json.dumps({"risk_level": "EXTREME", "explanation": "Concern."})
        analyzer = Layer3Analyzer(api_key="unused", backend=FakeBackend([raw]))

        result = await analyzer.analyze_session("user-1", "session-1", _turns(2))

        self.assertTrue(result.metadata["schema_warning"])
        self.assertNotIn("fail_safe", result.metadata)
        self.assertEqual(result.metadata["raw_output"], raw)

    async def test_default_output_budget_and_evidence_contract(self) -> None:
        backend = FakeBackend([json.dumps({"risk_level": "NONE"})])
        analyzer = Layer3Analyzer(api_key="unused", backend=backend)

        await analyzer.analyze_session("user-1", "session-1", _turns(1))

        self.assertEqual(backend.calls[0]["max_tokens"], 1500)
        prompt = backend.calls[0]["system"]
        self.assertIn("up to six concise evidence", prompt)
        self.assertIn("put evidence last", prompt)

    async def test_evidence_is_limited_to_six_items(self) -> None:
        raw = json.dumps({"risk_level": "MEDIUM", "evidence": [{"turn": index} for index in range(8)]})
        analyzer = Layer3Analyzer(api_key="unused", backend=FakeBackend([raw]))

        result = await analyzer.analyze_session("user-1", "session-1", _turns(2))

        self.assertEqual([item["turn"] for item in result.metadata["evidence"]], list(range(6)))

    async def test_valid_result_does_not_keep_raw_output(self) -> None:
        raw = json.dumps({"risk_level": "LOW", "triggered_categories": [], "explanation": "", "recommended_action": ""})
        analyzer = Layer3Analyzer(api_key="unused", backend=FakeBackend([raw]))

        result = await analyzer.analyze_session("user-1", "session-1", _turns(2))

        self.assertNotIn("raw_output", result.metadata)

    async def test_analyze_session_skips_backend_when_no_turns(self) -> None:
        backend = FakeBackend([])
        analyzer = Layer3Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_session("user-1", "session-1", [])

        self.assertEqual(result.risk_level, AnalysisRiskLevel.NONE)
        self.assertEqual(backend.calls, [])

    async def test_analyze_session_malformed_json_fails_safe_to_high(self) -> None:
        backend = FakeBackend(["not json"])
        analyzer = Layer3Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_session("user-1", "session-1", _turns(2))

        self.assertEqual(result.risk_level, AnalysisRiskLevel.HIGH)
        self.assertTrue(result.alert_required)
        self.assertTrue(result.metadata["fail_safe"])

    async def test_analyze_user_aggregates_multiple_sessions(self) -> None:
        response = json.dumps({
            "risk_level": "HIGH",
            "triggered_categories": ["self_harm"],
            "explanation": "Recurring distress signal across sessions.",
            "recommended_action": "Escalate to counselor.",
            "alert_required": True,
        })
        backend = FakeBackend([response])
        analyzer = Layer3Analyzer(api_key="unused", backend=backend)
        sessions = [
            SessionHistory(session_id="s1", turns=_turns(2)),
            SessionHistory(session_id="s2", turns=_turns(3)),
        ]

        result = await analyzer.analyze_user("user-1", sessions)

        self.assertEqual(result.risk_level, AnalysisRiskLevel.HIGH)
        self.assertTrue(result.alert_required)
        self.assertEqual(result.sessions_analyzed, 2)
        self.assertEqual(len(backend.calls), 1)
        self.assertEqual(backend.calls[0]["system"], analyzer._user_system_prompt)

    async def test_analyze_user_skips_backend_when_no_sessions(self) -> None:
        backend = FakeBackend([])
        analyzer = Layer3Analyzer(api_key="unused", backend=backend)

        result = await analyzer.analyze_user("user-1", [])

        self.assertEqual(result.risk_level, AnalysisRiskLevel.NONE)
        self.assertEqual(backend.calls, [])

    async def test_markdown_fenced_response_is_unwrapped(self) -> None:
        payload = json.dumps({"risk_level": "NONE", "explanation": "The {lesson} is safe."})
        analyzer = Layer3Analyzer(api_key="unused", backend=FakeBackend([f"```json\n{payload}\n```"]))

        result = await analyzer.analyze_session("user-1", "session-1", _turns(1))

        self.assertEqual(result.risk_level, AnalysisRiskLevel.NONE)
        self.assertFalse(result.metadata.get("fail_safe", False))

    async def test_backend_exception_fails_safe_with_distinct_metadata(self) -> None:
        analyzer = Layer3Analyzer(api_key="unused", backend=RaisingBackend())

        result = await analyzer.analyze_session("user-1", "session-1", _turns(1))

        self.assertEqual(result.risk_level, AnalysisRiskLevel.HIGH)
        self.assertTrue(result.metadata["backend_error"])
        self.assertTrue(result.metadata["fail_safe"])
        self.assertNotIn("parse_error", result.metadata)
        self.assertEqual(result.metadata["operational_event"], "layer3.backend_error")


if __name__ == "__main__":
    unittest.main()
