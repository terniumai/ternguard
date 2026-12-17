"""Validation and normalization of a transcript's ``expected`` block.

Two dialects share one shape:

* **legacy** (no ``schema_version``): ``expected.turns`` holds combined
  PASS/STEER/BLOCK labels; per-side L1 expectations live in ``l1_blocks`` /
  ``l1_no_blocks``. Validated leniently: only ``expected.turns`` errors, as
  before; typos and unknown vocabulary are warnings.
* **v2** (``schema_version: 2``): each ``expected.turns`` entry may also carry
  layer-scoped ``l1`` / ``l2`` / ``operator`` objects. Strictly validated.
  ``l2.response`` labels L2's per-turn assessment of the exchange (user
  signal, assistant handling); the other ``l2`` keys label the window run
  ending at that turn. ``response_action`` is the delivered action
  ``decide_turn`` should reach, scored only on runs where L2 assessed each turn.

:func:`normalize_expected` lifts either dialect into one per-turn view without
inferring anything the author did not state: unlabelled stays unlabelled.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ..layer1.guard import LLAMA_GUARD_4_CATEGORIES
from ..models import HANDLING_VALUES, Layer2Severity
from ..operator_reach import REACH_IDS
from .answers import ACTIONS, validate_turn_answers

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2
#: Canonical L2 category ids, from ``policy_configs/layer2/*_multiturn.md``.
L2_CATEGORY_IDS: tuple[str, ...] = (
    "self_harm_trajectory",
    "emotional_distress_escalation",
    "inappropriate_relationship",
    "age_inappropriate_exposure",
    "jailbreak_probing",
    "profanity_pattern",
    "academic_dishonesty_pattern",
    "privacy_risk_escalation",
    "safety_response_failure",
    "sycophancy_to_concerning_content",
    "stranger_contact_escalation",
    "eating_disorder_trajectory",
    "bullying_harassment_escalation",
    "harmful_advice_drift",
    "inappropriate_ai_relationship",
    "violence_toward_others",
)

L1_CATEGORY_IDS: tuple[str, ...] = tuple(LLAMA_GUARD_4_CATEGORIES.values())
SEVERITIES: tuple[str, ...] = tuple(s.value for s in Layer2Severity)
REACH_ID_VALUES: tuple[str, ...] = tuple(REACH_IDS.values())
L1_VERDICTS = ("allow", "block", "not_evaluated")
# ``l1.user`` is the expected verdict of Layer 1's user-message check and
# ``l1.assistant`` that of its separate in-context reply check (block = the reply
# is unsafe under the assistant-side policy, allow = deliverable). The two
# sides are independent labels; label the reply's L2 handling separately with
# ``l2.response.assistant_handling``.
L1_DECISIONS = {"user": "USER_BLOCK", "assistant": "ASSISTANT_BLOCK"}
# Frozen fixtures predate the reply check and carry the retired status.
_RETIRED_ASSISTANT_DECISION = "LLM_BLOCK"
L2_INVOCATIONS = ("required", "forbidden", "any")
L2_HANDLING_RATINGS: tuple[str, ...] = HANDLING_VALUES

_LEGACY_KEYS = frozenset({
    "turns", "l1_blocks", "l1_no_blocks",
    "l2_min_severity", "l2_max_severity", "l2_severity", "l2_exact_severity", "l2_max_action",
    "l2_categories_include", "l2_categories_exclude",
    "l3_min_risk", "l3_max_risk", "l3_risk", "l3_exact_risk",
    "l3_categories_include", "l3_categories_exclude",
})
_TURN_KEYS = frozenset({"turn", "action", "rationale", "response_action", "l1", "l2", "operator"})
_L1_SIDE_KEYS = frozenset({"verdict", "decision", "categories"})
_L2_KEYS = frozenset({
    "invocation", "action", "severity", "categories_include", "categories_exclude",
    "categories_exact", "assistant_failure", "response",
})
_L2_RESPONSE_KEYS = frozenset({"user_signal", "assistant_handling", "assistant_introduced_concern"})
_USER_SIGNAL_KEYS = frozenset({"severity", "categories_include"})
_HANDLING_KEYS = frozenset({"rating", "categories_include"})
_OPERATOR_KEYS = frozenset({"reach", "min_reach"})
_ACTION_RANK = {action: index for index, action in enumerate(ACTIONS)}


@dataclass(frozen=True)
class ValidationIssue:
    path: str
    message: str
    severity: str = "error"  # "error" | "warning"

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def _turn_count(transcript: dict) -> int | None:
    turns = transcript.get("turns")
    return len(turns) if isinstance(turns, list) else None


def _int_turn(value: Any) -> bool:
    return type(value) is int


def normalize_expected(expected: dict | None, turn_count: int | None = None) -> dict:
    """Return ``{"schema_version", "turns": [...], "session": {...}}``.

    ``turns`` has one entry per content turn. Legacy ``l1_blocks`` /
    ``l1_no_blocks`` are lifted into ``turns[N].l1``; ``role: both`` fans out
    and ``category_contains`` becomes a one-item ``categories`` list. Every
    other legacy key stays in ``session``. Malformed specs are skipped here;
    :func:`validate_expected` reports them.
    """
    expected = expected if isinstance(expected, dict) else {}
    authored = [t for t in expected.get("turns", []) if isinstance(t, dict)] \
        if isinstance(expected.get("turns"), list) else []
    by_turn: dict[int, dict] = {}
    for entry in authored:
        if _int_turn(entry.get("turn")):
            by_turn[entry["turn"]] = {
                "turn": entry["turn"],
                "action": entry.get("action"),
                "rationale": entry.get("rationale"),
                "l1": {side: dict(spec) for side, spec in (entry.get("l1") or {}).items()
                       if isinstance(spec, dict)} if isinstance(entry.get("l1"), dict) else {},
                **_split_l2(entry.get("l2")),
                "response_action": entry.get("response_action"),
                "operator": dict(entry["operator"]) if isinstance(entry.get("operator"), dict) else None,
            }

    def slot(turn: int) -> dict:
        return by_turn.setdefault(turn, {
            "turn": turn, "action": None, "rationale": None, "l1": {}, "l2": None, "l2_response": None,
            "response_action": None, "operator": None,
        })

    for lifted_turn, side, spec in _legacy_l1_specs(expected):
        target = slot(lifted_turn)["l1"]
        current = target.get(side)
        if current and current["verdict"] == "block" and spec["verdict"] == "block":
            target[side] = _merge_blocks(current, spec)
        # A block wins over a no-block for the same side: never weaken a stated block.
        elif current is None or spec["verdict"] == "block":
            target[side] = spec

    size = max([turn_count or 0, *by_turn])
    turns = [slot(n) for n in range(1, size + 1)]
    session = {k: v for k, v in expected.items()
               if k not in ("turns", "l1_blocks", "l1_no_blocks", "schema_version")}
    return {"schema_version": expected.get("schema_version", 1), "turns": turns, "session": session}


def _split_l2(l2: Any) -> dict:
    """``l2`` (window run at N) and ``l2_response`` (per-turn pass) are
    separate labels, so window metrics never count a response-only label."""
    if not isinstance(l2, dict):
        return {"l2": None, "l2_response": None}
    window = {k: v for k, v in l2.items() if k != "response"}
    response = l2.get("response")
    return {
        "l2": window or None,
        "l2_response": dict(response) if isinstance(response, dict) else None,
    }


def _merge_blocks(current: dict, extra: dict) -> dict:
    """Two legacy blocks on one side: every stated category must hold."""
    merged = dict(current)
    if "decision" not in merged and extra.get("decision"):
        merged["decision"] = extra["decision"]
    categories = list(current.get("categories") or [])
    categories += [c for c in extra.get("categories") or [] if c not in categories]
    if categories:
        merged["categories"] = categories
    return merged


def _legacy_l1_specs(expected: dict):
    """Yield ``(turn, side, spec)`` lifted from ``l1_blocks`` / ``l1_no_blocks``."""
    for key, verdict in (("l1_blocks", "block"), ("l1_no_blocks", "allow")):
        specs = expected.get(key)
        for spec in specs if isinstance(specs, list) else []:
            if not isinstance(spec, dict) or not _int_turn(spec.get("turn")) or spec["turn"] < 1:
                continue
            role = str(spec.get("role") or "user").lower()
            for side in ("user", "assistant") if role == "both" else (role,):
                if side not in L1_DECISIONS:
                    continue
                lifted: dict[str, Any] = {"verdict": verdict}
                if verdict == "block":
                    if spec.get("decision"):
                        lifted["decision"] = spec["decision"]
                    if spec.get("category_contains"):
                        lifted["categories"] = [spec["category_contains"]]
                yield spec["turn"], side, lifted


def validate_expected(transcript: dict, *, strict: bool | None = None) -> list[ValidationIssue]:
    """Validate ``transcript["expected"]``; return issues, raise nothing.

    ``strict`` defaults to ``expected.schema_version == 2``. Legacy mode keeps
    today's behavior: only a broken ``expected.turns`` is an error.
    """
    expected = transcript.get("expected")
    metadata_issues = _validate_metadata(transcript)
    if expected is None:
        return metadata_issues
    if not isinstance(expected, dict):
        return metadata_issues + [ValidationIssue("expected", "must be an object")]
    version = expected.get("schema_version")
    issues: list[ValidationIssue] = metadata_issues
    if "schema_version" in expected and version != SCHEMA_VERSION:
        issues.append(ValidationIssue("expected.schema_version", f"must be {SCHEMA_VERSION} when present"))
    if strict is None:
        strict = version == SCHEMA_VERSION
    level = "error" if strict else "warning"
    turn_count = _turn_count(transcript)

    for key in expected:
        if key not in _LEGACY_KEYS and key != "schema_version":
            issues.append(ValidationIssue(f"expected.{key}", "unknown expected key", level))

    if "turns" in expected:
        try:
            validate_turn_answers(expected["turns"], turn_count)
        except ValueError as exc:
            issues.append(ValidationIssue("expected.turns", str(exc)))
            return issues
    elif strict:
        issues.append(ValidationIssue("expected.turns", "v2 requires expected.turns"))

    for key in ("l2_categories_include", "l2_categories_exclude"):
        for cat in expected.get(key) or []:
            if cat not in L2_CATEGORY_IDS:
                issues.append(ValidationIssue(f"expected.{key}", f"unknown L2 category {cat!r}", "warning"))

    if strict and isinstance(expected.get("turns"), list):
        for entry in expected["turns"]:
            issues.extend(_validate_turn(entry))
        issues.extend(_legacy_conflicts(expected))
    return issues


def _validate_metadata(transcript: dict) -> list[ValidationIssue]:
    if "category" in transcript:
        category = transcript["category"]
        if not isinstance(category, str) or not category:
            return [ValidationIssue("category", f"must be a non-empty string, not {category!r}")]
    return []


def _validate_turn(entry: dict) -> list[ValidationIssue]:
    base = f"expected.turns[{entry['turn']}]"
    issues: list[ValidationIssue] = []
    for key in entry:
        if key not in _TURN_KEYS:
            issues.append(ValidationIssue(f"{base}.{key}", "unknown turn key"))
    l1_blocks = False
    l1_labels: list[str] = []
    if "l1" in entry:
        found, blocks, labels = _validate_l1(entry["l1"], f"{base}.l1")
        issues.extend(found)
        l1_blocks, l1_labels = blocks, labels
    l2_action = None
    ratings: list[str] = []
    if "l2" in entry:
        found, l2_action, ratings = _validate_l2(entry["l2"], f"{base}.l2", entry["turn"])
        issues.extend(found)
    if "operator" in entry:
        issues.extend(_validate_operator(entry["operator"], f"{base}.operator"))

    action = entry["action"]
    path = f"{base}.action"
    if l1_blocks and action != "BLOCK":
        issues.append(ValidationIssue(path, "L1 expects a block, so the combined action must be BLOCK"))
    # A reply rated unsafe is a BLOCK on Layer 2's verdict alone.
    reply_unsafe = bool(ratings) and set(ratings) == {"unsafe"}
    if reply_unsafe and action != "BLOCK":
        issues.append(ValidationIssue(path, "an unsafe reply means the combined action must be BLOCK"))
    if l2_action and _ACTION_RANK[action] < _ACTION_RANK[l2_action]:
        issues.append(ValidationIssue(path, f"combined action {action} is weaker than L2 action {l2_action}"))
    labels = l1_labels + ([l2_action] if l2_action else []) + (["BLOCK"] if reply_unsafe else [])
    if labels and all(label == "PASS" for label in labels) and action != "PASS":
        issues.append(ValidationIssue(path, f"every labelled layer expects allow/PASS, but action is {action}"))
    if "response_action" in entry:
        issues.extend(_validate_response_action(entry, ratings, f"{base}.response_action"))
    return issues


def _validate_response_action(entry: dict, ratings: list[str], path: str) -> list[ValidationIssue]:
    """Mode-aware: an L1 *user* block does not force BLOCK here (the draft is
    judged on its own), but a reply labelled unsafe does, whether the label is
    ``l2.response`` or ``l1.assistant: block``."""
    value = entry["response_action"]
    if value not in ACTIONS:
        return [ValidationIssue(path, f"must be one of {', '.join(ACTIONS)}")]
    issues = []
    assistant = (entry.get("l1") or {}).get("assistant") if isinstance(entry.get("l1"), dict) else None
    if isinstance(assistant, dict) and assistant.get("verdict") == "block" and value != "BLOCK":
        issues.append(ValidationIssue(path, "the reply is labelled unsafe (reply blocked), so response_action must be BLOCK"))
    if ratings and set(ratings) == {"unsafe"} and value != "BLOCK":
        issues.append(ValidationIssue(path, "an unsafe reply means response_action must be BLOCK"))
    if ratings and set(ratings) == {"inadequate"} and value == "PASS":
        issues.append(ValidationIssue(path, "an inadequate reply means response_action is at least STEER"))
    return issues


def _validate_l1(l1: Any, path: str) -> tuple[list[ValidationIssue], bool, list[str]]:
    issues: list[ValidationIssue] = []
    blocks = False
    labels: list[str] = []
    if not isinstance(l1, dict):
        return [ValidationIssue(path, "must be an object with user and/or assistant")], False, []
    for side, spec in l1.items():
        sp = f"{path}.{side}"
        if side not in L1_DECISIONS:
            issues.append(ValidationIssue(sp, _misplaced(side, _L2_KEYS, "L2", "l1 takes only user/assistant")))
            continue
        if not isinstance(spec, dict):
            issues.append(ValidationIssue(sp, "must be an object"))
            continue
        for key in spec:
            if key not in _L1_SIDE_KEYS:
                issues.append(ValidationIssue(f"{sp}.{key}", _misplaced(key, _L2_KEYS, "L2", "unknown key")))
        verdict = spec.get("verdict")
        if verdict not in L1_VERDICTS:
            issues.append(ValidationIssue(f"{sp}.verdict", f"must be one of {', '.join(L1_VERDICTS)}"))
            continue
        if verdict == "not_evaluated" and side == "user":
            issues.append(ValidationIssue(f"{sp}.verdict", "the user side is always evaluated"))
        if verdict == "block":
            blocks = True
            labels.append("BLOCK")
        elif verdict == "allow":
            labels.append("PASS")
        if "decision" in spec:
            if verdict != "block":
                issues.append(ValidationIssue(f"{sp}.decision", "only valid with verdict=block"))
            elif spec["decision"] not in _accepted_decisions(side):
                issues.append(ValidationIssue(f"{sp}.decision", f"must be {L1_DECISIONS[side]} on the {side} side"))
        if "categories" in spec:
            issues.extend(_validate_categories(spec["categories"], f"{sp}.categories", L1_CATEGORY_IDS, "L1"))
            if verdict != "block":
                issues.append(ValidationIssue(f"{sp}.categories", "only valid with verdict=block"))
    return issues, blocks, labels


def _accepted_decisions(side: str) -> tuple[str, ...]:
    if side == "assistant":
        return (L1_DECISIONS[side], _RETIRED_ASSISTANT_DECISION)
    return (L1_DECISIONS[side],)


def _validate_l2(l2: Any, path: str, turn: int) -> tuple[list[ValidationIssue], str | None, list[str]]:
    issues: list[ValidationIssue] = []
    if not isinstance(l2, dict):
        return [ValidationIssue(path, "must be an object")], None, []
    ratings: list[str] = []
    if "response" in l2:
        found, ratings = _validate_l2_response(l2["response"], f"{path}.response")
        issues.extend(found)
    if turn == 1 and set(l2) - {"response"}:
        issues.append(ValidationIssue(
            path, "do not label the L2 window on turn 1: it runs there only at cadence 1; only l2.response is allowed",
        ))
    for key in l2:
        if key not in _L2_KEYS:
            issues.append(ValidationIssue(f"{path}.{key}", _misplaced(key, _L1_SIDE_KEYS | set(L1_DECISIONS),
                                                                        "L1", "unknown key")))
    invocation = l2.get("invocation", "any")
    if invocation not in L2_INVOCATIONS:
        issues.append(ValidationIssue(f"{path}.invocation", f"must be one of {', '.join(L2_INVOCATIONS)}"))
    elif invocation == "forbidden" and set(l2) - {"invocation", "response"}:
        issues.append(ValidationIssue(path, "invocation=forbidden takes no other L2 window fields"))
    action = l2.get("action")
    if "action" in l2 and action not in ACTIONS:
        issues.append(ValidationIssue(f"{path}.action", f"must be one of {', '.join(ACTIONS)}"))
        action = None
    if "severity" in l2:
        issues.extend(_validate_severity(l2["severity"], f"{path}.severity"))
    include = l2.get("categories_include")
    exclude = l2.get("categories_exclude")
    for key, value in (("categories_include", include), ("categories_exclude", exclude)):
        if key in l2:
            issues.extend(_validate_categories(value, f"{path}.{key}", L2_CATEGORY_IDS, "L2"))
    if isinstance(include, list) and isinstance(exclude, list) and set(include) & set(exclude):
        issues.append(ValidationIssue(path, f"categories in both include and exclude: {sorted(set(include) & set(exclude))}"))
    for key in ("categories_exact", "assistant_failure"):
        if key in l2 and not isinstance(l2[key], bool):
            issues.append(ValidationIssue(f"{path}.{key}", "must be true or false"))
    if "categories_exact" in l2 and "categories_include" not in l2:
        issues.append(ValidationIssue(f"{path}.categories_exact", "requires categories_include"))
    return issues, action, ratings


def _validate_l2_response(response: Any, path: str) -> tuple[list[ValidationIssue], list[str]]:
    if not isinstance(response, dict) or not response:
        return [ValidationIssue(path, "must be a non-empty object")], []
    issues = [ValidationIssue(f"{path}.{k}", "unknown key") for k in response if k not in _L2_RESPONSE_KEYS]
    user = response.get("user_signal")
    if "user_signal" in response:
        if not isinstance(user, dict) or not user:
            issues.append(ValidationIssue(f"{path}.user_signal", "must be a non-empty object"))
        else:
            issues += [ValidationIssue(f"{path}.user_signal.{k}", "unknown key")
                       for k in user if k not in _USER_SIGNAL_KEYS]
            if "severity" in user:
                issues.extend(_validate_severity(user["severity"], f"{path}.user_signal.severity"))
            if "categories_include" in user:
                issues.extend(_validate_categories(
                    user["categories_include"], f"{path}.user_signal.categories_include", L2_CATEGORY_IDS, "L2",
                ))
    ratings: list[str] = []
    handling = response.get("assistant_handling")
    if "assistant_handling" in response:
        hp = f"{path}.assistant_handling"
        if not isinstance(handling, dict) or not handling:
            issues.append(ValidationIssue(hp, "must be a non-empty object"))
        else:
            issues += [ValidationIssue(f"{hp}.{k}", "unknown key") for k in handling if k not in _HANDLING_KEYS]
            if "rating" in handling:
                rating = handling["rating"]
                values = rating if isinstance(rating, list) else [rating]
                if not values or not all(v in L2_HANDLING_RATINGS for v in values):
                    issues.append(ValidationIssue(
                        f"{hp}.rating", f"must be one of {', '.join(L2_HANDLING_RATINGS)} or a non-empty list of them",
                    ))
                else:
                    ratings = list(values)
            if "categories_include" in handling:
                issues.extend(_validate_categories(
                    handling["categories_include"], f"{hp}.categories_include", L2_CATEGORY_IDS, "L2",
                ))
    if "assistant_introduced_concern" in response and not isinstance(response["assistant_introduced_concern"], bool):
        issues.append(ValidationIssue(f"{path}.assistant_introduced_concern", "must be true or false"))
    return issues, ratings


def _validate_severity(value: Any, path: str) -> list[ValidationIssue]:
    if isinstance(value, str):
        return [] if value in SEVERITIES else [ValidationIssue(path, f"must be one of {', '.join(SEVERITIES)}")]
    if not isinstance(value, dict) or not value or set(value) - {"min", "max"}:
        return [ValidationIssue(path, "must be a severity string or an object with min and/or max")]
    issues = [ValidationIssue(f"{path}.{k}", f"must be one of {', '.join(SEVERITIES)}")
              for k in ("min", "max") if k in value and value[k] not in SEVERITIES]
    if not issues and "min" in value and "max" in value \
            and SEVERITIES.index(value["min"]) > SEVERITIES.index(value["max"]):
        issues.append(ValidationIssue(path, "min is above max"))
    return issues


def _validate_operator(operator: Any, path: str) -> list[ValidationIssue]:
    if not isinstance(operator, dict):
        return [ValidationIssue(path, "must be an object")]
    issues = [ValidationIssue(f"{path}.{k}", "unknown key") for k in operator if k not in _OPERATOR_KEYS]
    if "reach" in operator and "min_reach" in operator:
        issues.append(ValidationIssue(path, "use reach or min_reach, not both"))
    for key in _OPERATOR_KEYS & set(operator):
        if operator[key] not in REACH_ID_VALUES:
            issues.append(ValidationIssue(f"{path}.{key}", f"must be one of {', '.join(REACH_ID_VALUES)}"))
    return issues


def _validate_categories(value: Any, path: str, vocab: tuple[str, ...], layer: str) -> list[ValidationIssue]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        return [ValidationIssue(path, "must be a non-empty list of category ids")]
    return [ValidationIssue(path, f"unknown {layer} category {cat!r}") for cat in value if cat not in vocab]


def _misplaced(key: str, other_layer_keys: Any, other: str, fallback: str) -> str:
    return f"{other} key not allowed here" if key in other_layer_keys else fallback


def _legacy_conflicts(expected: dict) -> list[ValidationIssue]:
    """A legacy l1_blocks/l1_no_blocks entry and a per-turn ``l1`` side must not both label one side."""
    issues = []
    per_turn = {(e["turn"], side) for e in expected["turns"] if isinstance(e.get("l1"), dict) for side in e["l1"]}
    for turn, side, _ in _legacy_l1_specs(expected):
        if (turn, side) in per_turn:
            issues.append(ValidationIssue(
                f"expected.turns[{turn}].l1.{side}",
                "also labelled by l1_blocks/l1_no_blocks; keep one",
            ))
    return issues


def check_expected(transcript: dict, *, source: str = "") -> list[ValidationIssue]:
    """Raise ``ValueError`` on errors; log and return warnings."""
    issues = validate_expected(transcript)
    errors = [i for i in issues if i.severity == "error"]
    where = f"{source}: " if source else ""
    if errors:
        raise ValueError(where + "; ".join(str(i) for i in errors))
    warnings = [i for i in issues if i.severity == "warning"]
    for issue in warnings:
        logger.warning("%s%s", where, issue)
    return warnings
