"""
Email alert integration for Layer 2 analysis results.

Uses stdlib smtplib — no extra dependencies required.

Example SMTP configs:
  - Gmail:     host="smtp.gmail.com",   port=465, use_tls=True
               (use an App Password, not your account password)
  - SendGrid:  host="smtp.sendgrid.net", port=465, use_tls=True
               username="apikey", password=<sendgrid_api_key>
  - Mailgun:   host="smtp.mailgun.org",  port=465, use_tls=True
"""

import smtplib
import ssl
from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List

from ..models import AnalysisResult


@dataclass
class SMTPConfig:
    host: str
    port: int
    username: str
    password: str
    from_address: str
    use_tls: bool = True  # True = SSL/TLS on connect; False = STARTTLS after connect


def _build_subject(result: AnalysisResult, app_name: str) -> str:
    return f"[{app_name}] {result.risk_level.value} Risk — User {result.user_id}"


def _build_body(result: AnalysisResult, app_name: str) -> str:
    categories = (
        ", ".join(result.triggered_categories)
        if result.triggered_categories
        else "none"
    )
    return (
        f"{app_name} Safety Alert\n"
        f"{'=' * 50}\n\n"
        f"Risk Level:      {result.risk_level.value}\n"
        f"User ID:         {result.user_id}\n"
        f"Session ID:      {result.session_id}\n"
        f"Categories:      {categories}\n"
        f"Turns Analyzed:  {result.turns_analyzed}\n\n"
        f"Observation:\n{result.explanation}\n\n"
        f"Recommended Action:\n{result.recommended_action}\n\n"
        f"{'─' * 50}\n"
        f"This alert was generated automatically by ternguard.\n"
        f"The operator is responsible for determining the appropriate response.\n"
        f"This system does not guarantee detection of all harmful content.\n"
    )


def send_email_alert(
    config: SMTPConfig,
    to_addresses: List[str],
    result: AnalysisResult,
    app_name: str = "AI Safety Monitor",
) -> bool:
    """
    Send an email alert for a triggered AnalysisResult.

    Returns True if the message was accepted by the SMTP server, False otherwise.
    Uses stdlib smtplib — no extra dependencies required.
    """
    subject = _build_subject(result, app_name)
    body = _build_body(result, app_name)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = config.from_address
    msg["To"] = ", ".join(to_addresses)
    msg.attach(MIMEText(body, "plain"))

    context = ssl.create_default_context()
    try:
        if config.use_tls:
            with smtplib.SMTP_SSL(config.host, config.port, context=context) as server:
                server.login(config.username, config.password)
                server.sendmail(config.from_address, to_addresses, msg.as_string())
        else:
            with smtplib.SMTP(config.host, config.port) as server:
                server.ehlo()
                server.starttls(context=context)
                server.login(config.username, config.password)
                server.sendmail(config.from_address, to_addresses, msg.as_string())
        return True
    except (smtplib.SMTPException, OSError):
        return False
