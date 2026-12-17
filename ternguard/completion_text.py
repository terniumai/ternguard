"""Completion text with per-call diagnostics, compatible with string backends.

Keeping the stop reason on the response avoids shared mutable backend state:
L2 window and per-turn checks can use the same backend concurrently.
"""


class CompletionText(str):
    stop_reason: str | None
    usage: object | None

    def __new__(cls, text: str, stop_reason: str | None = None, *, usage: object | None = None):
        value = super().__new__(cls, text)
        value.stop_reason = stop_reason
        value.usage = usage
        return value
