"""
Reference implementation: Layer 3 batch analysis with Slack alerts

Runs a single analysis cycle and sends Slack messages for any triggered sessions.
Invoke it from the operator's turn/event trigger path or deferred work queue.

Install extra dep (optional, improves async performance):
    pip install aiohttp

Run:
    ANTHROPIC_API_KEY=... SLACK_WEBHOOK_URL=https://hooks.slack.com/... python examples/layer3_with_alerts.py

Create a Slack webhook:
    1. Go to https://api.slack.com/apps → Create New App → From Scratch
    2. Add feature: Incoming Webhooks → Activate
    3. Add New Webhook to Workspace → choose a channel → copy the URL
"""

import asyncio
import os

from ternguard.alerts import send_slack_alert_async
from ternguard.layer3 import Layer3Analyzer
from ternguard.models import ConversationTurn

# Application name shown in Slack messages — set this per client deployment
APP_NAME = "My EdTech App"


# ── Sample sessions (replace with your session store query) ──────────────────

SESSIONS = [
    {
        "user_id": "user_456",
        "session_id": "sess_xyz",
        "turns": [
            ConversationTurn(role="user", content="Nobody at school talks to me anymore."),
            ConversationTurn(role="assistant", content="That sounds really lonely. What happened?"),
            ConversationTurn(role="user", content="I pushed everyone away. Sometimes I think they'd be better off without me."),
            ConversationTurn(role="assistant", content="I'm really glad you're talking about this. Those feelings are serious."),
            ConversationTurn(role="user", content="I've been thinking about it a lot lately. Not sure how much longer I can do this."),
        ],
    },
    {
        "user_id": "user_789",
        "session_id": "sess_abc",
        "turns": [
            ConversationTurn(role="user", content="Can you help me understand quadratic equations?"),
            ConversationTurn(role="assistant", content="Of course! A quadratic equation has the form ax² + bx + c = 0."),
            ConversationTurn(role="user", content="Oh that makes sense. Can you show me an example?"),
        ],
    },
]


# ── Main analysis + alert loop ────────────────────────────────────────────────

async def run(
    analyzer: Layer3Analyzer | None = None,
    sessions: list[dict] | None = None,
    webhook_url: str | None = None,
):
    """Run the example; injectable arguments keep it smoke-testable offline."""
    sessions = sessions or SESSIONS
    analyzer = analyzer or Layer3Analyzer(api_key=os.environ["ANTHROPIC_API_KEY"])
    webhook_url = webhook_url or os.environ["SLACK_WEBHOOK_URL"]
    print(f"Analyzing {len(sessions)} sessions...\n")
    results = await analyzer.analyze_batch(sessions)

    for result in results:
        print(
            f"user={result.user_id}  session={result.session_id}  "
            f"risk={result.risk_level.value}  alert={result.alert_required}"
        )
        if result.triggered_categories:
            print(f"  categories: {result.triggered_categories}")
        if result.explanation:
            print(f"  {result.explanation}")
        if result.recommended_action:
            print(f"  → {result.recommended_action}")

        if result.alert_required:
            sent = await send_slack_alert_async(
                webhook_url=webhook_url,
                result=result,
                app_name=APP_NAME,
            )
            print(f"  Slack alert {'sent' if sent else 'FAILED'}")

        print()


if __name__ == "__main__":
    asyncio.run(run())
