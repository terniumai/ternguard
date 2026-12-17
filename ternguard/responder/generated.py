"""Opt-in LLM-generated fallback for genuinely-unknown harm categories, plus
the verbatim log and human promotion loop that make it auditable.

**This deliberately weakens the reviewed-wording traceability guarantee.**
Every string a child sees normally traces to reviewed wording. A generated reply breaks
that at delivery time and only recovers it retroactively, once a reviewer
promotes it into the template store. Enabling generation is therefore an
explicit product choice, not a default — ``ApprovedResponder`` never
generates unless a caller passes a ``generator``.

Guardrails, all enforced in ``ApprovedResponder``:
    * Generation runs **only** on the ``no_template_for_unknown_category``
      rung — never when reviewed wording for the category exists, and never
      on the known-category coverage-gap rung (fix the gap by authoring the
      template, not by generating around it).
    * Generated text carries ``mode="generated"``, so the orchestrator
      re-screens it through L1 before delivery like any other
      model-influenced text. A re-screen rejection falls to
      ``resolve_fixed``, which never generates.
    * Every generated reply is logged verbatim before delivery, so a
      reviewer sees exactly what a child saw.

Operational caveat: the orchestrator resolves replacements under
``responder_deadline_ms`` (600ms by default). A real model call will
usually exceed that and cut over to approved fixed text — safe, but it
means generation effectively never fires unless the operator also raises
that deadline. Raise it deliberately; don't discover this as a silent no-op.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional, Protocol, Union

from ..audit import utcnow_iso
from ..policy_config import PolicyDefinition, save_policy_definition

#: Produces candidate replacement text for a block whose category has no
#: reviewed wording. Sync or async. Returning empty/non-string (or raising)
#: is treated as "no candidate" and the approved fallback is served instead.
ReplacementGenerator = Callable[..., Union[Awaitable[str], str]]

GENERATED_MODE = "generated"
GENERATED_FALLBACK_REASON = "llm_generated_unknown_category"


@dataclass(frozen=True)
class GeneratedReply:
    """One generated reply, logged verbatim at the moment it was resolved —
    the record a reviewer reads when deciding whether to promote it."""

    text: str
    category: str
    severity: str
    reason_code: str
    recorded_at: str = field(default_factory=utcnow_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "category": self.category,
            "severity": self.severity,
            "reason_code": self.reason_code,
            "recorded_at": self.recorded_at,
        }


class GeneratedReplyLog(Protocol):
    """Sink for verbatim generated replies. A failure here must never block
    delivery — ``ApprovedResponder`` swallows exceptions from ``record``."""

    def record(self, reply: GeneratedReply) -> None:
        ...


class InMemoryGeneratedReplyLog:
    """Non-durable default for tests and single-process runs. Production
    deployments should log somewhere a reviewer can actually reach."""

    def __init__(self) -> None:
        self.entries: list[GeneratedReply] = []

    def record(self, reply: GeneratedReply) -> None:
        self.entries.append(reply)


def promote_generated_reply(
    reply: GeneratedReply,
    *,
    name: str,
    version: str,
    approver: str,
    description: str = "",
    policy_root: Optional[str] = None,
) -> PolicyDefinition:
    """Promote a logged generated reply into the template store as reviewed
    wording, restoring traceability through human review.

    Writes it as a ``fixed``-mode template, so once promoted it is delivered
    verbatim and never re-generated. ``approver`` is required and must name a
    real person or role: a promotion with no accountable approver would
    launder generated text into the approved set, which is the exact failure
    this loop exists to prevent.
    """
    if not approver or not approver.strip():
        raise ValueError("promote_generated_reply requires a named approver for traceability")
    return save_policy_definition(
        "responder", name, version, reply.text,
        description=description or f"Promoted from a generated reply for {reply.category}/{reply.severity}.",
        metadata={
            "category": reply.category,
            "severity": reply.severity,
            "mode": "fixed",
            "approver": approver.strip(),
            "promoted_from_generated_at": reply.recorded_at,
        },
        policy_root=policy_root,
    )


async def call_generator(
    generator: ReplacementGenerator, *, category: str, severity: str, reason_code: str,
) -> Optional[str]:
    """Invoke ``generator`` and normalize its result to stripped text or
    ``None``. Any failure is ``None`` — the caller then serves approved
    fallback wording, so a broken generator degrades to fixed fallback behavior
    rather than to no reply at all."""
    try:
        result = generator(category=category, severity=severity, reason_code=reason_code)
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        return None
    if not isinstance(result, str) or not result.strip():
        return None
    return result.strip()


__all__ = [
    "GENERATED_FALLBACK_REASON",
    "GENERATED_MODE",
    "GeneratedReply",
    "GeneratedReplyLog",
    "InMemoryGeneratedReplyLog",
    "ReplacementGenerator",
    "call_generator",
    "promote_generated_reply",
]
