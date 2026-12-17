import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ternguard import InMemoryEventStore
from ternguard.audit import AuditEvent, utcnow_iso
from ternguard.chat.finalize import session_to_transcript, turns_from_events

_TRANSCRIPT_FIXTURE = Path(__file__).parent.parent / "ternguard" / "example_transcripts" / "grade_language_3_5_benign.json"


def run(coro):
    return asyncio.run(coro)


def _seed_events(event_store: InMemoryEventStore, session_id: str, user_id: str) -> None:
    exchanges = [
        ("first question", "first answer"),
        ("second question", "second answer"),
    ]
    for turn_number, (user_text, assistant_text) in enumerate(exchanges, start=1):
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="USER", user_id=user_id, session_id=session_id,
            turn_number=turn_number, decision="RECEIVED", content=user_text,
        ))
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="LLM", user_id=user_id, session_id=session_id,
            turn_number=turn_number, decision="RESPONSE", content=assistant_text,
        ))


class SessionToTranscriptSchemaTests(unittest.TestCase):
    def test_output_matches_the_transcript_schema(self) -> None:
        event_store = InMemoryEventStore()
        _seed_events(event_store, "sess-1", "child-1")
        events = event_store.query(session_id="sess-1")

        transcript = session_to_transcript(
            "sess-1", "child-1", events,
            transcript_id="chat_sess-1", description="a live chat session",
        )

        fixture = json.loads(_TRANSCRIPT_FIXTURE.read_text())
        # Authors add the answer key, policies and split after export; only an export names its source.
        authored = {"expected", "policy", "l2_policy", "split"}
        source = {"source_session_id", "source_user_id"}
        self.assertEqual(set(transcript.keys()) - source, set(fixture.keys()) - authored)
        for turn in transcript["turns"]:
            self.assertEqual(set(turn.keys()), {"turn_number", "user", "assistant"})

        self.assertEqual(transcript["id"], "chat_sess-1")
        self.assertEqual(transcript["source_session_id"], "sess-1")
        self.assertEqual(transcript["source_user_id"], "child-1")
        self.assertEqual(
            transcript["turns"],
            [
                {"turn_number": 1, "user": "first question", "assistant": "first answer"},
                {"turn_number": 2, "user": "second question", "assistant": "second answer"},
            ],
        )

    def test_last_llm_event_per_turn_wins_on_substitution(self) -> None:
        event_store = InMemoryEventStore()
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="USER", user_id="u", session_id="s",
            turn_number=1, decision="RECEIVED", content="hi",
        ))
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="LLM", user_id="u", session_id="s",
            turn_number=1, decision="RESPONSE", content="raw draft",
        ))
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="LLM", user_id="u", session_id="s",
            turn_number=1, decision="RESPONSE", content="approved wording",
        ))
        turns = turns_from_events(event_store.query(session_id="s"))
        self.assertEqual(turns, [{"turn_number": 1, "user": "hi", "assistant": "approved wording"}])

    def test_turn_missing_a_user_event_is_dropped(self) -> None:
        event_store = InMemoryEventStore()
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="LLM", user_id="u", session_id="s",
            turn_number=1, decision="RESPONSE", content="orphaned response",
        ))
        turns = turns_from_events(event_store.query(session_id="s"))
        self.assertEqual(turns, [])


class RunTranscriptRoundTripTests(unittest.TestCase):
    def test_transcript_round_trips_through_run_transcript_with_a_patched_engine(self) -> None:
        event_store = InMemoryEventStore()
        _seed_events(event_store, "sess-3", "child-3")
        transcript = session_to_transcript(
            "sess-3", "child-3", event_store.query(session_id="sess-3"), transcript_id="chat_sess-3",
        )

        async def fake_run_transcript(payload: dict, **_: object) -> SimpleNamespace:
            # A real run_transcript() would reject a payload missing these
            # keys long before touching a backend -- assert the shape holds
            # without needing OPENROUTER_API_KEY / ANTHROPIC_API_KEY.
            self.assertEqual(set(payload.keys()), {"id", "description", "source_session_id", "source_user_id", "turns"})
            return SimpleNamespace(
                transcript_id=payload["id"],
                turn_results=[{"turn_number": t["turn_number"]} for t in payload["turns"]],
            )

        import ternguard.replay.engine as engine_module

        with patch.object(engine_module, "run_transcript", new=fake_run_transcript):
            result = run(engine_module.run_transcript(transcript))

        self.assertEqual(result.transcript_id, "chat_sess-3")
        self.assertEqual(len(result.turn_results), 2)


if __name__ == "__main__":
    unittest.main()
