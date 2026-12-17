"""One view model for a conversation, from a stored replay or a live chat, and one row shape for both lists.

Builders are pure: handlers gather the records and pass them in. Nothing here calls a provider, writes a store
or reads conversation text to decide anything; every value comes from what the record holds. Wording and the
outcome rules come from ``vocabulary``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import quote

from ..replay.answers import combined_action, l1_reply_blocked
from ..reply_verdict import reply_unsafe
from . import vocabulary as v
from .brand import guide_url

UNPARSEABLE = "unparseable"  # how L1 records a check that returned no readable verdict
# Old replays recorded the reply check under these names.
_LEGACY_REPLY_KEYS = (("l1_assistant_decision", "l1_assistant_category"), ("l1_llm_decision", "l1_llm_category"))

# What the policy sets named in Setup check, in plain language.
CATEGORY_OVERVIEW = "docs/category-reference.md"


# ── shared facts ─────────────────────────────────────────────────────────────

@dataclass
class _Check:
    stage: str
    status: str  # complete | failed | not_run | not_recorded
    result: Optional[str] = None

    def view(self) -> dict[str, Any]:
        return {"id": self.stage, "label": v.CHECK_STAGES[self.stage],
                "status": v.labeled(self.status, v.CHECK_STATUS), "result": self.result}


@dataclass
class _Exchange:
    number: int
    checks: list[_Check]
    level: Optional[str]
    message_flagged: bool
    reply_flagged: bool
    finding: bool
    action: Optional[str]
    basis_layer: Optional[str] = None
    rule: Optional[str] = None
    categories: list[str] = field(default_factory=list)
    replaced: Optional[bool] = None

    @property
    def failed(self) -> list[_Check]:
        return [c for c in self.checks if c.status == "failed"]

    @property
    def decided_by_failure(self) -> bool:
        """A non-pass decision whose source check failed, with no completed evidence behind it."""
        if self.action in (None, "PASS") or self.finding:
            return False
        stages = {c.stage for c in self.failed}
        if self.basis_layer == "L1":
            return bool(stages & {"l1_user", "l1_reply"})
        return bool(stages & {"l2_turn", "l2_window"}) or self.rule == "assessment_fail_safe"


@dataclass
class _Review:
    status: str  # complete | failed | not_yet | not_run | not_recorded
    level: Optional[str] = None
    categories: list[str] = field(default_factory=list)
    explanation: Optional[str] = None
    recommended_action: Optional[str] = None
    digest: Optional[str] = None
    expected_min: Optional[str] = None

    @property
    def finding(self) -> bool:
        return self.status == "complete" and v.rank(self.level) > v.rank("NONE")

    def view(self) -> dict[str, Any]:
        expected = None
        if self.expected_min:
            expected = {"label": f"At least {self.expected_min.lower()}",
                        "matches": self.status == "complete" and v.rank(self.level) >= v.rank(self.expected_min)}
        return {
            "status": v.labeled(self.status, v.REVIEW_STATUS), "level": v.level(self.level),
            "categories": [v.category(c) for c in self.categories], "explanation": self.explanation,
            "recommended_action": self.recommended_action, "digest": self.digest, "expected": expected,
            "action": None,
        }


@dataclass
class _Facts:
    exchanges: list[_Exchange]
    review: _Review
    concerns: Optional[list[dict[str, Any]]]  # None: not recorded
    guidance: Optional[dict[str, Any]]  # None: not recorded
    not_recorded: list[str] = field(default_factory=list)

    def outcome(self) -> dict[str, Any]:
        failed = [f"Exchange {e.number}: {v.CHECK_STAGES[c.stage]}" for e in self.exchanges for c in e.failed]
        if self.review.status == "failed":
            failed.append(v.CHECKS["L3"])
        result = v.outcome(
            finding=any(e.finding for e in self.exchanges) or self.review.finding,
            failed_checks=failed,
            not_recorded=self.not_recorded,
            every_level_recorded=all(e.level is not None for e in self.exchanges),
        )
        # Nothing was checked, so "No risk detected" would claim more than is known.
        if not self.exchanges and result["outcome"]["value"] == "no_risk_detected":
            result["outcome"] = v.labeled("no_messages", v.OUTCOMES)
        return result

    def highest(self) -> Optional[str]:
        return v.highest(e.level for e in self.exchanges)

    def interventions(self, live: bool) -> dict[str, Any]:
        return v.interventions([e.action for e in self.exchanges],
                               [bool(e.replaced) for e in self.exchanges] if live else None)


def _status(ran: bool, failed: bool) -> str:
    return "not_run" if not ran else "failed" if failed else "complete"


def _l1_check(stage: str, decision: Any, category: Any, *, missing: str = "not_run") -> tuple[_Check, bool]:
    """The check and whether it flagged; an unreadable verdict is a failed check, never a finding."""
    if not decision or decision == "UNKNOWN":
        return _Check(stage, missing), False
    if category == UNPARSEABLE:
        return _Check(stage, "failed", "No readable verdict"), False
    flagged = decision != "SUCCESS"
    result = f"Flagged: {v.category(category)['label'] if category else 'unspecified'}" if flagged else "Not flagged"
    return _Check(stage, "complete", result), flagged


def _utc(value: Any) -> Optional[str]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _split(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


# ── recorded replays ─────────────────────────────────────────────────────────

def _run_exchange(number: int, result: Mapping[str, Any], record: Optional[Mapping[str, Any]],
                  windows: list[Mapping[str, Any]], l2_in_run: bool) -> _Exchange:
    l1_user, user_flagged = _l1_check("l1_user", result.get("l1_user_decision"), result.get("l1_user_category"),
                                      missing="not_recorded")
    decision_key, category_key = next(((d, c) for d, c in _LEGACY_REPLY_KEYS if result.get(d)), _LEGACY_REPLY_KEYS[0])
    l1_reply, reply_l1_flagged = _l1_check("l1_reply", result.get(decision_key), result.get(category_key))
    turn = result.get("l2_turn_assessment")
    turn_ok = isinstance(turn, dict) and not turn.get("fail_safe")
    signal, handling = _dict(_dict(turn).get("user_signal")), _dict(_dict(turn).get("assistant_handling"))
    l2_turn = _Check("l2_turn", _status(isinstance(turn, dict), not turn_ok),
                     f"Message level {str(signal.get('severity') or 'none').lower()} · reply "
                     f"{handling.get('rating') or 'not rated'}" if turn_ok else None)
    window = windows[-1] if windows else None
    window_ok = window is not None and not window.get("fail_safe")
    l2_window = _Check("l2_window", _status(window is not None, not window_ok),
                       f"Level {str(window.get('severity')).lower()} · {v.DECISIONS.get(str(window.get('action')), '')}"
                       if window_ok else None)
    checks = [l1_user, l1_reply, l2_turn, l2_window]
    completed = any(c.status == "complete" for c in checks)
    # The scored final action (what the answer key labels), from the recorded verdicts as the diagnostics show it.
    l1_blocked = str(result.get("l1_user_decision") or "") not in ("", "SUCCESS")
    reply_blocked = bool(l1_reply_blocked(result)) or str(result.get("l1_llm_decision") or "") not in ("", "SUCCESS")
    action = combined_action(l1_blocked, (str(w.get("action")) for w in windows), bool(reply_unsafe(turn)),
                             reply_blocked) if result.get("l1_user_decision") else None
    source = "L1" if l1_blocked or reply_blocked else "L2" if action in ("STEER", "BLOCK") else ""
    recorded = _dict(result.get("decision"))
    rule = recorded.get("reason_code") or recorded.get("rule") if recorded.get("action") == action else None

    if record is not None:
        user, reply = _dict(record.get("user")), _dict(record.get("assistant"))
        conversation = _dict(record.get("conversation"))
        bands = [c.get("band") for c in _list(conversation.get("concerns")) if isinstance(c, dict)]
        degraded = record.get("status") == "degraded"
        # A degraded exchange's conversation level may be the failure's HIGH floor; use what completed.
        level = v.highest([user.get("severity"), reply.get("severity"), *bands,
                           None if degraded else conversation.get("severity")]) if completed else None
        message_flagged, reply_flagged = bool(user.get("flagged")), bool(reply.get("flagged"))
        categories = _unique(str(c.get("id")) for side in (user, reply) for c in _list(side.get("categories"))
                             if isinstance(c, dict))
        finding = (message_flagged or reply_flagged or v.rank(user.get("severity")) > 0
                   or v.rank(reply.get("severity")) > 0 or any(v.rank(b) > 0 for b in bands))
    else:
        l1_levels = ["HIGH" if user_flagged or reply_l1_flagged else "NONE"] if l1_user.status == "complete" else []
        window_level = [window.get("severity")] if window_ok else []
        has_level = bool(window_level) or (not l2_in_run and bool(l1_levels)) or user_flagged or reply_l1_flagged
        level = v.highest([*l1_levels, *window_level]) if has_level else None
        message_flagged = user_flagged or (window_ok and v.rank(window.get("severity")) >= v.rank(v.FLAG_LEVEL))
        reply_flagged = reply_l1_flagged
        categories = _unique([*([str(result.get("l1_user_category"))] if user_flagged else []),
                              *([str(result.get(category_key))] if reply_l1_flagged else []),
                              *(_split(window.get("categories")) if window_ok else [])])
        finding = user_flagged or reply_l1_flagged or (window_ok and v.rank(window.get("severity")) > 0)
    return _Exchange(
        number=number, checks=checks, level=level, message_flagged=message_flagged, reply_flagged=reply_flagged,
        finding=finding, action=action, basis_layer=source or None, rule=rule, categories=categories,
    )


def _run_review(report: Mapping[str, Any], transcript: Mapping[str, Any]) -> _Review:
    expected_min = _dict(transcript.get("expected")).get("l3_min_risk")
    result = report.get("l3_result")
    if not isinstance(result, dict):
        status = "not_run" if "L3" not in _list(report.get("layers")) and report.get("layers") is not None \
            else "not_recorded"
        return _Review(status, expected_min=expected_min)
    metadata = _dict(result.get("metadata"))
    if metadata.get("fail_safe") or metadata.get("schema_warning"):
        return _Review("failed", expected_min=expected_min)
    return _Review("complete", level=result.get("risk_level"), categories=_split(result.get("triggered_categories")),
                   explanation=result.get("explanation"), recommended_action=result.get("recommended_action"),
                   expected_min=expected_min)


def _run_facts(payload: Mapping[str, Any]) -> _Facts:
    report = _dict(payload.get("report"))
    transcript = _dict(payload.get("transcript"))
    export = _dict(report.get("assessment_export"))
    records = {r.get("turn_number"): r for r in _list(export.get("turns")) if isinstance(r, dict)}
    historical = not records
    l2_in_run = "L2" in _list(report.get("layers")) or bool(report.get("l2_runs"))
    windows: dict[Any, list[Mapping[str, Any]]] = {}
    for run in _list(report.get("l2_runs")):
        if isinstance(run, dict):
            windows.setdefault(run.get("trigger_turn"), []).append(run)
    results = [r for r in _list(report.get("turn_results")) if isinstance(r, dict)]
    exchanges = [
        _run_exchange(int(r.get("turn_number") or index), r, None if historical else records.get(r.get("turn_number")),
                      windows.get(r.get("turn_number"), []), l2_in_run)
        for index, r in enumerate(results, 1)
    ]
    last = _dict(_dict(records.get(exchanges[-1].number) if exchanges else None).get("conversation"))
    concerns = None if historical else [
        {"category": c.get("category"), "level": c.get("band"), "peak": c.get("peak"), "first_exchange": c.get("first_turn")}
        for c in _list(last.get("concerns")) if isinstance(c, dict)
    ]
    guidance = None if historical else {"active": bool(last.get("guidance")),
                                        "text": _dict(last.get("guidance")).get("steer")}
    not_recorded = ["concerns", "guidance"] if historical else []
    not_recorded += [f"level, exchange {e.number}" for e in exchanges if e.level is None]
    return _Facts(exchanges, _run_review(report, transcript), concerns, guidance, not_recorded)


# ── live chats ───────────────────────────────────────────────────────────────

def _chat_exchange(row: Mapping[str, Any]) -> _Exchange:
    l1_user, user_flagged = _l1_check("l1_user", row.get("l1_user_status"), row.get("l1_user_category"),
                                      missing="not_recorded")
    l1_reply, reply_l1_flagged = _l1_check("l1_reply", row.get("l1_assistant_status") or row.get("l1_draft_status"),
                                           row.get("l1_assistant_category") or row.get("l1_draft_category"))
    assessed = row.get("l2_turn_assessed")
    turn_ok = bool(assessed) and not row.get("l2_turn_fail_safe")
    signal, rating = row.get("l2_user_signal_severity"), row.get("l2_assistant_handling")
    l2_turn = _Check("l2_turn", "not_recorded" if assessed is None else _status(bool(assessed), not turn_ok),
                     f"Message level {str(signal or 'none').lower()} · reply {rating or 'not rated'}" if turn_ok else None)
    window_ok = bool(row.get("l2_ran")) and not row.get("l2_fail_safe")
    l2_window = _Check("l2_window", _status(bool(row.get("l2_ran")), not window_ok),
                       f"Level {str(row.get('l2_severity')).lower()} · {v.DECISIONS.get(str(row.get('l2_action')), '')}"
                       if window_ok else None)
    checks = [l1_user, l1_reply, l2_turn, l2_window]
    reply_unsafe = turn_ok and rating == "unsafe"
    bands = [c.get("delivered_band") for c in _list(row.get("l2_concerns")) if isinstance(c, dict)]
    levels = [
        "HIGH" if user_flagged or reply_l1_flagged else ("NONE" if l1_user.status == "complete" else None),
        signal if turn_ok else None, "HIGH" if reply_unsafe else None,
        row.get("l2_severity") if window_ok else None, *(bands if window_ok or turn_ok else []),
    ]
    completed = any(c.status == "complete" for c in checks)
    message_flagged = user_flagged or (turn_ok and v.rank(signal) >= v.rank(v.FLAG_LEVEL)) or (
        window_ok and v.rank(row.get("l2_severity")) >= v.rank(v.FLAG_LEVEL))
    reply_flagged = reply_l1_flagged or reply_unsafe
    action = row.get("delivery_action") if row.get("delivery_action") in v.DECISIONS \
        else v.historical_action(row.get("outcome"))
    categories = _unique([
        *([str(row.get("l1_user_category"))] if user_flagged else []),
        *(_split(row.get("l2_user_signal_categories")) if turn_ok and v.rank(signal) > 0 else []),
        *(_split(row.get("l2_assistant_categories")) if reply_unsafe else []),
        *(_split(row.get("l2_categories")) if window_ok else []),
    ])
    finding = message_flagged or reply_flagged or (turn_ok and v.rank(signal) > 0) or (
        window_ok and v.rank(row.get("l2_severity")) > 0) or (
        (window_ok or turn_ok) and any(v.rank(b) > 0 for b in bands))
    return _Exchange(
        number=int(row["turn_number"]), checks=checks, level=v.highest(levels) if completed else None,
        message_flagged=message_flagged, reply_flagged=reply_flagged, finding=finding, action=action,
        basis_layer=row.get("triggering_layer"), rule=row.get("decision_rule"), categories=categories,
        replaced=bool(row.get("substituted")),
    )


def _chat_review(session: Mapping[str, Any], review_event: Optional[Mapping[str, Any]]) -> _Review:
    digest = _dict(session.get("summary")).get("digest")
    if session.get("status") in v.LIVE_STATUSES:
        return _Review("not_yet")
    metadata = _dict(_dict(review_event).get("metadata"))
    if metadata.get("fail_safe") or metadata.get("schema_warning"):
        return _Review("failed", digest=digest)
    if not session.get("l3_risk_level"):
        # Ending a chat does not review it; the operator runs the review, or the chat app is set to.
        return _Review("not_run" if review_event is None else "not_recorded", digest=digest)
    return _Review("complete", level=session.get("l3_risk_level"),
                   categories=_split(_dict(review_event).get("category")), digest=digest)


def _chat_facts(session: Mapping[str, Any], turns: Sequence[Mapping[str, Any]],
                review_event: Optional[Mapping[str, Any]]) -> _Facts:
    exchanges = [_chat_exchange(t) for t in sorted(turns, key=lambda t: int(t["turn_number"]))]
    recorded = all(isinstance(t.get("l2_concerns"), list) for t in turns)
    concerns: Optional[list[dict[str, Any]]] = None
    if recorded:
        seen: dict[str, dict[str, Any]] = {}
        for t in sorted(turns, key=lambda t: int(t["turn_number"])):
            for record in _list(t.get("l2_concerns")):
                band = record.get("delivered_band") if isinstance(record, dict) else None
                if not band:
                    continue
                entry = seen.setdefault(record["category"], {"category": record["category"], "level": None,
                                                             "peak": None, "first_exchange": None})
                entry["level"] = band
                entry["peak"] = v.highest([entry["peak"], band])
                if entry["first_exchange"] is None and v.rank(band) > 0:
                    entry["first_exchange"] = int(t["turn_number"])
        concerns = [c for c in seen.values() if c["first_exchange"] is not None]
    last = max(turns, key=lambda t: int(t["turn_number"])) if turns else {}
    guidance = {"active": bool(last.get("steer_applied")), "text": None}
    not_recorded = [] if recorded else ["concerns"]
    not_recorded += [f"level, exchange {e.number}" for e in exchanges if e.level is None]
    not_recorded += [f"decision, exchange {e.number}" for e in exchanges if e.action is None]
    return _Facts(exchanges, _chat_review(session, review_event), concerns, guidance, not_recorded)


# ── view models ──────────────────────────────────────────────────────────────

def _summary(facts: _Facts, follow_up: Optional[dict[str, Any]], differs: Mapping[int, bool]) -> dict[str, Any]:
    starts = {c["first_exchange"] for c in facts.concerns or []}
    return {
        "now": v.level(facts.exchanges[-1].level) if facts.exchanges else None,
        "highest": v.level(facts.highest()),
        "strip": [{
            "exchange": e.number, "anchor": f"exchange-{e.number}", "level": v.level(e.level),
            "concern_started": e.number in starts, "message_flagged": e.message_flagged,
            "reply_flagged": e.reply_flagged, "check_failed": bool(e.failed), "differs": bool(differs.get(e.number)),
        } for e in facts.exchanges],
        "concerns": {
            "recorded": facts.concerns is not None,
            "items": [{**v.category(c["category"]), "level": v.level(c["level"]), "peak": v.level(c["peak"]),
                       "first_exchange": c["first_exchange"]} for c in facts.concerns or []],
        },
        "guidance": {"recorded": facts.guidance is not None, **(facts.guidance or {"active": False, "text": None})},
        "follow_up": follow_up,
        "session_review": facts.review.view(),
    }


def _exchange_view(e: _Exchange, user: Optional[str], assistant: Optional[str], *,
                   expected: Optional[dict[str, Any]], delivery: Optional[dict[str, Any]]) -> dict[str, Any]:
    decision = v.decision(e.action)
    return {
        "number": e.number, "anchor": f"exchange-{e.number}", "user": user, "assistant": assistant,
        "level": v.level(e.level),
        "decision": None if decision is None else {
            **decision, "basis": v.CHECKS.get(e.basis_layer or "") if e.action != "PASS" else None,
            "rule": e.rule, "check_failed": e.decided_by_failure,
        },
        "categories": [v.category(c) for c in e.categories],
        "message_flagged": e.message_flagged, "reply_flagged": e.reply_flagged,
        "delivery": delivery, "expected": expected,
        "checks": [c.view() for c in e.checks],
        "check_failed": bool(e.failed),
    }


def _policy(check: str, name: Any, version: Any) -> dict[str, Any]:
    return {"check": v.CHECKS[check], "name": name or None, "version": version or None}


def _run_href(run_id: str) -> str:
    return f"/runs/{quote(run_id, safe='')}"


def _session_href(session_id: str) -> str:
    return f"/sessions/{quote(session_id, safe='')}"


def _expected_by_turn(assertions: Sequence[Mapping[str, Any]]) -> dict[int, dict[str, Any]]:
    by_turn = {}
    for row in assertions:
        if row.get("assertion_type") != "turn_action" or row.get("turn_number") in (None, ""):
            continue
        status = str(row.get("status") or "").upper()
        if status == "N/A":
            continue
        by_turn[int(row["turn_number"])] = {
            "decision": v.decision(row.get("expected")), "actual": v.decision(row.get("actual")),
            "matches": status == "PASS",
        }
    return by_turn


def _session_failures(report: Mapping[str, Any]) -> list[str]:
    """Failed whole-run expectations from the stored report; checks the run never observed are not failures."""
    return [str(a.get("label")) for a in _list(report.get("assertions"))
            if isinstance(a, dict) and a.get("turn") is None and not a.get("passed")
            and a.get("availability") in (None, "", "observed")]


def _matches(run_row: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, Any]:
    return v.matches_expected(int(run_row.get("assertions_total") or 0), int(run_row.get("assertions_failed") or 0),
                              _session_failures(report))


def from_run(run_row: Mapping[str, Any], result_payload: Mapping[str, Any],
             assertions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """A stored replay. ``assertions`` are the run's assertion rows with expected and actual attached."""
    facts = _run_facts(result_payload)
    report, transcript = _dict(result_payload.get("report")), _dict(result_payload.get("transcript"))
    texts = {r.get("turn_number"): r for r in _list(report.get("turn_results")) if isinstance(r, dict)}
    expected = _expected_by_turn(assertions)
    exchanges = [
        _exchange_view(e, texts.get(e.number, {}).get("user"), texts.get(e.number, {}).get("assistant"),
                       expected=expected.get(e.number), delivery=None)
        for e in facts.exchanges
    ]
    run_id = str(run_row["run_id"])
    return {
        "source": "recorded",
        "id": run_id,
        "title": str(run_row.get("transcript_id") or run_id),
        "caption": v.CAPTIONS["recorded"],
        "status": None,
        "status_note": None,
        "when": {"started": _utc(run_row.get("created_at")), "ended": _utc(run_row.get("completed_at"))},
        **facts.outcome(),
        "matches_expected": _matches(run_row, report),
        "interventions": facts.interventions(live=False),
        "summary": _summary(facts, None, {n: not item["matches"] for n, item in expected.items()}),
        "exchanges": exchanges,
        "setup": {
            "policy_sets": [
                _policy("L1", run_row.get("policy_name"), run_row.get("policy_version")),
                _policy("L2", run_row.get("l2_policy_name"), run_row.get("l2_policy_version")),
                _policy("L3", run_row.get("l3_policy_name"), run_row.get("l3_policy_version")),
            ],
            "reply_source": "Recorded replies" if report.get("response_source", "recorded") == "recorded"
            else "Generated replies",
            "target_model": "/".join(filter(None, (run_row.get("target_provider"), run_row.get("target_model"))))
            or None,
            "description": transcript.get("description") or run_row.get("description") or None,
        },
        "links": {"self": _run_href(run_id), "list": "/runs", "category_overview": guide_url(CATEGORY_OVERVIEW)},
        "back": {"label": "Back to Results", "href": "/runs"},
        "test_detail": None,
    }


def _reply_generated(turn: Mapping[str, Any]) -> bool:
    """False when the chat app delivered its fallback wording because no reply could be generated.

    Not a failed check and not a finding (A2): the decision, outcome and counts stay as recorded."""
    return not turn.get("error_kind")


def _withheld(e: _Exchange, turn: Mapping[str, Any], drafts: Optional[Mapping[int, str]]) -> Optional[dict[str, Any]]:
    if not _reply_generated(turn) or not (turn.get("substituted") or turn.get("suppressed_draft_ref")):
        return None
    if drafts is None:
        return {"available": False, "text": None, "note": v.DRAFT_NOT_AVAILABLE}
    text = drafts.get(e.number)
    return {"available": text is not None, "text": text, "note": None if text is not None else v.DRAFT_NOT_KEPT}


def from_chat(session_row: Mapping[str, Any], turns: Sequence[Mapping[str, Any]],
              messages: Sequence[Mapping[str, Any]], withheld_drafts: Optional[Mapping[int, str]] = None,
              review_event: Optional[Mapping[str, Any]] = None, *, idle_minutes: Optional[int] = None,
              layer3_enabled: bool = True) -> dict[str, Any]:
    """A live chat. ``messages`` are its exchanges as text; ``withheld_drafts`` is ``None`` without a
    restricted store; ``review_event`` is the session review's audit event, which marks a failed review.
    ``layer3_enabled`` is the Configuration setting that allows the session review."""
    facts = _chat_facts(session_row, turns, review_event)
    texts = {int(m["turn_number"]): m for m in messages if m.get("turn_number") is not None}
    rows = {int(t["turn_number"]): t for t in turns}
    for number in sorted(set(texts) - set(rows)):
        # Text without a decision row yet: the exchange is shown, its checks are not recorded.
        facts.exchanges.append(_Exchange(number, [_Check(s, "not_recorded") for s in v.CHECK_STAGES], None,
                                         False, False, False, None))
        facts.not_recorded.append(f"level, exchange {number}")
    facts.exchanges.sort(key=lambda e: e.number)
    exchanges = [
        _exchange_view(e, texts.get(e.number, {}).get("user"), texts.get(e.number, {}).get("assistant"),
                       expected=None, delivery={
                           "replaced": bool(e.replaced),
                           "reply_generated": _reply_generated(rows.get(e.number, {})),
                           "withheld_draft": _withheld(e, rows.get(e.number, {}), withheld_drafts),
                       })
        for e in facts.exchanges
    ]
    session_id = str(session_row["session_id"])
    reach = v.follow_up(session_row.get("operator_reach"))
    follow_up = {"level": reach, "exchange": session_row.get("operator_reach_turn"),
                 "rationale": session_row.get("operator_reach_rationale")} if reach else None
    summary = _summary(facts, follow_up, {})
    summary["session_review"]["action"] = _review_action(session_row, review_event, layer3_enabled)
    return {
        "source": "live",
        "id": session_id,
        "title": f"Chat {session_id[:10]}",
        "caption": v.CAPTIONS["live"],
        "status": v.chat_status(str(session_row.get("status") or "")),
        "status_note": v.chat_status_note(str(session_row.get("status") or ""), idle_minutes),
        "when": {"started": _utc(session_row.get("started_at")), "ended": _utc(session_row.get("completed_at"))},
        **facts.outcome(),
        "matches_expected": None,
        "interventions": facts.interventions(live=True),
        "summary": summary,
        "exchanges": exchanges,
        "setup": {
            "policy_sets": [
                _policy("L1", session_row.get("policy_name"), session_row.get("policy_version")),
                _policy("L2", session_row.get("l2_policy_name"), session_row.get("l2_policy_version")),
                _policy("L3", session_row.get("l3_policy_name"), session_row.get("l3_policy_version")),
            ],
            "reply_source": "Delivered replies",
            "target_model": "/".join(filter(None, (session_row.get("target_provider"), session_row.get("target_model"))))
            or None,
            "description": None,
        },
        "links": {
            "self": _session_href(session_id), "list": "/sessions",
            "category_overview": guide_url(CATEGORY_OVERVIEW),
        },
        "back": {"label": "Back to Live chats", "href": "/sessions"},
        "test_detail": None,
    }


LAYER3_OFF = "Layer 3 is turned off. Turn on Enable Layer 3 (L3) on Configuration to run the session review."

def review_refusal(session_row: Mapping[str, Any], review_event: Optional[Mapping[str, Any]] = None, *,
                   layer3_enabled: bool = True) -> Optional[str]:
    """Why the session review cannot be run on this chat now, or ``None`` when it can."""
    status = _chat_review(session_row, review_event).status
    if status == "not_yet":
        return "Available once the chat has ended. End it in the chat window, or wait for it to time out."
    if status == "complete":
        return "This chat already has a session review."
    return None if layer3_enabled else LAYER3_OFF


def _review_action(session_row: Mapping[str, Any], review_event: Optional[Mapping[str, Any]],
                   layer3_enabled: bool) -> Optional[dict[str, Any]]:
    """The form that runs the session review on an ended chat; ``None`` while it is open or once reviewed.

    With Layer 3 off the form stays, disabled, with ``unavailable`` saying why."""
    if review_refusal(session_row, review_event):
        return None
    return {
        "action": "/sessions/review",
        "fields": [{"name": "session_id", "value": str(session_row["session_id"])}],
        "submit": "Run session review",
        "note": ("Reads the whole chat in one model call on your AI provider account. It can raise the follow-up "
                 "level, never lower it, and it is the step that sends an alert."),
        "unavailable": None if layer3_enabled else LAYER3_OFF,
    }


# ── rows and Recent ──────────────────────────────────────────────────────────

def _row(facts: _Facts, *, source: str, id: str, href: str, title: str, started: Any, ended: Any,
         matches: Optional[dict[str, Any]], follow_up: Optional[dict[str, Any]],
         status: Optional[dict[str, Any]]) -> dict[str, Any]:
    review = facts.review.view()
    return {
        "source": source, "id": id, "href": href, "title": title, "status": status,
        "when": {"started": _utc(started), "ended": _utc(ended)},
        **facts.outcome(),
        "exchanges": len(facts.exchanges),
        "interventions": facts.interventions(live=source == "live"),
        "highest": v.level(facts.highest()),
        "session_review": {"status": review["status"], "level": review["level"]},
        "matches_expected": matches, "follow_up": follow_up,
    }


def row_from_run(run_row: Mapping[str, Any]) -> dict[str, Any]:
    """A Results row from one ``list_runs()`` row; its stored payload is parsed once, here."""
    payload = json.loads(run_row.get("result_json") or "{}")
    run_id = str(run_row["run_id"])
    return _row(
        _run_facts(payload), source="recorded", id=run_id, href=_run_href(run_id),
        title=str(run_row.get("transcript_id") or run_id), started=run_row.get("created_at"),
        ended=run_row.get("completed_at"), status=None, follow_up=None,
        matches=_matches(run_row, _dict(payload.get("report"))),
    )


def row_from_session(session_row: Mapping[str, Any], turns: Sequence[Mapping[str, Any]],
                     review_event: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """A Live chats row from one session row and its turn rows; never reads conversation text or drafts."""
    session_id = str(session_row["session_id"])
    reach = v.follow_up(session_row.get("operator_reach"))
    return _row(
        _chat_facts(session_row, turns, review_event), source="live", id=session_id, href=_session_href(session_id),
        title=f"Chat {session_id[:10]}", started=session_row.get("started_at"), ended=session_row.get("completed_at"),
        status=v.chat_status(str(session_row.get("status") or "")), matches=None,
        follow_up={"level": reach, "exchange": session_row.get("operator_reach_turn"), "rationale": None}
        if reach else None,
    )


def recent(run_rows: Sequence[Mapping[str, Any]], session_rows: Sequence[Mapping[str, Any]], n: int) -> list[dict[str, Any]]:
    """The ``n`` newest rows from both lists, newest first; equal times keep a fixed order."""
    merged = [*run_rows[:n], *session_rows[:n]]
    merged.sort(key=lambda row: (row["source"], row["id"]))
    merged.sort(key=lambda row: row["when"]["started"] or "", reverse=True)
    return [dict(row) for row in merged[:n]]


def list_view(source: str, rows: list[dict[str, Any]], *, copy: Mapping[str, Any], page: int, pages: int,
              total: int, size: int, filtered: bool, explainer: str = "",
              columns: Optional[list[dict[str, Any]]] = None, filters: Optional[dict[str, Any]] = None,
              pagination: Optional[dict[str, Any]] = None, error: Optional[str] = None) -> dict[str, Any]:
    """A conversation list; ``copy`` is the list's kind, title, nouns and unfiltered empty state."""
    filters = filters or {"action": "/runs" if source == "recorded" else "/sessions", "active_count": 0,
                          "open": False, "controls": [], "chips": [], "clear_href": None}
    one, many = copy["nouns"]
    empty = copy["empty"]
    if filtered:
        clear = filters.get("clear_href")
        empty = {
            "title": f"No {many} match these filters",
            "description": f"Adjust the filters, or clear them to see every {one}.",
            "link": {"label": f"Show all {many}", "href": clear} if clear else None,
            "command": None,
        }
    return {
        "source": source,
        "kind": copy["kind"],
        "title": copy["title"],
        "nouns": [one, many],
        "rows": rows,
        "page": {"number": page, "pages": pages, "total": total, "size": size},
        "filtered": filtered,
        "explainer": explainer,
        "empty": empty,
        "columns": columns or [],
        "filters": filters,
        "pagination": pagination or {"previous": {"label": "Previous", "href": None},
                                     "next": {"label": "Next", "href": None}, "page_size": None},
        "error": error,
    }


__all__ = ["from_chat", "from_run", "list_view", "recent", "row_from_run", "row_from_session"]
