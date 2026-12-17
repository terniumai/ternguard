"""
Severity-tiered alert dispatcher.

The dispatcher routes alerts by severity to one or more named backends.
Operators configure the routing table per severity level and provide whatever
backend implementations make sense for their infrastructure.

The dispatcher registers the console backend only by default — it prints
"ALERT SENT" with the payload so routing can be verified without real Slack or
SMTP credentials. The slack_alert and email_alert reference modules can make
real webhook or SMTP requests, but an operator must explicitly configure and
register them. Production deployments add their own delivery integration
(PagerDuty, the reference adapters, etc.), retries, dead-letter queues, and
acknowledgment loops on top.

This is reference tooling. Production deployments must add:
    - retry with backoff
    - dead-letter queue for failed dispatch
    - delivery confirmation logging
    - operator acknowledgment loop with escalation
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from ..models import AlertSeverity
from .console import console_backend

# Backend signature: callable(severity, payload) -> None
# payload is a free-form dict; backends decide how to format.
Backend = Callable[[AlertSeverity, dict], None]


@dataclass
class AlertRouting:
    """
    Per-severity routing rules. Each list contains backend names that the
    dispatcher will fan out to for that severity.
    """
    critical: List[str] = field(default_factory=lambda: ["console"])
    high: List[str] = field(default_factory=lambda: ["console"])
    medium: List[str] = field(default_factory=lambda: ["console"])
    low: List[str] = field(default_factory=list)  # default: log only


class AlertDispatcher:
    """
    Routes alerts to configured backends by severity.

    Usage:
        dispatcher = AlertDispatcher()  # console-only defaults
        dispatcher.dispatch(AlertSeverity.HIGH, {
            "summary": "L2 detected escalating distress",
            "user_id": "...",
            "session_id": "...",
            "category": "self_harm",
        })

    Custom backend wiring:
        dispatcher = AlertDispatcher(
            routing=AlertRouting(critical=["slack", "email"], high=["slack"]),
            backends={"slack": my_slack_fn, "email": my_email_fn},
        )
    """

    def __init__(
        self,
        routing: Optional[AlertRouting] = None,
        backends: Optional[Dict[str, Backend]] = None,
    ) -> None:
        self.routing = routing or AlertRouting()
        self.backends: Dict[str, Backend] = backends or {"console": console_backend}

    def dispatch(self, severity: AlertSeverity, payload: dict) -> None:
        channels = self._channels_for(severity)
        for channel in channels:
            backend = self.backends.get(channel)
            if backend is None:
                # Unknown backend name in the routing config — fall back to console
                # so the alert is never silently dropped during development.
                console_backend(severity, {**payload, "_unknown_backend": channel})
                continue
            try:
                backend(severity, payload)
            except Exception as exc:  # noqa: BLE001 — reference dispatcher swallows backend errors
                console_backend(
                    severity,
                    {**payload, "_backend_error": f"{channel}: {exc}"},
                )

    def _channels_for(self, severity: AlertSeverity) -> List[str]:
        if severity == AlertSeverity.CRITICAL:
            return list(self.routing.critical)
        if severity == AlertSeverity.HIGH:
            return list(self.routing.high)
        if severity == AlertSeverity.MEDIUM:
            return list(self.routing.medium)
        return list(self.routing.low)
