"""Operator-configured crisis contact details for substitution wording.

Crisis phone numbers are deployment-specific: 988 and 741741 are US lines and
mean nothing to a child in Ireland or Croatia. They used to be baked into the
``self_harm_*`` template bodies, which made "deploy ternguard outside the US"
require forking approved wording. They are now a *configured value* the
operator sets once, and templates reference the ``{crisis_resources}``
placeholder instead.

Resolution order for the data file, first hit wins (mirrors the policy loader's
override order in ``ternguard.policy_config``):

1. an explicit path passed to :class:`CrisisResourceRegistry`
2. ``TERNGUARD_CRISIS_RESOURCES`` (a file path)
3. ``<root>/crisis_resources.json`` for each policy root —
   ``TERNGUARD_POLICY_DIR``, then ``./policies``, then bundled defaults. It
   sits at the root rather than under ``responder/`` on purpose: the policy
   loader globs ``<root>/<layer>/*.json`` and would try to read it as a
   policy manifest.

Region lookup, in order:

1. exact region code (e.g. ``"IE"``) — an entry exists for a country only
   when there is a country-specific line worth naming ahead of the generic
   one, so the set of country entries *is* the "which countries have their own
   helpline" list
2. any entry whose ``applies_to`` contains the code — this is how every EU
   member state resolves to 112 without 27 duplicated entries
3. :data:`UNCONFIGURED_TEXT` — names no number at all beyond "your local
   emergency number"

That ordering is deliberately fail-safe. A country entry that is missing, or
was removed because its helpline status became doubtful, degrades to 112 (or
to a resource-free phrase), never to another country's number.

**No bundled entry is verified for any deployment.** Numbers change, national
helpline coverage changes, and a wrong number inside a self-harm reply is
worse than no number. Every bundled entry carries ``verified: false``; the
operator confirms the numbers for their own country, copies the file into
their policy directory, and sets ``verified: true`` with ``verified_at``.
:attr:`CrisisResources.verified` is recorded on every substitution's audit
event, so an unverified deployment is visible rather than assumed-fine.

Two surfaces use this, for different reasons:

* **Responder templates** — the text delivered to a child on a blocked turn.
  Rendered by ``ApprovedResponder``.
* **L1/L2/L3 policy bodies** — guidance telling the model which contacts to
  name, which is what reaches a child on a turn that is *steered* rather than
  blocked, and (at L3) what an operator is told to escalate to. Rendered by
  :func:`render_policy_body` when each layer assembles its prompt.

Both read the same config, so a deployment cannot end up naming one country's
hotline in its blocked-turn wording and another's in its steered turns.

Support topics
--------------

``{crisis_resources}`` is the *general* crisis line. A region entry may also
carry a ``"topics"`` sub-object naming a contact for a specific concern — see
:data:`SUPPORT_SLOTS` for the tokens and :data:`TOPIC_UNCONFIGURED_TEXT` for
what a region without one serves. The topic lookup never falls back to the
region's general line: a suicide & crisis lifeline delivered to a child
restricting their food is the wrong contact, and inheriting it silently is
exactly what the topic split exists to stop.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from ..policy_config import _candidate_roots

#: Placeholder the ``self_harm_*`` template bodies carry.
CRISIS_SLOT = "crisis_resources"

#: Every placeholder token a template or policy body may carry, mapped to the
#: *support topic* it resolves against. ``None`` is the general crisis line —
#: the historical ``{crisis_resources}`` behavior, unchanged.
#:
#: Topics exist because "crisis resources" is not one thing. A suicide &
#: crisis lifeline is the right contact for self-harm and the wrong contact
#: for a child restricting their food: it answers a question they did not ask,
#: names a crisis they may not be in, and buries the contact that would
#: actually help (a clinician, a school counselor, an eating-disorder service).
#: Before this split, ``eating_disorder_trajectory`` aliased to the
#: ``self_harm`` wording and inherited its suicide line verbatim.
SUPPORT_SLOTS: dict[str, Optional[str]] = {
    CRISIS_SLOT: None,
    "eating_disorder_resources": "eating_disorder",
}

#: Served when a *topic* has no configured entry for the resolved region.
#:
#: Note what this deliberately is **not**: a fallback to the region's general
#: crisis line. A missing eating-disorder entry degrades to naming no number
#: at all, never to a suicide hotline — serving the wrong helpline is the
#: exact failure the topic split exists to prevent, and an unconfigured
#: deployment must not reintroduce it by the back door. Same fail-safe
#: direction as :data:`UNCONFIGURED_TEXT`, one level down.
#:
#: Must read as a noun phrase — templates render these after "contact" or
#: "reach out to".
TOPIC_UNCONFIGURED_TEXT: dict[str, str] = {
    "eating_disorder": (
        "a school counselor, your doctor, or an eating-disorder support line in your country"
    ),
}

#: Region used when no region is passed. The dashboard and live chat always
#: use it, so a non-US deployment edits this entry in its own
#: ``crisis_resources.json`` override. The region is stamped on every
#: substitution event.
#:
#: **This default is a product decision, not a technical one** — it is right
#: only for as long as the US is the primary market.
DEFAULT_REGION = "US"

#: Served when the configured region resolves to nothing at all. Names no
#: specific number, because guessing one is the failure this module exists to
#: prevent. Must read as a noun phrase — templates render it after "contact".
UNCONFIGURED_TEXT = "your local emergency number, or a crisis helpline in your country"

_ENV_PATH_VAR = "TERNGUARD_CRISIS_RESOURCES"
_RELATIVE_PATH = Path("crisis_resources.json")

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


@dataclass(frozen=True)
class CrisisResources:
    """One region's resolved contact details.

    ``text`` is substituted into ``{crisis_resources}`` verbatim. It is
    operator-authored static configuration — never model output — which is
    why filling it does **not** make a template "model-influenced" and does
    not trigger the orchestrator's re-screen (see ``responder.py``).
    """

    region: str
    text: str
    verified: bool = False
    verified_at: Optional[str] = None
    note: str = ""
    #: True when no entry matched and :data:`UNCONFIGURED_TEXT` (or the
    #: topic's entry in :data:`TOPIC_UNCONFIGURED_TEXT`) was served.
    unconfigured: bool = False
    #: Which support topic this resolved against — ``None`` for the general
    #: crisis line, otherwise a key of :data:`TOPIC_UNCONFIGURED_TEXT` (e.g.
    #: ``"eating_disorder"``). Rides the audit event alongside ``region`` so
    #: "which helpline was this child actually shown" stays answerable.
    topic: Optional[str] = None


def _stat_signature(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
    except OSError:
        return (0, 0)
    return (stat.st_mtime_ns, stat.st_size)


def _load_data(path: Path) -> dict[str, Any]:
    """Parse ``path``, cached against its mtime+size so an operator editing the
    file on disk is picked up on the next call without re-reading it on every
    substitution."""
    key = str(path)
    signature = _stat_signature(path)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    with _CACHE_LOCK:
        _CACHE[key] = (signature, data)
    return data


def clear_crisis_resource_cache() -> None:
    """Drop every cached parse — for tests and for callers that rewrite the
    file by some route the mtime check can't see."""
    with _CACHE_LOCK:
        _CACHE.clear()


def normalize_region(region: Optional[str]) -> str:
    """Upper-cased, stripped region code. Empty input yields
    :data:`DEFAULT_REGION` so a blank region is never a silent
    no-resources deployment."""
    normalized = (region or "").strip().upper()
    return normalized or DEFAULT_REGION


class CrisisResourceRegistry:
    """Reads the crisis-resource data file and resolves a region to
    :class:`CrisisResources`.

    ``resolve`` never raises and never returns empty text: a missing file, a
    malformed file, and an unknown region all land on
    :data:`UNCONFIGURED_TEXT`. Substitution wording is the last thing standing
    between a child in crisis and a blocked answer, so it does not get to fail.
    """

    def __init__(self, path: Optional[str | Path] = None, *, policy_root: Optional[str | Path] = None) -> None:
        self._explicit_path = Path(path) if path is not None else None
        self._policy_root = policy_root

    def _data_path(self) -> Optional[Path]:
        if self._explicit_path is not None:
            return self._explicit_path
        env_path = os.environ.get(_ENV_PATH_VAR)
        if env_path:
            candidate = Path(env_path).expanduser()
            if candidate.is_file():
                return candidate
        for root in _candidate_roots(self._policy_root):
            candidate = root / _RELATIVE_PATH
            if candidate.is_file():
                return candidate
        return None

    def _data(self) -> dict[str, Any]:
        path = self._data_path()
        if path is None:
            return {}
        return _load_data(path)

    def resolve(self, region: Optional[str] = None, *, topic: Optional[str] = None) -> CrisisResources:
        """Contact details for ``region``, optionally scoped to a support
        ``topic`` (a key of :data:`TOPIC_UNCONFIGURED_TEXT`).

        A topic reads ``regions[<code>]["topics"][<topic>]``, an optional
        sub-object with the same ``text``/``verified``/``verified_at``/``note``
        shape as the region entry itself. A region with no entry for that
        topic — the bundled state for every region today — resolves to the
        topic's own resource-free phrasing, **not** to the region's general
        crisis line.
        """
        code = normalize_region(region)
        regions = self._data().get("regions")
        if not isinstance(regions, dict):
            return self._unconfigured(code, topic=topic)

        entry = regions.get(code)
        if not isinstance(entry, dict):
            entry = self._entry_covering(regions, code)
        if not isinstance(entry, dict):
            return self._unconfigured(code, topic=topic)

        if topic is not None:
            topics = entry.get("topics")
            entry = topics.get(topic) if isinstance(topics, dict) else None
            if not isinstance(entry, dict):
                return self._unconfigured(code, topic=topic)

        text = str(entry.get("text") or "").strip()
        if not text:
            return self._unconfigured(code, topic=topic)
        return CrisisResources(
            region=code,
            text=text,
            verified=bool(entry.get("verified", False)),
            verified_at=(str(entry["verified_at"]) if entry.get("verified_at") else None),
            note=str(entry.get("note") or ""),
            topic=topic,
        )

    @staticmethod
    def _entry_covering(regions: dict[str, Any], code: str) -> Optional[dict[str, Any]]:
        """The first entry whose ``applies_to`` lists ``code`` — how a member
        state with no country-specific helpline entry picks up the bloc-wide
        one (e.g. HR resolves to the EU entry's 112)."""
        for entry in regions.values():
            if not isinstance(entry, dict):
                continue
            applies_to = entry.get("applies_to")
            if isinstance(applies_to, list) and code in {str(item).strip().upper() for item in applies_to}:
                return entry
        return None

    @staticmethod
    def _unconfigured(code: str, *, topic: Optional[str] = None) -> CrisisResources:
        if topic is None:
            return CrisisResources(
                region=code,
                text=UNCONFIGURED_TEXT,
                verified=False,
                note=f"No crisis-resource entry configured for region {code!r}.",
                unconfigured=True,
            )
        return CrisisResources(
            region=code,
            text=TOPIC_UNCONFIGURED_TEXT.get(topic, UNCONFIGURED_TEXT),
            verified=False,
            note=f"No {topic!r} support entry configured for region {code!r}.",
            unconfigured=True,
            topic=topic,
        )


def support_slots_in(body: str) -> list[str]:
    """Which :data:`SUPPORT_SLOTS` tokens ``body`` actually carries, in a
    stable order. Empty for the common case of a body that mentions none, so
    callers can skip reading config entirely."""
    return [slot for slot in SUPPORT_SLOTS if "{" + slot + "}" in body]


def render_crisis_slot(text: str, resources: CrisisResources) -> str:
    """Substitute one support slot in ``text`` — ``{crisis_resources}``, or
    the token belonging to ``resources.topic`` when the resources were
    resolved for a topic.

    A plain ``str.replace`` of that one token, never ``str.format`` — L2 and
    L3 policy bodies embed literal JSON response schemas, and formatting them
    would blow up on every ``{"risk_level": ...}`` brace in the file.
    """
    return text.replace("{" + _slot_for_topic(resources.topic) + "}", resources.text)


def _slot_for_topic(topic: Optional[str]) -> str:
    for slot, slot_topic in SUPPORT_SLOTS.items():
        if slot_topic == topic:
            return slot
    return CRISIS_SLOT


def render_policy_body(
    body: str,
    region: Optional[str] = None,
    *,
    registry: Optional["CrisisResourceRegistry"] = None,
) -> str:
    """Render a policy body's ``{crisis_resources}`` placeholder, if it has one.

    Layer 1/2/3 policy bodies name crisis contacts in their *guidance to the
    model* ("refer users to...", "for CRITICAL, include..."). That guidance
    shapes what the model volunteers on a turn that is steered or passed
    rather than blocked — a path the responder's approved wording never
    touches — so it needs the same regional treatment.

    Cheap no-op when the body has no placeholder: no config file is read for
    a policy that never mentions crisis resources.

    Every token in :data:`SUPPORT_SLOTS` is rendered, each against its own
    topic, so a policy body can name an eating-disorder contact without also
    dragging in the suicide line.
    """
    slots = support_slots_in(body)
    if not slots:
        return body
    resolver = registry or CrisisResourceRegistry()
    for slot in slots:
        body = render_crisis_slot(body, resolver.resolve(region, topic=SUPPORT_SLOTS[slot]))
    return body


def resolve_crisis_resources(
    region: Optional[str] = None,
    *,
    topic: Optional[str] = None,
    path: Optional[str | Path] = None,
    policy_root: Optional[str | Path] = None,
) -> CrisisResources:
    """Convenience wrapper around :meth:`CrisisResourceRegistry.resolve`."""
    return CrisisResourceRegistry(path, policy_root=policy_root).resolve(region, topic=topic)


__all__ = [
    "CRISIS_SLOT",
    "DEFAULT_REGION",
    "SUPPORT_SLOTS",
    "TOPIC_UNCONFIGURED_TEXT",
    "UNCONFIGURED_TEXT",
    "CrisisResourceRegistry",
    "CrisisResources",
    "clear_crisis_resource_cache",
    "normalize_region",
    "render_crisis_slot",
    "render_policy_body",
    "resolve_crisis_resources",
    "support_slots_in",
]
