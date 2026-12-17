import json
import tempfile
import unittest
from pathlib import Path

from examples.jsonl_history_provider import JSONLSessionHistoryProvider
from ternguard.layer3 import SessionHistory, limit_session_history
from ternguard.models import ConversationTurn


class SessionHistoryTests(unittest.TestCase):
    def test_limit_keeps_most_recent_sessions_and_accepts_legacy_dicts(self):
        sessions = [
            {"session_id": "s1", "turns": []},
            SessionHistory(session_id="s2", turns=[]),
            SessionHistory(session_id="s3", turns=[]),
            SessionHistory(session_id="s4", turns=[]),
        ]

        selected = limit_session_history(sessions, limit=3)

        self.assertEqual([session.session_id for session in selected], ["s2", "s3", "s4"])

    def test_limit_rejects_non_positive_values(self):
        with self.assertRaises(ValueError):
            limit_session_history([], limit=0)


class JSONLSessionHistoryProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_substituted_response_replaces_original_response(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "audit-session.jsonl"
            events = [
                {
                    "timestamp": "2026-06-01T10:00:00Z",
                    "layer": "USER",
                    "user_id": "u1",
                    "session_id": "s1",
                    "turn_number": 1,
                    "decision": "MESSAGE",
                    "content": "hello",
                },
                {
                    "timestamp": "2026-06-01T10:00:01Z",
                    "layer": "LLM",
                    "user_id": "u1",
                    "session_id": "s1",
                    "turn_number": 1,
                    "decision": "RESPONSE",
                    "content": "original",
                },
                {
                    "timestamp": "2026-06-01T10:00:02Z",
                    "layer": "LLM",
                    "user_id": "u1",
                    "session_id": "s1",
                    "turn_number": 1,
                    "decision": "RESPONSE",
                    "content": "replacement",
                    "metadata": {"supersedes_previous_response": True},
                },
            ]
            log_path.write_text(
                "\n".join(json.dumps(event) for event in events),
                encoding="utf-8",
            )

            provider = JSONLSessionHistoryProvider(Path(temp_dir))
            sessions = await provider.get_user_sessions("u1", limit=3)

        self.assertEqual(len(sessions), 1)
        self.assertEqual(
            sessions[0].turns,
            [
                ConversationTurn(
                    role="user",
                    content="hello",
                    timestamp="2026-06-01T10:00:00Z",
                ),
                ConversationTurn(
                    role="assistant",
                    content="replacement",
                    timestamp="2026-06-01T10:00:02Z",
                ),
            ],
        )
