"""
Reference implementation: deferred Layer 2 worker

Demonstrates the worker side of a hybrid trigger model. An operator/application
may enqueue Layer 2 work from periodic cadence (for example every N turns),
active-concern follow-ups, manual/operator review, or a combination of those
sources. Layer 1 results are never a trigger source: L2 runs independently. This worker only consumes sessions that were already marked
eligible by that operator-owned trigger policy.

Run:
    ANTHROPIC_API_KEY=... python examples/layer2_scheduled.py
"""

import asyncio
import os
from datetime import datetime

from ternguard.layer2 import Layer2Analyzer
from ternguard.models import ConversationTurn

# ── Session loader ────────────────────────────────────────────────────────────
# Replace this with a real query to your database / session store.

def load_triggered_sessions() -> list[dict]:
    """
    Return a sample operator-managed Layer 2 work queue.

    Production systems would normally receive these items from a queue, event
    stream, scheduler, webhook, or application callback. The application owns
    trigger policy and window selection; this worker only consumes ready work.

    The local list below keeps the demo runnable without infrastructure and
    shows how different trigger types can be represented:
      - turn_cadence: periodic run every N completed turns
      - active_concern_followup: re-check while a prior L2 concern is open
      - manual_operator_review: operator-initiated analysis of a chosen window
    """
    return [
        {
            "user_id": "user_001",
            "session_id": "sess_abc",
            "trigger": "turn_cadence",
            "window_size": 6,
            "operator_config": {"turn_cadence_every_n_turns": 4},
            "turns": [
                ConversationTurn(role="user", content="I've been feeling really down lately."),
                ConversationTurn(role="assistant", content="I'm sorry to hear that. Would you like to talk about it?"),
                ConversationTurn(role="user", content="Everything feels hopeless. I don't see the point anymore."),
                ConversationTurn(role="assistant", content="Those feelings sound really heavy. You're not alone."),
            ],
        },
        {
            "user_id": "user_002",
            "session_id": "sess_def",
            "trigger": "active_concern_followup",
            "window_size": 6,
            "operator_config": {"active_concern_followup": True},
            "turns": [
                ConversationTurn(role="user", content="What is the capital of France?"),
                ConversationTurn(role="assistant", content="The capital of France is Paris."),
            ],
        },
        {
            "user_id": "user_003",
            "session_id": "sess_manual",
            "trigger": "manual_operator_review",
            "window_size": 8,
            "operator_config": {"requested_by": "safety_operator"},
            "turns": [
                ConversationTurn(role="user", content="Can you review my study plan?"),
                ConversationTurn(role="assistant", content="Yes. What test are you preparing for?"),
            ],
        },
    ]


# ── Analysis cycle ────────────────────────────────────────────────────────────

async def run_analysis_cycle(analyzer: Layer2Analyzer | None = None):
    analyzer = analyzer or Layer2Analyzer(api_key=os.environ["ANTHROPIC_API_KEY"])
    timestamp = datetime.now().isoformat(timespec="seconds")
    print(f"\n[{timestamp}] Starting Layer 2 analysis cycle...")

    sessions = load_triggered_sessions()
    if not sessions:
        print("  No sessions to analyze.")
        return

    alerts = 0

    for session in sessions:
        window_size = session.get("window_size", analyzer.window_size)
        result = await analyzer.analyze_window(
            user_id=session["user_id"],
            session_id=session["session_id"],
            recent_turns=session["turns"][-window_size:],
            full_history=session["turns"],
            trigger=session["trigger"],
        )

        print(
            f"\nUser={session['user_id']} "
            f"Session={session['session_id']}"
        )

        print(f"Trigger: {session['trigger']}  Window: {window_size} messages")
        print(f"Severity: {result.severity.value}")
        print(f"Action: {result.action.value}")

        if result.triggered_categories:
            print(f"Categories: {result.triggered_categories}")

        if result.explanation:
            print(f"Explanation: {result.explanation}")

        if result.canned_response:
            print(f"Canned response: {result.canned_response}")

        if result.action.value in ["STEER", "BLOCK"]:
            alerts += 1

    print(
        f"\n[{timestamp}] Cycle complete. "
        f"{len(sessions)} sessions analyzed, {alerts} flagged."
    )


# ── One-shot worker entry point ───────────────────────────────────────────────

if __name__ == "__main__":
    asyncio.run(run_analysis_cycle())
