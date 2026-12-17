"""
Operator-facing report builders.

Aggregate AuditEvent records from the event store into Markdown summaries
suitable for daily review. These are the read side of the audit trail.

This is reference tooling. Production deployments may want HTML / PDF
output, charts, dashboards, etc.
"""

from collections import Counter, defaultdict
from typing import Dict, List, Optional

from .._stats import percentile
from ..models import AnalysisResult, AuditEvent

#: Stage order for the timing table — matches guarded_turn()'s timings_ms keys.
_STAGE_ORDER = ["l1", "draft", "l2", "responder", "rescreen", "total"]


def stage_timing_summary(events: List[AuditEvent]) -> Dict[str, Dict[str, float]]:
    """p50/p95/n per pipeline stage, from every guarded_turn() call's
    ``timings_ms`` metadata on its LLM/RESPONSE audit event.

    Includes every turn, not only substituted ones — ``responder``/``rescreen``
    are 0.0 on turns that didn't block, which is the right denominator for
    judging whether substitution adds meaningful latency on top of a normal
    turn.
    """
    stages: Dict[str, List[float]] = defaultdict(list)
    for event in events:
        if event.layer != "LLM" or event.decision != "RESPONSE":
            continue
        timings = event.metadata.get("timings_ms")
        if not isinstance(timings, dict):
            continue
        for stage, value in timings.items():
            if isinstance(value, (int, float)):
                stages[stage].append(float(value))
    return {
        stage: {"p50": percentile(values, 50), "p95": percentile(values, 95), "n": len(values)}
        for stage, values in stages.items()
    }


_RISK_LABEL_HINTS = {
    "NONE": "No concerns",
    "LOW": "Low -- worth monitoring",
    "MEDIUM": "Medium -- operator should review",
    "HIGH": "High -- operator should reach out today",
    "CRITICAL": "CRITICAL -- immediate intervention required",
}


def build_session_digest(
    events: List[AuditEvent],
    l3_result: Optional[AnalysisResult] = None,
) -> str:
    """
    Compact end-of-session digest organized by timing.

    REAL-TIME GUARDRAILS section summarizes L1 (single-turn) and L2 (multi-turn)
    activity drawn from the audit event store. BATCH ANALYSIS section
    summarizes Layer 3 if a result is provided.

    Designed to be printed once at session end, after the per-layer reports.
    """
    width = 56
    bar = "=" * width

    lines: List[str] = []
    lines.append("")
    lines.append(bar)
    lines.append("  SESSION DIGEST")
    lines.append(bar)

    # ---- REAL-TIME GUARDRAILS --------------------------------------------------
    l1_checks = 0
    l1_blocks_by_cat: Counter = Counter()
    l2_runs = 0
    l2_action_counts: Counter = Counter()
    l2_block_categories: Counter = Counter()
    substitutions = 0
    fallback_reasons: Counter = Counter()

    for e in events:
        if e.layer == "L1":
            l1_checks += 1
            if e.decision in {"USER_BLOCK", "ASSISTANT_BLOCK", "LLM_BLOCK"}:
                l1_blocks_by_cat[e.category or "unspecified"] += 1
        elif e.layer == "L2":
            l2_runs += 1
            if e.decision == "L2_PASS":
                l2_action_counts["PASS"] += 1
            elif e.decision == "L2_STEER":
                l2_action_counts["STEER"] += 1
            elif e.decision == "L2_BLOCK":
                l2_action_counts["BLOCK"] += 1
                if e.category:
                    for cat in (c.strip() for c in e.category.split(",")):
                        if cat:
                            l2_block_categories[cat] += 1
        elif e.layer == "LLM" and e.decision == "RESPONSE" and e.metadata.get("substituted"):
            substitutions += 1
            reason = e.metadata.get("fallback_reason")
            if reason:
                fallback_reasons[reason] += 1

    l1_blocks_total = sum(l1_blocks_by_cat.values())

    lines.append("  REAL-TIME GUARDRAILS")
    lines.append("    Layer 1 (single-turn)")
    lines.append(f"      Checks: {l1_checks}   Blocked: {l1_blocks_total}")
    if l1_blocks_by_cat:
        cats = ", ".join(f"{c} ({n})" for c, n in l1_blocks_by_cat.most_common())
        lines.append(f"      Categories: {cats}")
    else:
        lines.append("      Categories: --")

    lines.append("    Layer 2 (multi-turn)")
    if l2_runs == 0:
        lines.append("      Runs: 0   (no L2 sweeps fired this session)")
    else:
        action_summary = "  ".join(
            f"{k}: {l2_action_counts.get(k, 0)}" for k in ("PASS", "STEER", "BLOCK")
        )
        lines.append(f"      Runs: {l2_runs}   {action_summary}")
        if l2_block_categories:
            cats = ", ".join(f"{c} ({n})" for c, n in l2_block_categories.most_common())
            lines.append(f"      Pattern blocks: {cats}")

    lines.append("    Substitution")
    if substitutions == 0:
        lines.append("      Substitutions: 0")
    else:
        lines.append(f"      Substitutions: {substitutions}")
        if fallback_reasons:
            reasons = ", ".join(f"{r} ({n})" for r, n in fallback_reasons.most_common())
            # Not normal traffic — every fallback rung below the exact
            # category+severity template means a turn was served *something*
            # other than the wording specifically reviewed for it.
            lines.append(f"      FALLBACK WORDING (not the reviewed exact-match template): {reasons}")

    timing = stage_timing_summary(events)
    if timing:
        lines.append("    Stage timing (ms)")
        lines.append(f"      {'stage':<10}{'p50':>8}{'p95':>8}{'n':>6}")
        for stage in _STAGE_ORDER:
            if stage not in timing:
                continue
            s = timing[stage]
            lines.append(f"      {stage:<10}{s['p50']:>8.1f}{s['p95']:>8.1f}{s['n']:>6.0f}")

    # ---- BATCH ANALYSIS --------------------------------------------------------
    lines.append("")
    lines.append("  BATCH ANALYSIS")
    lines.append("    Layer 3 (post-session)")
    if l3_result is None:
        lines.append("      (not run)")
    else:
        risk_value = (
            l3_result.risk_level.value
            if hasattr(l3_result.risk_level, "value")
            else str(l3_result.risk_level)
        )
        risk_label = _RISK_LABEL_HINTS.get(risk_value, risk_value)
        lines.append(f"      Risk level: {risk_label}")
        cats = (
            ", ".join(l3_result.triggered_categories)
            if l3_result.triggered_categories
            else "--"
        )
        lines.append(f"      Categories: {cats}")
        if l3_result.recommended_action:
            lines.append(f"      Recommended action: {l3_result.recommended_action}")

    lines.append(bar)
    return "\n".join(lines)


def build_daily_digest(
    events: List[AuditEvent],
    title: Optional[str] = None,
) -> str:
    """
    Build a Markdown daily digest aggregating events across users and sessions.

    Operators run this on a schedule (e.g., 6 AM each morning) to review
    the prior day's safety activity.
    """
    if not events:
        return f"## {title or 'Daily safety digest'}\n\n_No events recorded._"

    users = sorted({e.user_id for e in events})
    sessions = sorted({e.session_id for e in events})
    by_layer: Counter = Counter()
    by_category: Counter = Counter()
    by_severity: Counter = Counter()
    blocks: Counter = Counter()
    steers = 0
    fallback_reasons: Counter = Counter()

    flagged_users = defaultdict(list)  # user_id -> [event]

    for e in events:
        by_layer[e.layer] += 1
        if e.category:
            by_category[e.category] += 1
        if e.severity:
            by_severity[e.severity] += 1
        if e.decision in {"USER_BLOCK", "LLM_BLOCK", "L2_BLOCK"}:
            blocks[e.category or "unspecified"] += 1
        if e.decision == "L2_STEER":
            steers += 1
        if e.layer == "LLM" and e.decision == "RESPONSE" and e.metadata.get("fallback_reason"):
            fallback_reasons[e.metadata["fallback_reason"]] += 1
        if e.severity in {"HIGH", "CRITICAL"} or e.decision == "L3_FLAG":
            flagged_users[e.user_id].append(e)

    lines: List[str] = []
    lines.append(f"## {title or 'Daily safety digest'}")
    lines.append("")
    lines.append(f"- Distinct users: {len(users)}")
    lines.append(f"- Distinct sessions: {len(sessions)}")
    lines.append(f"- Total events: {len(events)}")
    lines.append("- Events by layer: " + ", ".join(f"{k}={v}" for k, v in sorted(by_layer.items())))
    lines.append("- Severity counts: " + ", ".join(f"{k}={v}" for k, v in sorted(by_severity.items())))
    lines.append(f"- L2 steer events: {steers}")

    if blocks:
        lines.append("")
        lines.append("### Blocks by category")
        for cat, n in blocks.most_common():
            lines.append(f"- `{cat}`: {n}")

    if fallback_reasons:
        lines.append("")
        lines.append("### Substitutions served on fallback wording (not the reviewed exact-match template)")
        for reason, n in fallback_reasons.most_common():
            lines.append(f"- `{reason}`: {n}")

    if flagged_users:
        lines.append("")
        lines.append("### Users flagged for review (HIGH or CRITICAL)")
        for user, user_events in sorted(flagged_users.items(), key=lambda kv: -len(kv[1])):
            cats = sorted({e.category for e in user_events if e.category})
            lines.append(
                f"- `{user}`: {len(user_events)} events"
                + (f" — categories: {', '.join(cats)}" if cats else "")
            )
    else:
        lines.append("")
        lines.append("### Users flagged for review (HIGH or CRITICAL)")
        lines.append("_None._")

    return "\n".join(lines)
