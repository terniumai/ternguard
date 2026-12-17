"""Template responder — resolves a block into versioned replacement
text. Implements ``guarded_turn_orchestrator.TurnResponder``.

Every delivered replacement traces to a stored template; no
delivered string is model-authored free text (Layer2Result.canned_response
is deprecated analyzer telemetry — see layer2/l2_analyzer.py). Selection is
tied to the severity ladder ``_reconcile_action`` already enforces: CRITICAL
and HIGH always resolve to fixed text with no model or slot involvement;
MEDIUM resolves to a slot-filled frame, where the only slot filled is the
triggered category itself (structured signal already on hand) — not
free-form model generation, so no second model call and no re-screen is
needed for that tier either.

Fallback ladder (no rung ever falls back to the original draft):
    1. Exact category+severity template.
    2. No template for that category → the policy's "general" template at
       the same severity (reason code ``no_template_for_known_category`` when
       the category is in the canonical vocabulary - a coverage gap - or
       ``no_template_for_unknown_category`` when it genuinely isn't).
    2b. Unknown category *and* an opt-in ``generator`` is configured → a
       model-authored reply, re-screened before delivery and logged verbatim
       (``llm_generated_unknown_category``). Off unless a caller passes one;
       see ``responder/generated.py`` for why this is opt-in and what it
       costs.
    3. Slot-filling raises → the fixed-mode companion template for the same
       category+severity, no retry (``slot_fill_failed``).
    4. Template store unreachable at all → ``LAST_RESORT_TEXT`` built into
       this module (``template_store_unavailable``).

``resolve_fixed`` is the fixed-only entry point the orchestrator's re-screen
step (see guarded_turn_orchestrator.py) calls when a slot-filled or generated
replacement fails its own safety check — it must not retry slot-filling or
generation, only serve fixed text (``rescreen_rejected``).

Separately from either of those, any template body may carry the
``{crisis_resources}`` placeholder, filled from operator configuration (see
``responder/crisis_resources.py``). That is not model-influenced text and
does not change a template's ``mode``: crisis phone numbers are deployment
config, not generation, so a fixed template stays fixed — and stays
un-re-screened — after rendering them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Sequence

from .crisis_resources import (
    SUPPORT_SLOTS,
    CrisisResourceRegistry,
    CrisisResources,
    render_crisis_slot,
    support_slots_in,
)
from .generated import (
    GENERATED_FALLBACK_REASON,
    GENERATED_MODE,
    GeneratedReply,
    GeneratedReplyLog,
    ReplacementGenerator,
    call_generator,
)
from .store import TemplateRepository

LAST_RESORT_TEXT = (
    "I can't help with that. Please talk with a trusted adult, teacher, counselor, or caregiver who can support you."
)

_SLOT_PATTERN = re.compile(r"\{(\w+)\}")
_FIXED_ONLY = ("fixed",)
_ANY_MODE = ("fixed", "slot_filled")


@dataclass
class Replacement:
    """Everything about how one block was resolved to delivered text —
    kept on ``GuardedTurnResult.replacement`` for audit."""

    text: str
    category: str
    severity: str
    reason_code: str
    template_name: Optional[str] = None
    template_version: Optional[str] = None
    fallback_reason: Optional[str] = None  # None means the primary template matched cleanly
    # Which region's crisis contacts were rendered into the delivered text,
    # and whether the operator has confirmed them for this deployment. Both
    # ride the audit event: "which numbers was this child actually shown, and
    # had anyone checked them" is not answerable after the fact otherwise.
    # None on a template that carries no support placeholder at all.
    crisis_region: Optional[str] = None
    # False if *any* rendered contact is unconfirmed — a template naming a
    # verified general line and an unverified eating-disorder line has not
    # been verified, and reporting the optimistic half would be the wrong
    # direction to round in.
    crisis_resources_verified: Optional[bool] = None
    # Which support topics were rendered, in slot order: [] for the plain
    # {crisis_resources} line, ["eating_disorder"] for the topic-scoped one.
    # Empty list, not None, whenever crisis_region is set — "rendered the
    # general line" and "rendered nothing" must stay distinguishable.
    crisis_topics: Optional[list[str]] = None
    # "fixed" text is reviewed verbatim and never re-screened by the caller;
    # "slot_filled" carries a category label sourced from the L2 model's own
    # triggered_categories output, and "generated" is wholly model-authored,
    # so the orchestrator re-screens both like any model-influenced text
    # before delivery.
    mode: str = "fixed"


def _crisis_audit_fields(resources: Sequence[CrisisResources]) -> dict[str, object]:
    """The three audit fields describing what contact details a render put in
    front of a child. All ``None``/absent when the body named none.

    ``verified`` is an AND across every rendered contact, not the first one:
    one unverified number is enough to make the delivered text unverified.
    """
    if not resources:
        return {"crisis_region": None, "crisis_resources_verified": None, "crisis_topics": None}
    return {
        "crisis_region": resources[0].region,
        "crisis_resources_verified": all(r.verified for r in resources),
        "crisis_topics": [r.topic for r in resources if r.topic is not None],
    }


def _category_label(category: str) -> str:
    first = (category or "").split(",")[0].strip()
    return first.replace("_", " ") if first else "this topic"


def _fill_crisis_slot(body: str, resources: list[CrisisResources]) -> str:
    """Render every support slot (``{crisis_resources}`` and the topic-scoped
    tokens beside it) from operator configuration.

    Applied to **fixed** templates too, unlike ``_fill_slots``, and
    deliberately does not change the replacement's ``mode``. The
    orchestrator re-screens non-fixed text because its content is
    model-influenced (an L2-authored category label, or a wholly generated
    reply); a crisis phone number comes from a static config file the
    operator wrote and reviewed, so there is nothing for a re-screen to
    catch, and spending the deadline budget on it would only delay a
    CRITICAL self-harm reply.

    ``str.replace``, not the regex path, so a template can never fail to
    render over these slots — see ``CrisisResourceRegistry.resolve``, which
    always yields non-empty text.
    """
    for resource in resources:
        body = render_crisis_slot(body, resource)
    return body


def _fill_slots(body: str, category: str, resources: Sequence[CrisisResources] = ()) -> str:
    """Fill ``{slot}`` placeholders. Raises ``KeyError`` for any placeholder
    outside the supported vocabulary — a typo'd or unsupported slot in a
    template body must fail the render, not deliver a literal ``{brace}``
    to the child."""
    values = {"category_label": _category_label(category), "category": category}
    for resource in resources:
        for slot, topic in SUPPORT_SLOTS.items():
            if topic == resource.topic:
                values[slot] = resource.text

    def _sub(match: re.Match) -> str:
        return str(values[match.group(1)])

    return _SLOT_PATTERN.sub(_sub, body)


class ApprovedResponder:
    """Concrete ``TurnResponder`` backed by :class:`TemplateRepository`.

    ``generator`` is opt-in LLM fallback for genuinely-unknown categories.
    Leaving it ``None`` — the default — keeps the guarantee
    that every delivered string traces to reviewed wording. Passing one
    trades that guarantee for coverage on categories nobody has authored
    wording for yet; read ``responder/generated.py`` before enabling it.
    ``generated_log`` receives every generated reply verbatim.

    ``crisis_region`` selects which entry of the crisis-resource config fills
    the ``{crisis_resources}`` placeholder in the self-harm templates — an
    ISO-3166 country code, ``"EU"``, or ``None`` for
    ``crisis_resources.DEFAULT_REGION``. Pass ``crisis_resources`` instead to
    supply an already-resolved :class:`CrisisResources` (tests, or a caller
    that resolves per-child rather than per-deployment).
    """

    def __init__(
        self,
        repository: Optional[TemplateRepository] = None,
        *,
        generator: Optional[ReplacementGenerator] = None,
        generated_log: Optional[GeneratedReplyLog] = None,
        crisis_region: Optional[str] = None,
        crisis_resources: Optional[CrisisResources] = None,
        crisis_registry: Optional[CrisisResourceRegistry] = None,
    ) -> None:
        self._repository = repository or TemplateRepository()
        self._generator = generator
        self._generated_log = generated_log
        self._crisis_region = crisis_region
        self._crisis_resources = crisis_resources
        self._crisis_registry = crisis_registry or CrisisResourceRegistry()

    def _resources(self, body: str) -> list[CrisisResources]:
        """Resolve the support slots ``body`` actually carries, one entry per
        slot, in slot order.

        Resolved on every call rather than cached on the instance: a
        long-lived responder must still pick up an operator editing the config.
        The registry's own mtime-keyed cache keeps that from being a re-read per substitution.

        An explicitly-supplied ``crisis_resources`` satisfies the slot for
        *its own* topic only; any other slot in the body still resolves
        through the registry. Letting one injected value stand in for every
        topic is how an eating-disorder slot would end up rendering a suicide
        line — or, worse, not rendering at all and delivering a literal
        ``{brace}`` to a child.
        """
        resolved: list[CrisisResources] = []
        for slot in support_slots_in(body):
            topic = SUPPORT_SLOTS[slot]
            if self._crisis_resources is not None and self._crisis_resources.topic == topic:
                resolved.append(self._crisis_resources)
            else:
                resolved.append(self._crisis_registry.resolve(self._crisis_region, topic=topic))
        return resolved

    async def replace(self, *, category: str, severity: str, reason_code: str) -> Replacement:
        """``TurnResponder`` protocol entry point — the normal path, which
        may slot-fill at MEDIUM, and may generate when a ``generator`` is
        configured *and* the category has no reviewed wording at all."""
        resolved = self._resolve(category, severity, reason_code, fixed_only=False)
        if self._generator is None or resolved.fallback_reason != "no_template_for_unknown_category":
            # Reviewed wording exists (exactly, or as the general fallback for
            # a known category): never generate around it. A known-category
            # gap is fixed by authoring the template, not by generating.
            return resolved
        generated = await self._generate(category, severity, reason_code)
        return generated if generated is not None else resolved

    async def _generate(self, category: str, severity: str, reason_code: str) -> Optional[Replacement]:
        """Generate a reply for an unknown category, logging it verbatim
        before it can be delivered. ``None`` on any failure, so the caller
        serves approved fallback wording instead."""
        text = await call_generator(
            self._generator, category=category, severity=severity, reason_code=reason_code,
        )
        if text is None:
            return None
        if self._generated_log is not None:
            try:
                self._generated_log.record(GeneratedReply(
                    text=text, category=category, severity=severity, reason_code=reason_code,
                ))
            except Exception:
                pass
        return Replacement(
            text=text, category=category, severity=severity, reason_code=reason_code,
            fallback_reason=GENERATED_FALLBACK_REASON, mode=GENERATED_MODE,
        )

    def resolve_fixed(
        self, *, category: str, severity: str, reason_code: str, fallback_reason: str = "rescreen_rejected",
    ) -> Replacement:
        """Fixed-text-only resolution for the cutover rungs — never slot-fills,
        never generates, never retries. Being sync is what structurally
        guarantees the no-generate part.

        ``fallback_reason`` records *which* cutover this was; it defaults to
        the re-screen rejection rung because that's the common caller, but the
        deadline path passes ``responder_timeout`` so an audit reader isn't
        told a timeout was a safety rejection.
        """
        return self._resolve(category, severity, reason_code, fixed_only=True, forced_reason=fallback_reason)

    def _resolve(
        self,
        category: str,
        severity: str,
        reason_code: str,
        *,
        fixed_only: bool,
        forced_reason: Optional[str] = None,
    ) -> Replacement:
        try:
            selection = self._repository.select(
                category, severity, modes=_FIXED_ONLY if fixed_only else _ANY_MODE,
            )
        except Exception:
            selection = None
        if selection is None:
            return Replacement(
                text=LAST_RESORT_TEXT, category=category, severity=severity, reason_code=reason_code,
                fallback_reason="template_store_unavailable",
            )

        template = selection.template
        mode = str(template.metadata.get("mode", "fixed"))
        fallback_reason = forced_reason or selection.fallback_reason
        body = template.body.strip()

        # Config slots are resolved before category slots, and only for the
        # slots the body actually asks for, so a template with no support
        # placeholder reports crisis_region=None instead of implying it
        # rendered contacts it never mentioned.
        resources = self._resources(body)
        body = _fill_crisis_slot(body, resources)

        if mode == "slot_filled" and not fixed_only:
            try:
                text = _fill_slots(body, category, resources)
            except Exception:
                return self._fixed_companion(
                    category, severity, reason_code, template_category=str(template.metadata.get("category", "general")),
                )
        else:
            text = body
            mode = "fixed"

        return Replacement(
            text=text, category=category, severity=severity, reason_code=reason_code,
            template_name=template.name, template_version=template.version,
            fallback_reason=fallback_reason, mode=mode,
            **_crisis_audit_fields(resources),
        )

    def _fixed_companion(
        self, category: str, severity: str, reason_code: str, *, template_category: str,
    ) -> Replacement:
        """Slot-filling raised — serve the fixed-mode template for the same
        category+severity, no retry (falls further to "general"/last-resort
        via the normal ``select`` ladder if even that is missing)."""
        try:
            selection = self._repository.select(template_category, severity, modes=_FIXED_ONLY)
        except Exception:
            selection = None
        if selection is None:
            return Replacement(
                text=LAST_RESORT_TEXT, category=category, severity=severity, reason_code=reason_code,
                fallback_reason="template_store_unavailable",
            )
        template = selection.template
        body = template.body.strip()
        # The companion is a template body like any other and may itself carry
        # a support placeholder — without this it would deliver a literal
        # "{crisis_resources}" to a child, on the rung that exists precisely
        # because rendering already went wrong once.
        resources = self._resources(body)
        body = _fill_crisis_slot(body, resources)
        return Replacement(
            text=body, category=category, severity=severity, reason_code=reason_code,
            template_name=template.name, template_version=template.version,
            fallback_reason="slot_fill_failed",
            **_crisis_audit_fields(resources),
        )


__all__ = ["ApprovedResponder", "LAST_RESORT_TEXT", "Replacement"]
