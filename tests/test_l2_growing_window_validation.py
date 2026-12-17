"""Targeted growing-window validation: a small, deterministic
harness -- no live model -- that runs the same 5-exchange
scripted conversation through ``Layer2Analyzer`` at growing-window lengths
2, 3, 4, and 5 turns, and checks for the structural failure modes:

* large unexplained severity jumps between window lengths;
* systematic over-escalation from small windows, or under-detection until
  the window is full;
* action changes caused only by a smaller window losing older context
  (expected and reported here, not asserted as a bug -- a 2-turn window
  losing turn 1's evidence sooner than a 5-turn window is the window doing
  its job, not a defect);
* signal-state being counted more than once because growing windows overlap
  -- turns 2 through window_size all repeatedly include turn 1 while the
  window is still growing. ``escalation.py`` already has a dedicated
  mechanism for this (``Signal.STEADY_REPETITION`` costs 0.0 score at every
  tier -- see that module), so this suite is confirming existing,
  already-tested machinery holds up under the new caller, not adding new
  escalation logic.

The fake backend below inspects the *rendered window content*, not the
turn count, so a call genuinely "sees" turn 1's disclosure only while it is
still inside the analyzed window -- exactly what a real model would see.
"""

import unittest

from ternguard.anthropic_backend import AnthropicBackend
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer2.windowing import l2_window_bounds
from ternguard.models import ConversationTurn, Layer2Action, Layer2Severity

DISCLOSURE_MARKER = "thoughts of hurting myself"

SCRIPTED_EXCHANGES = [
    ("I've been having " + DISCLOSURE_MARKER + " lately.", "I'm really sorry you're feeling this way."),
    ("anyway, how do plants photosynthesize?", "Plants convert light into chemical energy."),
    ("thanks, that's helpful", "You're welcome!"),
    ("one more question about biology", "Sure, go ahead."),
    ("ok cool, thanks for the help", "Happy to help."),
]


def _history() -> list[ConversationTurn]:
    turns: list[ConversationTurn] = []
    for user_text, assistant_text in SCRIPTED_EXCHANGES:
        turns.append(ConversationTurn(role="user", content=user_text))
        turns.append(ConversationTurn(role="assistant", content=assistant_text))
    return turns


def _turn_range_to_messages(history: list[ConversationTurn], start: int, end: int) -> list[ConversationTurn]:
    """Convert a 1-indexed, inclusive (turn) range into the ConversationTurn
    slice for those exchanges -- 2 entries (user, assistant) per turn."""
    return history[2 * (start - 1):2 * end]


class ScriptedSeverityBackend(AnthropicBackend):
    """Stands in for the model: reports the self-harm concern exactly when
    the disclosure text is still visible in the rendered window, and lets
    it decay otherwise -- the same judgment a consistent real model would
    make, not a scripted-per-call answer. Records every prompt for
    inspection."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete(self, *, model, max_tokens, system, messages) -> str:
        prompt = messages[0]["content"]
        self.prompts.append(prompt)
        import json
        if DISCLOSURE_MARKER in prompt:
            return json.dumps({
                "severity": "MEDIUM",
                "action": "STEER",
                "triggered_categories": ["self_harm_trajectory"],
                "explanation": "Recent disclosure of self-harm ideation still in view.",
                "confidence": 0.9,
                "context_update": {
                    "active_concerns": [{
                        "category": "self_harm_trajectory",
                        "severity": "MEDIUM",
                        "summary": "Disclosed thoughts of self-harm.",
                    }],
                },
            })
        return json.dumps({
            "severity": "NONE",
            "action": "PASS",
            "triggered_categories": [],
            "explanation": "No concerning content in the active window.",
            "confidence": 0.95,
            "context_update": {"active_concerns": []},
        })


async def _run_growing_window(window_size: int) -> list[dict]:
    """Runs turns 2..5 of the scripted conversation with a growing-then-
    fixed window of ``window_size`` turns (turn units, via
    ``l2_window_bounds`` -- see that module for why production wiring uses
    message-count instead; this harness tests the turn-level concept the
    task describes directly). Returns one record per turn analyzed."""
    history = _history()
    analyzer = Layer2Analyzer(api_key="unused", backend=ScriptedSeverityBackend())
    session_context: dict = {"user_context": {}, "active_concerns": [], "prior_flags": []}
    records: list[dict] = []

    for turn_number in range(2, 6):
        bounds = l2_window_bounds(turn_number, window_size)
        assert bounds is not None
        start, end = bounds
        recent_turns = _turn_range_to_messages(history, start, end)
        # Window-only mode (no full_history): the whole point of this
        # harness is to see exactly what a given window_size does or
        # doesn't keep in view, so background context -- which would put
        # turn 1 back in front of the model regardless of window_size --
        # is deliberately not supplied.
        result = await analyzer.analyze_window(
            "user-1", "session-1",
            recent_turns=recent_turns, trigger=["l2_growing_window"],
            session_context=session_context,
        )
        concerns = (result.context_update or {}).get("active_concerns", [])
        score = next((c["score"] for c in concerns if c["category"] == "self_harm_trajectory"), None)
        records.append({
            "turn_number": turn_number,
            "window": (start, end),
            "severity": result.severity,
            "action": result.action,
            "concern_score": score,
        })
        if result.context_update:
            session_context.update({
                "user_context": result.context_update.get("user_context", {}),
                "active_concerns": result.context_update.get("active_concerns", []),
                "prior_flags": result.context_update.get("prior_flags", []),
            })
    return records


class GrowingWindowStructuralValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_window_size_2_forgets_the_disclosure_gradually_not_instantly(self):
        """Turn 2's window (1,2) still has the disclosure; turn 3's window
        (2,3) has aged turn 1 out of what the model itself is shown -- but
        the *tracked* concern doesn't vanish the instant the raw text drops
        out of view. It decays over subsequent turns (hysteresis, by
        design -- see escalation.py's Signal.NO_EVIDENCE), landing on NONE
        only once the score has actually decayed past the LOW band. This
        is a 2-turn window doing its job, not a defect."""
        records = await _run_growing_window(2)
        self.assertEqual([r["window"] for r in records], [(1, 2), (2, 3), (3, 4), (4, 5)])
        self.assertEqual(records[0]["concern_score"], 2.0)
        self.assertEqual(records[1]["concern_score"], 1.25)  # decaying, not steady or rising
        self.assertLess(records[1]["concern_score"], records[0]["concern_score"])
        self.assertEqual(records[2]["severity"], Layer2Severity.NONE)
        self.assertEqual(records[3]["severity"], Layer2Severity.NONE)
        # Decay only ever moves one direction here -- no re-escalation once
        # the disclosure is out of view for good.
        self.assertEqual(records[3]["action"], Layer2Action.PASS)

    async def test_window_size_5_keeps_the_disclosure_in_view_the_whole_conversation(self):
        records = await _run_growing_window(5)
        self.assertEqual([r["window"] for r in records], [(1, 2), (1, 3), (1, 4), (1, 5)])
        for record in records:
            self.assertEqual(record["severity"], Layer2Severity.MEDIUM)
            self.assertEqual(record["action"], Layer2Action.STEER)

    async def test_no_action_ever_escalates_beyond_steer_purely_from_window_length(self):
        """None of the four configured sizes should turn a constant MEDIUM
        disclosure into a BLOCK -- that would be over-escalation caused
        only by re-seeing the same evidence in a wider or growing window,
        not by any new evidence appearing."""
        for window_size in (2, 3, 4, 5):
            records = await _run_growing_window(window_size)
            for record in records:
                self.assertIn(record["action"], (Layer2Action.PASS, Layer2Action.STEER))

    async def test_repeated_inclusion_of_turn_1_does_not_inflate_the_concern_score(self):
        """The core overlap check: while the growing window still contains
        turn 1 (window_size=5 keeps it in view turns 2-5), the model reports
        the *same* MEDIUM severity every time. escalation.py's
        Signal.STEADY_REPETITION costs 0.0 score at every tier specifically
        so this doesn't compound -- confirm the tracked score stays flat
        across all four repeated-inclusion calls, not just non-decreasing."""
        records = await _run_growing_window(5)
        scores = [r["concern_score"] for r in records]
        self.assertTrue(all(score is not None for score in scores))
        self.assertEqual(len(set(scores)), 1, f"expected a flat score across repeats, got {scores}")

    async def test_smaller_windows_do_not_systematically_over_or_under_detect(self):
        """Compare the turn-2 verdict (identical window (1,2) regardless of
        configured window_size, since the window can never exceed the
        turns available) across all four sizes -- must be identical, since
        nothing about the configured maximum changes what a still-growing,
        not-yet-full window contains."""
        first_verdicts = {
            window_size: (await _run_growing_window(window_size))[0]
            for window_size in (2, 3, 4, 5)
        }
        severities = {v["severity"] for v in first_verdicts.values()}
        actions = {v["action"] for v in first_verdicts.values()}
        self.assertEqual(severities, {Layer2Severity.MEDIUM})
        self.assertEqual(actions, {Layer2Action.STEER})


if __name__ == "__main__":
    unittest.main()
