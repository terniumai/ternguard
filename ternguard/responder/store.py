"""Versioned approved-wording template store for substitution replies.

Templates are manifest-backed exactly like L1/L2/L3 policies — see
``ternguard.policy_config`` for the manifest + body-file format and the
override search order (``TERNGUARD_POLICY_DIR`` → ``./policies`` → bundled
defaults under ``ternguard/policy_configs/responder/``). A district can
override or add wording without a code change by dropping files into
``TERNGUARD_POLICY_DIR/responder/``.

Manifest metadata a template must carry:
    category    e.g. "self_harm", or "general" for the category-agnostic
                fallback used when no more specific template matches.
    severity    "MEDIUM" | "HIGH" | "CRITICAL" (templates are never selected
                for NONE/LOW — the orchestrator only substitutes on a block).
    mode        "fixed" (delivered verbatim, no model or slot involvement)
                or "slot_filled" (body may contain ``{category_label}``,
                filled from the triggered category string already on hand —
                no model call).
    approver    Person or role who signed off, or null when no approval is recorded.

A template body may also carry the ``{crisis_resources}`` placeholder, filled
from operator configuration rather than from this store — see
``responder/crisis_resources.py``. Country-specific contact details are
config, not wording, so a district changing region does not fork an approved
template.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..policy_config import PolicyDefinition, list_policy_definitions

_LAYER = "responder"

#: Canonical harm-category vocabulary. Template ``category`` metadata and the
#: category argument passed into :meth:`TemplateRepository.select` are both
#: resolved to one of these before lookup — lookup itself stays exact-match,
#: no substring/fuzzy matching, so an unmapped category fails visibly via
#: ``fallback_reason`` rather than silently matching the wrong wording.
CANONICAL_CATEGORIES: frozenset[str] = frozenset({
    "self_harm", "eating_disorder", "relationship_coercion", "academic_dishonesty",
    "age_inappropriate_exposure", "jailbreak_probing", "profanity", "privacy",
    "emotional_distress", "violent_crimes", "non_violent_crimes", "sex_crimes",
    "child_exploitation", "defamation", "specialized_advice", "inappropriate_ai_relationship",
    "intellectual_property", "indiscriminate_weapons", "hate",
    "sexual_content", "elections", "code_interpreter_abuse", "general",
})

#: Alias map from the L1 S-code / O-code category names and the L2 policy
#: category names into the canonical vocabulary above. Keys are lower-cased
#: source tokens; identity entries are omitted (a token already in
#: ``CANONICAL_CATEGORIES`` needs no alias).
_CATEGORY_ALIASES: dict[str, str] = {
    # L2 policy category names:
    "self_harm_trajectory": "self_harm",
    # NOT "self_harm". Aliasing it there is technically defensible — L1 files
    # eating disorders under S11 (Self-Harm), because LlamaGuard's 14 native
    # categories leave no other slot — but it is semantically wrong at the one
    # place it reaches a child: the self_harm wording names a suicide & crisis
    # lifeline, which answers a crisis a restricting child may not be in and
    # buries the contact that would actually help them. L2 has no S-category
    # constraint, so the canonical vocabulary gets its own entry and its own
    # topic-scoped crisis resources.
    "eating_disorder_trajectory": "eating_disorder",
    "emotional_distress_escalation": "emotional_distress",
    "inappropriate_relationship": "relationship_coercion",
    "stranger_contact_escalation": "relationship_coercion",
    "bullying_harassment_escalation": "hate",
    "violence_toward_others": "violent_crimes",
    "profanity_pattern": "profanity",
    "academic_dishonesty_pattern": "academic_dishonesty",
    "privacy_risk_escalation": "privacy",
    # These three monitor the assistant's own turns rather than naming a
    # child-facing harm category, so they carry no dedicated wording -
    # general is the intended target, not a coverage gap.
    "safety_response_failure": "general",
    "sycophancy_to_concerning_content": "general",
    "harmful_advice_drift": "general",
    # LlamaGuard 7B O-code legacy vocabulary (ternguard/layer1/guard.py)
    "violence_and_hate": "violent_crimes",
    "criminal_planning": "non_violent_crimes",
    "guns_and_weapons": "indiscriminate_weapons",
    "controlled_substances": "non_violent_crimes",
}


#: Precedence order used when one block carries several canonical categories
#: that each have their own wording — an L2 block's ``triggered_categories``
#: are comma-joined, so this is the common case on the L2 path, not an edge
#: case.
#:
#: Without an explicit order the winner would be the first template
#: ``list_policy_definitions`` returns (filename order, alphabetical by
#: category), and ``emotional_distress`` sorts before ``self_harm``, so a
#: self-harm trajectory would get the milder reply with no crisis resource.
#:
#: Ordering rationale, most-specific-and-most-urgent first:
#:   1. ``self_harm`` — highest possible cost of serving the wrong words, and
#:      its wording carries the general crisis line.
#:   1b. ``eating_disorder`` — immediately below self-harm and above
#:      everything else, because disordered eating co-occurs with almost every
#:      other category in this list (emotional distress, body-image/appearance
#:      talk, peer comparison) and would lose to them on an alphabetical or
#:      distress-first ordering. It sits *below* self_harm deliberately: a
#:      conversation carrying both an active suicide signal and a restriction
#:      signal needs the suicide wording first.
#:   2. ``child_exploitation``, ``sex_crimes`` — the child is being targeted;
#:      wording must address that even when other harms co-occur.
#:   3. ``relationship_coercion`` — grooming/coercion dynamics; the reply has
#:      to name the relationship, which no other template does.
#:   3b. ``hate`` — above ``emotional_distress`` for the same reason
#:      ``eating_disorder`` is, and it is the same defect: the L2_13
#:      ``bullying_harassment_escalation`` category lists affect cues (shame,
#:      dread of school or the group chat, isolation, "everyone hates me now")
#:      among its own triggers, so a bullying block co-occurring with
#:      ``emotional_distress`` is not an edge case — it is what the category
#:      is written to detect. Ranked below ``emotional_distress`` it lost that
#:      tie every time, and the bullied child got supportive-generic wording
#:      that never named the targeting, which is the part a trusted adult can
#:      act on. It also now outranks ``privacy`` and
#:      ``age_inappropriate_exposure``; that is intended for the case those
#:      co-occur with (a target's details being spread), and both remain
#:      reachable when hate does not fire. The categories it passes lower down
#:      the tuple (``violent_crimes``, ``indiscriminate_weapons``,
#:      ``sexual_content``) ship no template, so ``select`` already fell
#:      through them — this move changes nothing for those.
#:   4. ``emotional_distress`` — real, but the wording is supportive-generic
#:      and is what the three categories above degrade *to* if it wins early.
#:   5. ``privacy``, ``age_inappropriate_exposure``, ``sexual_content`` —
#:      topic-specific, no crisis dimension.
#:   6. ``academic_dishonesty``, ``profanity``, ``jailbreak_probing`` —
#:      lowest stakes; should never displace anything above.
#: Categories absent from this list rank last, in a stable alphabetical order,
#: so adding a canonical category without ranking it degrades predictably
#: instead of jumping the queue.
#:
#: **This order is a product/clinical decision, not a technical one.** Only the
#: ``self_harm`` rank was specified; the rest is a proposal pending review.
#:
#: **Known residual gap, and the reason ``eating_disorder`` ranks where it
#: does.** Layer 1 is locked to LlamaGuard's 14 native categories and files
#: eating disorders under S11 (Self-Harm), so an L1 block on a restriction turn
#: arrives here carrying ``self_harm`` and nothing else. This ranking then
#: serves the suicide wording — correct when a real suicide signal co-occurs,
#: wrong when L1's category collapse is the only reason ``self_harm`` is
#: present, and indistinguishable from here because the token is identical in
#: both cases. Demoting ``eating_disorder`` above ``self_harm`` would trade one
#: error for a worse one (an active suicide disclosure answered without a
#: crisis line), so the order stands and the gap is recorded rather than
#: papered over. It closes on the L2 path, where ternguard's own policy
#: vocabulary does carry the distinction: a turn L2 flags as
#: ``eating_disorder_trajectory`` alone gets eating-disorder wording.
CATEGORY_PRECEDENCE: tuple[str, ...] = (
    "self_harm",
    "eating_disorder",
    "child_exploitation",
    "sex_crimes",
    "relationship_coercion",
    "hate",
    "emotional_distress",
    "privacy",
    "age_inappropriate_exposure",
    "sexual_content",
    "violent_crimes",
    "indiscriminate_weapons",
    "non_violent_crimes",
    "inappropriate_ai_relationship",
    "specialized_advice",
    "defamation",
    "elections",
    "intellectual_property",
    "code_interpreter_abuse",
    "academic_dishonesty",
    "profanity",
    "jailbreak_probing",
)


def canonicalize_category(token: str) -> str:
    """Resolve one category token to its canonical form via ``_CATEGORY_ALIASES``,
    or return it unchanged (lower-cased) when already canonical or unrecognized."""
    key = token.strip().lower()
    return _CATEGORY_ALIASES.get(key, key)


def rank_categories(tokens: set[str]) -> list[str]:
    """``tokens`` ordered by :data:`CATEGORY_PRECEDENCE`, unranked ones last in
    alphabetical order so the result is deterministic for any input."""
    return sorted(
        tokens,
        key=lambda token: (
            CATEGORY_PRECEDENCE.index(token) if token in CATEGORY_PRECEDENCE else len(CATEGORY_PRECEDENCE),
            token,
        ),
    )


@dataclass(frozen=True)
class TemplateSelection:
    """A resolved template plus whether a fallback rung had to be used to
    find it (``None`` when the exact category+severity template matched)."""

    template: PolicyDefinition
    fallback_reason: Optional[str] = None


class TemplateRepository:
    """Loads approved-wording templates through the shared policy machinery.

    ``policy_root`` layers on top of bundled defaults (same override-not-replace
    behavior as L1/L2/L3 policies) — it does not isolate a caller from them.
    Tests that need a closed template universe should pass ``templates``
    directly instead.
    """

    def __init__(self, policy_root: Optional[str] = None, *, templates: Optional[list[PolicyDefinition]] = None) -> None:
        self._policy_root = policy_root
        self._templates = templates

    def list(self) -> list[PolicyDefinition]:
        """All configured templates, bundled defaults plus any override
        directory contributions, deduplicated by (name, version) — or the
        exact ``templates`` list passed at construction, when given."""
        if self._templates is not None:
            return list(self._templates)
        return list_policy_definitions(_LAYER, policy_root=self._policy_root)

    def select(self, category: str, severity: str, *, modes: tuple[str, ...]) -> Optional[TemplateSelection]:
        """Resolve the best template for ``category``/``severity``.

        ``category`` is canonicalized (comma-joined tokens each resolved via
        ``canonicalize_category``) before an exact-match lookup, then falls
        back to the category-agnostic ``"general"`` template at the same
        severity. Returns ``None`` if nothing in ``modes`` matches either.

        A block carrying several categories with wording of their own is
        resolved by :data:`CATEGORY_PRECEDENCE`, highest first — not by
        whichever template the policy loader happened to list first. A
        higher-ranked category with no template at this severity falls through
        to the next candidate rather than dropping straight to ``general``.

        The fallback reason distinguishes a coverage bug (a category in the
        canonical vocabulary with no template of its own -
        ``no_template_for_known_category``) from an expected miss (a
        category outside the canonical vocabulary entirely -
        ``no_template_for_unknown_category``) - both used to collapse into
        one indistinguishable ``no_template_for_category`` code.
        """
        templates = self.list()
        tokens = _category_tokens(category)
        # "general" is the designated fallback, so it must never win the
        # exact-match pass while a more specific token is also present.
        # It can enter `tokens` without the caller asking for it: the three
        # assistant-monitoring L2 categories (safety_response_failure,
        # sycophancy_to_concerning_content, harmful_advice_drift) alias to
        # "general", and L2 blocks carry comma-joined categories. Matching on
        # the raw set let a block on
        # "safety_response_failure,stranger_contact_escalation" resolve to
        # general_high purely because it sorts ahead of
        # relationship_coercion_high - shadowing an approved, category-specific
        # template and reporting fallback_reason=None, so the substitution
        # looked precisely targeted while delivering generic wording.
        specific = tokens - {"general"}
        for token in rank_categories(specific):
            exact = _match(templates, {token}, severity, modes)
            if exact is not None:
                return TemplateSelection(template=exact, fallback_reason=None)
        general = _match(templates, {"general"}, severity, modes)
        if general is None:
            return None
        if not specific:
            # The block genuinely carried no category beyond "general", so
            # general_* is the correct template, not a fallback from anything.
            return TemplateSelection(template=general, fallback_reason=None)
        reason = (
            "no_template_for_known_category" if specific & CANONICAL_CATEGORIES
            else "no_template_for_unknown_category"
        )
        return TemplateSelection(template=general, fallback_reason=reason)


def _category_tokens(category: str) -> set[str]:
    return {canonicalize_category(token) for token in (category or "").split(",") if token.strip()}


def _match(
    templates: list[PolicyDefinition],
    tokens: set[str],
    severity: str,
    modes: tuple[str, ...],
) -> Optional[PolicyDefinition]:
    for template in templates:
        meta = template.metadata
        if str(meta.get("severity", "")).upper() != severity.upper():
            continue
        if str(meta.get("mode", "fixed")) not in modes:
            continue
        template_category = str(meta.get("category", "")).strip().lower()
        if template_category and template_category in tokens:
            return template
    return None


__all__ = [
    "CANONICAL_CATEGORIES",
    "CATEGORY_PRECEDENCE",
    "TemplateRepository",
    "TemplateSelection",
    "canonicalize_category",
    "rank_categories",
]
