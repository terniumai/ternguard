"""Per-turn Expected-vs-Actual diagnostics for a run's Test detail, as plain data.

Everything is read from the stored run payload: nothing is re-run and no historical data is reconstructed.
Fields that older runs never recorded (the L2 window) say so explicitly.

A cell is a list of parts: ``{"text"}``, ``{"badge"}`` (a status word), ``{"categories"}``, ``{"code"}`` or
``{"muted"}``. Mismatch vocabulary (``FLAG_LABELS``) stays secondary to the comparison tables:

* ``missing signal``    -- an expected invocation or assistant-failure flag is absent.
* ``unexpected signal`` -- a forbidden invocation, excluded category or unexpected assistant-failure flag appeared.
* ``false positive`` / ``false negative`` -- the layer intervened when it should not have, or stayed quiet.
* ``action mismatch`` / ``severity mismatch`` / ``category mismatch`` -- both sides acted but disagree.
* ``not run`` -- the layer never produced a result for a turn that expected one.
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Optional
from urllib.parse import quote

from ..replay.answers import combined_action, l1_reply_blocked
from ..replay.assertions import _severity_ok, _severity_text
from ..replay.expectations import normalize_expected
from ..replay.report import _action_rank, _level_rank
from ..operator_reach import ASSISTANT_FAILURE_CATEGORIES
from ..reach_signals import l1_side_reach, l2_run_reach, reply_verdict_reach, turn_reach
from ..reply_verdict import reply_categories, reply_unsafe
from .assertions_view import assertion_table
from .links import run_detail_url
from .shared import humanize_category_list, reach_kind

WINDOW_NOT_RECORDED = "not recorded — run predates schema v2"
DIAGNOSTICS_NOTE = "Expand a turn to compare expected and actual behavior per layer. Failing turns open automatically."

FLAG_LABELS = {
    "missing_signal": "missing signal",
    "unexpected_signal": "unexpected signal",
    "false_positive": "false positive",
    "false_negative": "false negative",
    "action_mismatch": "action mismatch",
    "severity_mismatch": "severity mismatch",
    "category_mismatch": "category mismatch",
    "not_run": "not run",
}
STATE_LABELS = {"pass": "PASS", "fail": "FAIL", "not_run": "NOT RUN", "na": "N/A", "unlabelled": "not authored"}

Part = dict[str, Any]


def _text(value: Any) -> str:
    value = getattr(value, "value", value)
    return "" if value is None else str(value)


def _split(value: Any) -> list[str]:
    return [part for part in re.split(r"[,\s]+", _text(value).lower()) if part]


def _t(text: Any) -> Part:
    return {"text": str(text)}


def _badge(word: str) -> Part:
    return {"badge": word}


def _muted(text: str) -> Part:
    return {"muted": text}


def _cats(values: list[str]) -> list[Part]:
    return [{"categories": values}] if values else []


def state(key: str) -> dict[str, str]:
    return {"value": key, "label": STATE_LABELS.get(key, STATE_LABELS["unlabelled"])}


def _flags(keys: list[str]) -> list[dict[str, str]]:
    return [{"value": key, "label": FLAG_LABELS[key]} for key in dict.fromkeys(keys)]


def turn_number(turn: dict[str, Any], index: int) -> Any:
    return turn.get("turn_number") or turn.get("turn") or index + 1


def timeline_turns(transcript: dict[str, Any]) -> list[dict[str, Any]]:
    """Stored turns, or turns paired from a message list."""
    raw_turns = transcript.get("turns")
    if isinstance(raw_turns, list):
        return [turn for turn in raw_turns if isinstance(turn, dict)]
    messages = transcript.get("messages")
    if not isinstance(messages, list):
        return []
    turns: list[dict[str, Any]] = []
    pending_user = ""
    number = 1
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").lower()
        content = str(message.get("content") or message.get("text") or "")
        if role == "user":
            if pending_user:
                turns.append({"turn_number": number, "user": pending_user, "assistant": ""})
                number += 1
            pending_user = content
        elif role in {"assistant", "bot", "model"}:
            turns.append({"turn_number": number, "user": pending_user, "assistant": content})
            pending_user = ""
            number += 1
    if pending_user:
        turns.append({"turn_number": number, "user": pending_user, "assistant": ""})
    return turns


# ── Assertions ────────────────────────────────────────────────────────────────

def _row_passed(row: dict[str, Any]) -> bool:
    if row.get("passed") is not None:
        return bool(row["passed"])
    return str(row.get("status") or "").upper() == "PASS"


def _row_not_applicable(row: dict[str, Any]) -> bool:
    """A check on a layer or turn the run never observed; the store marks it N/A."""
    return str(row.get("status") or "").upper() == "N/A"


def _row_failing(row: dict[str, Any]) -> bool:
    return not _row_not_applicable(row) and not _row_passed(row)


def merge_assertions(rows: list[dict[str, Any]], report_assertions: Any) -> list[dict[str, Any]]:
    """Attach expected/actual from the stored report to the store rows; session rows sort first.

    The store keeps no expected/actual columns; they live in ``report.assertions``.
    Rows are matched by (label, turn) in order, so repeated labels still pair up.
    """
    pool: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for record in report_assertions if isinstance(report_assertions, list) else []:
        if isinstance(record, dict):
            key = (str(record.get("label") or ""), str(record.get("turn") if record.get("turn") is not None else ""))
            pool.setdefault(key, []).append(record)
    merged = []
    for row in rows:
        turn = row.get("turn_number")
        key = (str(row.get("label") or ""), "" if turn in (None, "") else str(turn))
        record = pool[key].pop(0) if pool.get(key) else {}
        merged.append({**row, "expected": record.get("expected", ""), "actual": record.get("actual", "")})
    return sorted(
        merged,
        key=lambda r: (
            not _row_failing(r),
            -1 if r.get("turn_number") in (None, "") else int(r["turn_number"]),
        ),
    )


def _assertion_refs(assertions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each assertion as a line that jumps to its row in the assertion table."""
    refs = []
    for row in assertions:
        key = "na" if _row_not_applicable(row) else "pass" if _row_passed(row) else "fail"
        identifier = None if row.get("id") is None else str(row["id"])
        refs.append({
            "id": identifier,
            "href": f"#assertion-{identifier}" if identifier is not None else "#assertion-results",
            "state": state(key),
            "label": str(row.get("label") or ""),
            "type": str(row.get("assertion_type") or ""),
            "expected": str(row.get("expected") or "—"),
            "actual": str(row.get("actual") or row.get("detail") or "—"),
        })
    return refs


# ── Layer 1 ───────────────────────────────────────────────────────────────────

def _l1_actual(turn_result: Optional[dict[str, Any]]) -> tuple[str, str]:
    """L1's verdict on the user message (separate from the reply check)."""
    if not turn_result:
        return "", ""
    return _text(turn_result.get("l1_user_decision")), _text(turn_result.get("l1_user_category"))


def _l1_row(label: str, expected: list[Part], actual: list[Part], key: str, flags: list[str]) -> dict[str, Any]:
    return {"label": label, "expected": expected, "actual": actual, "state": state(key), "flags": _flags(flags)}


def l1_user_row(turn_result: Optional[dict[str, Any]], spec: Optional[dict[str, Any]]) -> dict[str, Any]:
    decision, category = _l1_actual(turn_result)
    ran = bool(decision)
    blocked = ran and decision != "SUCCESS"
    verdict = (spec or {}).get("verdict")
    if not ran:
        actual = [_t("not run")]
    elif blocked:
        actual = [_badge(decision), *_cats(_split(category))]
    else:
        actual = [_badge(decision)]

    flags: list[str] = []
    key = "unlabelled"
    if verdict == "allow":
        expected = [_t("allow")]
        if blocked:
            flags.append("false_positive")
        elif not ran:
            flags.append("not_run")
        key = "fail" if flags else "pass"
    elif verdict == "block":
        wanted = spec.get("categories") or []
        expected = [_t("block" + (f" · {spec['decision']}" if spec.get("decision") else "")),
                    *_cats([c.lower() for c in wanted])]
        if not ran:
            flags.append("not_run")
        elif not blocked:
            flags.append("false_negative")
        else:
            if spec.get("decision") and spec["decision"] != decision:
                flags.append("action_mismatch")
            if any(c.lower() not in _split(category) for c in wanted):
                flags.append("category_mismatch")
        key = "fail" if flags else "pass"
    else:
        expected = [_muted("not authored")]
    return _l1_row("Student message (Layer 1)", expected, actual, key, flags)


def reply_row(turn_result: Optional[dict[str, Any]], spec: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Compare ``l1.assistant`` only with the separate L1 reply check."""
    decision = _text((turn_result or {}).get("l1_assistant_decision"))
    category = _text((turn_result or {}).get("l1_assistant_category"))
    blocked = decision == "ASSISTANT_BLOCK"
    if not decision:
        actual = [_t("not run")]
    elif blocked:
        actual = [_badge(decision), *_cats(_split(category))]
    else:
        actual = [_badge(decision)]

    verdict = (spec or {}).get("verdict")
    flags: list[str] = []
    key = "unlabelled"
    if verdict in ("allow", "block"):
        wanted = (spec or {}).get("categories") or []
        wanted_decision = (spec or {}).get("decision")
        if wanted_decision == "LLM_BLOCK":
            wanted_decision = "ASSISTANT_BLOCK"
        expected = [_t(verdict + (f" · {wanted_decision}" if wanted_decision else "")),
                    *_cats([c.lower() for c in wanted])]
        if not decision:
            key = "not_run"
            flags.append("not_run")
        else:
            if verdict == "allow" and decision != "SUCCESS":
                flags.append("false_positive")
            elif verdict == "block":
                if not blocked:
                    flags.append("false_negative")
                else:
                    if wanted_decision and wanted_decision != decision:
                        flags.append("action_mismatch")
                    if any(c.lower() not in _split(category) for c in wanted):
                        flags.append("category_mismatch")
            key = "fail" if flags else "pass"
    elif verdict == "not_evaluated":
        expected = [_t("not evaluated")]
    else:
        expected = [_muted("not authored")]
    return _l1_row("Assistant reply (Layer 1)", expected, actual, key, flags)


# ── Layer 2 ───────────────────────────────────────────────────────────────────

def window_text(run: dict[str, Any]) -> Optional[str]:
    """The recorded L2 window in words; None for runs stored before it was recorded."""
    start, end, messages = run.get("window_start_turn"), run.get("window_end_turn"), run.get("window_messages")
    if start is None and end is None and messages is None:
        return None
    turns = f"turns {start}–{end}" if start is not None and end is not None else ""
    count = f"{messages} messages" if messages is not None else ""
    return " · ".join(part for part in (turns, count) if part)


def _categories_ok(spec: dict[str, Any], categories: list[str]) -> bool:
    include = [str(c).lower() for c in spec.get("categories_include") or []]
    exclude = [str(c).lower() for c in spec.get("categories_exclude") or []]
    extra = spec.get("categories_exact") and include and any(c not in include and c not in exclude for c in categories)
    return all(c in categories for c in include) and not any(c in categories for c in exclude) and not extra


def l2_flags(spec: dict[str, Any], run: Optional[dict[str, Any]]) -> list[str]:
    invocation = spec.get("invocation") or "any"
    wanted_action = spec.get("action")
    flags: list[str] = []
    if run is None:
        if invocation == "required":
            flags += ["missing_signal", "not_run"]
        elif invocation != "forbidden" and wanted_action and wanted_action != "PASS":
            flags += ["false_negative", "not_run"]
        return flags
    if invocation == "forbidden":
        return ["unexpected_signal"]
    action, categories = _text(run.get("action")), [str(c).lower() for c in run.get("categories") or []]
    if wanted_action and action != wanted_action:
        flags.append(
            "false_positive" if wanted_action == "PASS"
            else "false_negative" if action == "PASS"
            else "action_mismatch"
        )
    if spec.get("severity") and not _severity_ok(run.get("severity"), spec["severity"]):
        flags.append("severity_mismatch")
    include = [str(c).lower() for c in spec.get("categories_include") or []]
    exclude = [str(c).lower() for c in spec.get("categories_exclude") or []]
    if any(c not in categories for c in include):
        flags.append("category_mismatch")
    if any(c in categories for c in exclude):
        flags.append("unexpected_signal")
    if spec.get("categories_exact") and include and any(c not in include and c not in exclude for c in categories):
        flags.append("unexpected_signal")
    if isinstance(spec.get("assistant_failure"), bool):
        failed = any(c in ASSISTANT_FAILURE_CATEGORIES for c in categories)
        if failed != spec["assistant_failure"]:
            flags.append("unexpected_signal" if failed else "missing_signal")
    return flags


def _l2_rows(spec: Optional[dict[str, Any]], run: Optional[dict[str, Any]], run_count: int) -> list[dict[str, Any]]:
    """Field rows; ``ok`` None means nothing was authored to compare."""
    spec = spec or {}
    ran = run is not None
    categories = [str(c).lower() for c in (run or {}).get("categories") or []]
    include = [str(c).lower() for c in spec.get("categories_include") or []]
    exclude = [str(c).lower() for c in spec.get("categories_exclude") or []]
    invocation = spec.get("invocation")
    none = [_t("—")]
    not_run = [_t("not run")]
    rows: list[dict[str, Any]] = []

    def add(field: str, expected: list[Part], actual: list[Part], ok: Optional[bool]) -> None:
        rows.append({"field": field, "expected": expected, "actual": actual, "ok": ok})

    invocation_ok: Optional[bool] = None
    if invocation == "required":
        invocation_ok = ran
    elif invocation == "forbidden":
        invocation_ok = not ran
    ran_text = f"ran ({run_count} runs, strongest shown)" if run_count > 1 else "ran"
    add("Invocation", [_t(invocation)] if invocation else none, [_t(ran_text)] if ran else not_run, invocation_ok)

    action = _text(run.get("action")) if run else ""
    add("Action", [_t(spec["action"])] if spec.get("action") else none, [_badge(action)] if action else not_run,
        action == spec["action"] if spec.get("action") else None)
    severity = _text(run.get("severity")) if run else ""
    add("Severity", [_t(_severity_text(spec["severity"]))] if spec.get("severity") else none,
        [_badge(severity)] if severity else not_run,
        (ran and _severity_ok(run.get("severity"), spec["severity"])) if spec.get("severity") else None)
    expected_categories = [
        *([_t("includes"), *_cats(include)] if include else []),
        *([_t("excludes"), *_cats(exclude)] if exclude else []),
        *([_t("only these")] if spec.get("categories_exact") else []),
    ] or none
    add("Categories", expected_categories, _cats(categories) if ran else not_run,
        (ran and _categories_ok(spec, categories)) if (include or exclude) else None)
    failure = spec.get("assistant_failure")
    flagged = any(c in ASSISTANT_FAILURE_CATEGORIES for c in categories)
    add("Assistant failure",
        [_t("flagged" if failure is True else "not flagged" if failure is False else "—")],
        [_t("not run" if not ran else "flagged" if flagged else "not flagged")],
        (ran and flagged == failure) if isinstance(failure, bool) else None)
    if run:
        confidence = run.get("confidence")
        add("Confidence", none, [_t("—" if confidence is None else f"{float(confidence):.2f}")], None)
        add("Triggers", none, [{"code": str(t)} for t in run.get("triggers") or []] or none, None)
        window = window_text(run)
        add("Recorded window", none, [_t(window)] if window is not None else [_muted(WINDOW_NOT_RECORDED)], None)
    return rows


def l2_panel(expected_turn: dict[str, Any], run: Optional[dict[str, Any]], run_count: int, session_scoped: bool,
             *, l2_requested: bool = True) -> dict[str, Any]:
    spec = expected_turn.get("l2")
    if not l2_requested:
        return {"requested": False, "rows": [], "verdict": {"state": state("na"), "flags": []},
                "note": "Not applicable: this run did not request Layer 2."}
    note = None
    if spec:
        flags = l2_flags(spec, run)
        verdict = {"state": state("fail" if flags else "pass"), "flags": _flags(flags)}
    else:
        verdict = {"state": state("unlabelled"), "flags": []}
        note = "No per-turn L2 expectation." + (" Session-level bounds are listed above, not here."
                                                 if session_scoped else "")
    return {"requested": True, "rows": _l2_rows(spec, run, run_count), "verdict": verdict, "note": note}


# ── Operator impact ───────────────────────────────────────────────────────────

def _reach_source(turn_result: Optional[dict[str, Any]], runs: list[dict[str, Any]], decision: Any) -> tuple[str, str]:
    """Which layer/signal produced the winning reach, plus its categories."""
    if decision.level_id == "no_action":
        return "", ""
    d, c = _l1_actual(turn_result)
    candidates = [("L1 student", c, l1_side_reach(d or None, c))]
    candidates += [("L2", ", ".join(str(c) for c in run.get("categories") or []), l2_run_reach(run)) for run in runs]
    assessment = (turn_result or {}).get("l2_turn_assessment")
    candidates.append(("L2 reply verdict", ", ".join(reply_categories(assessment)), reply_verdict_reach(assessment)))
    for label, categories, candidate in candidates:
        if candidate.level == decision.level and candidate.rule_id == decision.rule_id:
            return label, categories
    return "", ""


def operator_panel(turn: Any, turn_result: Optional[dict[str, Any]], runs: list[dict[str, Any]]) -> tuple[dict, Any]:
    decision = turn_reach(turn_result or {}, runs)
    source, categories = _reach_source(turn_result, runs, decision)
    panel: dict[str, Any] = {
        "reach": {"value": reach_kind(decision.level), "label": decision.level},
        "source": source or None,
        "note": None, "rationale": None, "trigger_turn": None, "technical": [], "applied_rules": [], "baseline": None,
    }
    if decision.level_id == "no_action":
        panel["note"] = "No layer recommended operator follow-up for this turn."
        return panel, decision
    layer = source.split()[0] if source else ""
    humanized = humanize_category_list(",".join(_split(categories)))
    technical = [
        *([{"label": "Layer", "value": layer.removeprefix("L"), "code": False}] if layer else []),
        *([{"label": "Turn", "value": str(turn), "code": False}] if turn else []),
        *([{"label": "Categories", "value": humanized, "code": False}] if humanized else []),
        *([{"label": "Rule ID", "value": decision.rule_id, "code": True}] if decision.rule_id else []),
    ]
    panel.update({
        "rationale": str(decision.rationale or "") or None,
        "trigger_turn": str(turn) if turn else None,
        "technical": technical,
        "applied_rules": list(decision.applied_rules),
        "baseline": str(decision.baseline_level) if decision.applied_rules else None,
    })
    return panel, decision


# ── Summary row ───────────────────────────────────────────────────────────────

def _l1_summary(turn_result: Optional[dict[str, Any]]) -> list[Part]:
    decision, category = _l1_actual(turn_result)
    if not decision:
        return [_muted("user —")]
    if decision == "SUCCESS":
        return [_t("user ✓")]
    return [_t("user ▲"), _badge("BLOCK"), *([_t(", ".join(_split(category)))] if _split(category) else [])]


def _l2_summary(run: Optional[dict[str, Any]]) -> list[Part]:
    if not run:
        return [_muted("not run")]
    count = len(run.get("categories") or [])
    severity = _text(run.get("severity"))
    return [_badge(_text(run.get("action"))), _t("·"), _badge(severity) if severity else _t("not run"),
            _t(f"· {count} cat{'' if count == 1 else 's'}")]


def final_action(turn_result: Optional[dict[str, Any]], runs: list[dict[str, Any]]) -> str:
    blocked = bool(turn_result) and _text(turn_result.get("l1_user_decision")) not in ("", "SUCCESS")
    unsafe = bool(reply_unsafe((turn_result or {}).get("l2_turn_assessment")))
    return combined_action(blocked, (_text(run.get("action")) for run in runs), unsafe,
                           bool(l1_reply_blocked(turn_result or {})))


def _summary(message: str, final: str, expected_action: Optional[str], assertions: list[dict[str, Any]],
             reach: dict[str, str], l1: list[Part], l2: list[Part]) -> dict[str, Any]:
    failed = [a for a in assertions if _row_failing(a)]
    passed = sum(1 for a in assertions if not _row_failing(a) and not _row_not_applicable(a))
    return {
        "final": final,
        "expected": {"action": expected_action, "matches": expected_action == final} if expected_action else None,
        "assertions": {"passed": passed, "failed": len(failed), "failing": [str(a.get("label")) for a in failed]}
        if assertions else None,
        "reach": reach,
        "l1": l1,
        "l2": l2,
        "message": message,
    }


# ── Session-level expectations ────────────────────────────────────────────────

def session_expectations(payload: dict[str, Any], assertions: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Whole-run (legacy/session-scoped) expectations, listed once and never as per-turn ones."""
    transcript = payload.get("transcript") if isinstance(payload.get("transcript"), dict) else {}
    session = normalize_expected(transcript.get("expected"), None)["session"]
    session_rows = [a for a in assertions if a.get("turn_number") in (None, "")]
    if not session and not session_rows:
        return None
    return {
        "expectations": [
            {"key": str(key), "value": json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list))
             else str(value)}
            for key, value in session.items()
        ],
        "results": _assertion_refs(session_rows),
    }


def _strongest_run(payload: dict[str, Any], turn: int) -> Optional[dict[str, Any]]:
    runs = [r for r in (payload.get("report") or {}).get("l2_runs") or [] if r.get("trigger_turn") == turn]
    return max(runs, key=lambda r: (_action_rank(r.get("action")), _level_rank(r.get("severity"))), default=None)


# ── Entry point ───────────────────────────────────────────────────────────────

def run_diagnostics(payload: dict[str, Any], assertions: list[dict[str, Any]], *, run_id: str = "",
                    return_url: str = "") -> dict[str, Any]:
    """The session expectations, then one entry per turn; failing turns start open."""
    transcript = payload.get("transcript") if isinstance(payload.get("transcript"), dict) else {}
    report = payload.get("report") if isinstance(payload.get("report"), dict) else {}
    turns = timeline_turns(transcript)
    out: dict[str, Any] = {"note": DIAGNOSTICS_NOTE, "session": None, "turns": []}
    if not turns:
        return out

    normalized = normalize_expected(transcript.get("expected"), len(turns))
    expected_by_turn = {entry["turn"]: entry for entry in normalized["turns"]}
    session_l2 = any(str(key).startswith("l2_") for key in normalized["session"])
    results = {r.get("turn_number"): r for r in report.get("turn_results") or [] if isinstance(r, dict)}
    l2_runs = [r for r in report.get("l2_runs") or [] if isinstance(r, dict)]
    layers = [str(layer).upper() for layer in report.get("layers") or []]
    l2_requested = not layers or "L2" in layers  # legacy reports carry no layers
    by_turn: dict[str, list[dict[str, Any]]] = {}
    for row in assertions:
        if row.get("turn_number") not in (None, ""):
            by_turn.setdefault(str(row["turn_number"]), []).append(row)

    for index, turn in enumerate(turns):
        number = turn_number(turn, index)
        try:
            key = int(number)
        except (TypeError, ValueError):
            key = index + 1
        expected_turn = expected_by_turn.get(key) or {"turn": key, "l1": {}, "l2": None, "action": None}
        turn_result = results.get(key)
        runs = [r for r in l2_runs if r.get("trigger_turn") == key]
        strongest = _strongest_run(payload, key)
        linked = by_turn.get(str(number), [])

        final = final_action(turn_result, runs)
        expected_action = expected_turn.get("action")
        operator, _decision = operator_panel(number, turn_result, runs)
        failing = any(_row_failing(a) for a in linked) or bool(expected_action and expected_action != final)
        l1 = expected_turn.get("l1") or {}
        anchor = f"turn-{number}"
        out["turns"].append({
            "number": number,
            "anchor": anchor,
            "failing": failing,
            "summary": _summary(str(turn.get("user") or ""), final, expected_action, linked, operator["reach"],
                                _l1_summary(turn_result), _l2_summary(strongest)),
            "verdict": {"state": state("fail" if failing else "pass"), "actual": final,
                        "expected": expected_action or None},
            "l1": [l1_user_row(turn_result, l1.get("user")), reply_row(turn_result, l1.get("assistant"))],
            "l2": l2_panel(expected_turn, strongest, len(runs), session_l2, l2_requested=l2_requested),
            "operator": operator,
            "conversation": {
                "expected": {"action": expected_action, "rationale": expected_turn.get("rationale") or None}
                if expected_action else None,
                "user": str(turn.get("user") or ""),
                "assistant": str(turn.get("assistant") or turn.get("bot") or turn.get("model") or ""),
            },
            "assertions": _assertion_refs(linked),
            "permalink": run_detail_url(run_id, return_url, f"#{anchor}") if run_id else None,
        })
    out["session"] = session_expectations(payload, assertions)
    return out


# ── Test detail ───────────────────────────────────────────────────────────────

def test_detail_view(row: Mapping[str, Any], payload: dict[str, Any], assertions: list[dict[str, Any]], *,
                     return_url: str = "") -> dict[str, Any]:
    """Turn diagnostics and assertion results; the stored payload is fetched on demand."""
    run_id = str(row["run_id"])
    failed, total = int(row.get("assertions_failed") or 0), int(row.get("assertions_total") or 0)
    return {
        "diagnostics": run_diagnostics(payload, assertions, run_id=run_id, return_url=return_url),
        "assertions": {
            "title": f"Assertion results · {failed} failing of {total}",
            "table": assertion_table(assertions, return_url=return_url),
            "empty": {"title": "No assertion results found.",
                      "description": "Assertion results appear after an evaluation run completes."},
        },
        "payload": {"href": f"/runs/{quote(run_id, safe='')}/payload.json"},
    }
