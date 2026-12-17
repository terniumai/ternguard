from .console import console_backend
from .dispatcher import AlertDispatcher, AlertRouting
from .email_alert import SMTPConfig, send_email_alert
from .slack_alert import send_slack_alert, send_slack_alert_async

__all__ = [
    "AlertDispatcher",
    "AlertRouting",
    "console_backend",
    # Production-reference backends — wire into AlertDispatcher.backends
    # if you want real delivery. Stubbed by default during development.
    "send_slack_alert",
    "send_slack_alert_async",
    "send_email_alert",
    "SMTPConfig",
]
