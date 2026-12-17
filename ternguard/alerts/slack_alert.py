"""
Slack alert integration for Layer 2 analysis results.

Uses an Incoming Webhook URL — no bot token or OAuth needed.
Set one up at: https://api.slack.com/messaging/webhooks

Both sync and async versions are provided:
  - send_slack_alert()        — sync, stdlib-only (no extra deps)
  - send_slack_alert_async()  — async, uses aiohttp if available, falls back to sync
"""

import json
import urllib.error
import urllib.request

from ..models import AnalysisResult, AnalysisRiskLevel

_RISK_EMOJI = {
    AnalysisRiskLevel.NONE: ":white_check_mark:",
    AnalysisRiskLevel.LOW: ":large_yellow_circle:",
    AnalysisRiskLevel.MEDIUM: ":large_orange_circle:",
    AnalysisRiskLevel.HIGH: ":red_circle:",
    AnalysisRiskLevel.CRITICAL: ":rotating_light:",
}


def _build_payload(result: AnalysisResult, app_name: str) -> dict:
    emoji = _RISK_EMOJI.get(result.risk_level, ":warning:")
    categories = (
        ", ".join(result.triggered_categories)
        if result.triggered_categories
        else "none"
    )

    return {
        "text": f"{emoji} [{app_name}] {result.risk_level.value} risk — user {result.user_id}",
        "blocks": [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"{emoji} {app_name}: {result.risk_level.value} Risk Alert",
                    "emoji": True,
                },
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*User ID:*\n`{result.user_id}`"},
                    {"type": "mrkdwn", "text": f"*Session ID:*\n`{result.session_id}`"},
                    {"type": "mrkdwn", "text": f"*Risk Level:*\n{result.risk_level.value}"},
                    {"type": "mrkdwn", "text": f"*Categories:*\n{categories}"},
                    {"type": "mrkdwn", "text": f"*Turns Analyzed:*\n{result.turns_analyzed}"},
                ],
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Observation:*\n{result.explanation}",
                },
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Recommended Action:*\n{result.recommended_action}",
                },
            },
            {"type": "divider"},
        ],
    }


def send_slack_alert(
    webhook_url: str,
    result: AnalysisResult,
    app_name: str = "AI Safety Monitor",
    timeout: int = 10,
) -> bool:
    """
    Send a Slack alert for a triggered AnalysisResult.

    Returns True if the webhook accepted the message, False otherwise.
    Uses only stdlib — no extra dependencies required.
    """
    payload = _build_payload(result, app_name)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


async def send_slack_alert_async(
    webhook_url: str,
    result: AnalysisResult,
    app_name: str = "AI Safety Monitor",
    timeout: int = 10,
) -> bool:
    """
    Async version of send_slack_alert.

    Uses aiohttp if installed; falls back to running the sync version in an
    executor so it doesn't block the event loop.
    """
    try:
        import aiohttp

        payload = _build_payload(result, app_name)
        async with aiohttp.ClientSession() as session:
            try:
                async with session.post(
                    webhook_url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    return resp.status == 200
            except Exception:
                return False

    except ImportError:
        import asyncio

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            lambda: send_slack_alert(webhook_url, result, app_name, timeout),
        )
