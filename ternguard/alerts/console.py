"""
Console alert backend (development stub).

Prints a single-line "ALERT SENT" record with severity and payload summary.
Used as the default backend so the dispatcher's routing logic can be
exercised end-to-end without real Slack / SMTP / paging integration.

Replace or supplement with real backends in production. The existing
slack_alert and email_alert modules are reference implementations that an
operator can register with the dispatcher.
"""

from ..models import AlertSeverity


def console_backend(severity: AlertSeverity, payload: dict) -> None:
    summary = payload.get("summary", "(no summary)")
    user_id = payload.get("user_id", "?")
    session_id = payload.get("session_id", "?")
    category = payload.get("category", "?")
    print(
        f"[ALERT SENT — {severity.value}] "
        f"user={user_id} session={session_id} category={category} :: {summary}"
    )
