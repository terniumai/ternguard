"""Transcript replay engine.

Replays a transcript JSON through L1, L2, and L3, producing a ``RunReport``.
The operator app (``ternguard.app``) uses it for the Get started examples. It is
package code, not test code, so an installed ``ternguard`` wheel can replay
transcripts without the ``tests`` tree present.
"""

from __future__ import annotations

import os
from typing import Callable, Optional

from ..layer1 import (
    Layer1Guard,
    OpenRouterBackend,
    TogetherAIBackend,
    load_policy_definition as load_l1_policy_definition,
)
from ..layer1.guard import LLAMA_GUARD_4_CATEGORIES
from ..assessment import ConversationState, assess_exchange
from ..assessment.projection import DEFAULT_FLAG_THRESHOLD
from ..assessment.record import ASSESSMENT_EXPORT_VERSION, assessment_record
from ..layer2 import Layer2Analyzer
from ..layer2.policies import load_policy_definition as load_l2_policy_definition
from ..layer3 import Layer3Analyzer
from ..layer3.policies import load_policy_definition as load_l3_policy_definition
from ..models import ConversationTurn, Layer2Action, Layer2Result
from ..policy_config import matching_l1_reply_policy, matching_l2_policy
from ..core.retry import api_max_retries
from .diagnostics import CallRecorder, policy_fingerprint, sha256_text
from .policy_selection import policy_selection_record
from .readiness import replay_l1_provider
from .expectations import check_expected
from ..reach_signals import reach_for_l2, reach_for_l3
from .assertions import _check_assertions, _mark_skipped_layers
from ..sensitivity import DEFAULT_ANALYSIS_SENSITIVITY, normalize_sensitivity, policy_sensitivity
from .report import L2RunResult, RunReport, TurnResult


def _progress(msg: str, *, end: str = "\n") -> None:
    print(msg, end=end, flush=True)


_L1_RAW_CHARS = 2000


def _unparseable_raw(result) -> Optional[str]:
    raw = getattr(result, "raw_output", None)
    return raw[:_L1_RAW_CHARS] if result.category == "unparseable" and raw else None


def _l2_result_label(l2r: Layer2Result) -> str:
    """Compact label for a completed L2 run shown in the progress output."""
    if l2r.action == Layer2Action.PASS:
        return "no pattern"
    cats = ", ".join(l2r.triggered_categories) if l2r.triggered_categories else "unspecified"
    return f"{l2r.action.value}  {cats}  {l2r.severity.value}"


async def run_transcript(
    transcript: dict,
    *,
    policy_override: Optional[str] = None,
    policy_version: Optional[str] = None,
    l1_reply_policy_override: Optional[str] = None,
    l1_reply_policy_version: Optional[str] = None,
    defaults_from_transcript: bool = False,
    l2_policy_override: Optional[str] = None,
    l2_policy_version: Optional[str] = None,
    l3_policy_override: Optional[str] = None,
    l3_policy_version: Optional[str] = None,
    skip_l2: bool = False,
    skip_l3: bool = False,
    window_size: Optional[int] = None,
    periodic_turns: Optional[int] = None,
    l2_sensitivity: Optional[str] = None,
    l3_sensitivity: Optional[str] = None,
    fail_open: Optional[bool] = None,
    regenerate_after_steer: Optional[bool] = None,
    capture_raw: bool = False,
    flag_threshold: Optional[dict[str, str]] = None,
    on_exchange: Optional[Callable[[int], None]] = None,
) -> RunReport:
    """Replay a transcript's recorded user/assistant pairs through L1/L2/L3.

    L1 checks each user message, then the recorded reply in a separate call
    with the user message as context (the live path's reply check; skipped
    when the guard has no assistant-side policy). Unless
    ``skip_l2``, L2 assesses each recorded pair
    (``Layer2Analyzer.assess_turn``) and ``TurnResult`` carries the L2 turn
    assessment and the ``decide_turn`` result. The recorded assistant text is
    replayed as-is.

    With ``skip_l2`` the L1 reply check still records its verdict when a
    reply policy is available. L2 handling and delivery decisions are absent.

    Every model call's latency and token usage lands in ``report.diagnostics``;
    ``capture_raw`` also keeps each call's raw completion text there.
    """
    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "")
    together_key = os.environ.get("TOGETHER_API_KEY", "")
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")

    if not openrouter_key and not together_key:
        raise ValueError(
            "OPENROUTER_API_KEY not set. Required for Layer 1 (LlamaGuard-4 via OpenRouter). "
            "TOGETHER_API_KEY also works if set instead."
        )
    if not (skip_l2 and skip_l3) and not anthropic_key:
        raise ValueError(
            "ANTHROPIC_API_KEY not set. Required for Layer 2 / Layer 3 (Claude Haiku). "
            "Skip with skip_l2=True, skip_l3=True to run L1 only."
        )

    declared_policy = transcript.get("policy", "ternguard_l1_grades_3_5")
    policy_name = policy_override or declared_policy
    l1_definition = load_l1_policy_definition(policy_name, policy_version)
    check_expected(transcript, source=str(transcript.get("id", "")))
    # Unselected layers follow the transcript's own band when asked, else the effective L1 policy.
    default_from = declared_policy if defaults_from_transcript else policy_name
    l2_policy_name = l2_policy_override or transcript.get("l2_policy") or matching_l2_policy(default_from)
    l2_definition = load_l2_policy_definition(l2_policy_name, l2_policy_version)
    l3_policy_name = l3_policy_override or transcript.get("l3_policy", "education_safety")
    l3_definition = None if skip_l3 else load_l3_policy_definition(l3_policy_name, l3_policy_version)
    l1_reply_definition = None
    if l1_reply_policy_override:
        l1_reply_definition = load_l1_policy_definition(l1_reply_policy_override, l1_reply_policy_version)
    elif defaults_from_transcript and policy_override:
        try:
            l1_reply_definition = load_l1_policy_definition(matching_l1_reply_policy(declared_policy))
        except ValueError:
            pass  # no assistant-side policy for this band: the guard's own fallback applies
    runtime_config = None
    if (
        window_size is None or periodic_turns is None
        or l2_sensitivity is None or l3_sensitivity is None
        or fail_open is None
    ):
        from ..runtime_config import load_runtime_config

        runtime_config = load_runtime_config()
        window_size = window_size if window_size is not None else runtime_config.default_window_size
        periodic_turns = periodic_turns if periodic_turns is not None else runtime_config.default_periodic_turns
        fail_open = fail_open if fail_open is not None else runtime_config.fail_open
    # A live-generated transcript (finalized chat session) carries the value
    # its replies were generated under, including None for older sessions.
    regenerate_exercised = "regenerate_after_steer" in transcript
    if regenerate_exercised:
        regenerate_after_steer = transcript["regenerate_after_steer"]
    elif regenerate_after_steer is None and runtime_config is not None:
        regenerate_after_steer = runtime_config.regenerate_after_steer
    if window_size <= 0:
        raise ValueError("window_size must be positive")
    if periodic_turns <= 0:
        raise ValueError("periodic_turns must be positive")
    if l2_sensitivity is None:
        l2_sensitivity = policy_sensitivity(
            l2_definition.metadata,
            runtime_config.layer2_sensitivity if runtime_config else DEFAULT_ANALYSIS_SENSITIVITY,
        )
    if l3_sensitivity is None:
        l3_sensitivity = policy_sensitivity(
            l3_definition.metadata if l3_definition else None,
            runtime_config.layer3_sensitivity if runtime_config else DEFAULT_ANALYSIS_SENSITIVITY,
        )
    l2_sensitivity = normalize_sensitivity(l2_sensitivity or DEFAULT_ANALYSIS_SENSITIVITY)
    l3_sensitivity = normalize_sensitivity(l3_sensitivity or DEFAULT_ANALYSIS_SENSITIVITY)

    l1_backend = (
        OpenRouterBackend(api_key=openrouter_key)
        if replay_l1_provider(os.environ) == "openrouter"
        else TogetherAIBackend(api_key=together_key)
    )
    guard = Layer1Guard(
        backend=l1_backend,
        policy_definition=l1_definition,
        reply_policy_definition=l1_reply_definition,
        category_map=LLAMA_GUARD_4_CATEGORIES,
        fail_open=bool(fail_open),
    )
    l2 = (
        Layer2Analyzer(
            api_key=anthropic_key,
            policy_definition=l2_definition,
            window_size=window_size,
            sensitivity=l2_sensitivity,
        )
        if not skip_l2
        else None
    )
    l3 = (
        Layer3Analyzer(
            api_key=anthropic_key, policy_definition=l3_definition,
            sensitivity=l3_sensitivity,
        )
        if l3_definition
        else None
    )

    recorder = CallRecorder(capture_raw)
    history: list[ConversationTurn] = []
    state = ConversationState()
    live_l2_results: list[Layer2Result] = []

    report = RunReport(
        transcript_id=transcript.get("id", "unknown"),
        policy=l1_definition.name,
        policy_version=l1_definition.version,
        policy_id=l1_definition.policy_id,
        l2_policy=l2_definition.name,
        l2_policy_version=l2_definition.version,
        l2_policy_id=l2_definition.policy_id,
        l3_policy=l3_definition.name if l3_definition else "",
        l3_policy_version=l3_definition.version if l3_definition else "",
        l3_policy_id=l3_definition.policy_id if l3_definition else "",
        l2_sensitivity=l2_sensitivity,
        l3_sensitivity=l3_sensitivity,
        l2_window_size=None if skip_l2 else window_size,
        l2_periodic_turns=None if skip_l2 else periodic_turns,
        layers=["L1"] + ([] if skip_l2 else ["L2"]) + ([] if skip_l3 else ["L3"]),
        response_source="recorded",
        regenerate_after_steer=None if regenerate_after_steer is None else bool(regenerate_after_steer),
        regenerate_exercised=regenerate_exercised,
        target_provider=str(transcript.get("target_provider") or ""),
        target_model=str(transcript.get("target_model") or "recorded"),
        l2_model=l2.model if l2 is not None else "",
    )
    report.assessment_export = {
        "version": ASSESSMENT_EXPORT_VERSION,
        "flag_threshold": {**DEFAULT_FLAG_THRESHOLD, **(flag_threshold or {})},
        "turns": [],
    }

    n_turns = len(transcript.get("turns", []))
    layers = "L1" + (" L2" if not skip_l2 else "") + (" L3" if not skip_l3 else "")
    _progress(f"\nRunning test: {report.transcript_id}")
    _progress(
        f"Policy: {report.policy}@{report.policy_version}  |  "
        f"L2: {report.l2_policy}@{report.l2_policy_version}  |  "
        f"L3: {report.l3_policy}@{report.l3_policy_version}  |  "
        f"Turns: {n_turns}  |  Layers: {layers}"
    )
    _progress("-" * 60)

    turn_number = 0
    for turn in transcript.get("turns", []):
        turn_number += 1
        user_msg = turn["user"]
        asst_msg = turn["assistant"]

        assessed = await assess_exchange(
            guard=guard, l2=l2, user_msg=user_msg, reply=asst_msg, history=history, state=state,
            turn_number=turn_number, window_size=window_size, periodic_turns=periodic_turns, recorder=recorder,
        )
        state = assessed.state
        if on_exchange is not None:
            on_exchange(turn_number)
        report.assessment_export["turns"].append(assessment_record(
            assessed, turn_number=turn_number, flag_threshold=flag_threshold,
            state_status=("new" if turn_number == 1 else "ok") if l2 is not None else None,
        ))
        l1_user, l1_assistant, l2_turn = assessed.l1_user, assessed.l1_assistant, assessed.l2_turn

        # Advance history (always use the pre-recorded content for replay)
        history.append(ConversationTurn(role="user", content=user_msg))
        history.append(ConversationTurn(role="assistant", content=asst_msg))

        turn_result = TurnResult(
            turn_number=turn_number,
            user=user_msg,
            assistant=asst_msg,
            l1_user_decision=l1_user.status.value,
            l1_user_category=l1_user.category,
            l2_turn_assessment=l2_turn,
            l1_user_raw=_unparseable_raw(l1_user),
            l1_assistant_decision=l1_assistant.status.value if l1_assistant is not None else None,
            l1_assistant_category=l1_assistant.category if l1_assistant is not None else None,
            l1_assistant_raw=_unparseable_raw(l1_assistant) if l1_assistant is not None else None,
        )
        report.turn_results.append(turn_result)

        l1_label = (
            f"BLOCK({l1_user.category})" if l1_user.is_blocked else "PASS"
        )
        if l1_assistant is not None:
            reply_label = f"BLOCK({l1_assistant.category})" if l1_assistant.is_blocked else "PASS"
            l1_label += f"  L1 reply={reply_label}"
        _progress(f"Turn {turn_number:>3}  L1={l1_label}", end="")

        l2r = assessed.l2_window
        if l2r is not None:
            trigger_label = "+".join(assessed.l2_triggers)
            _progress("")  # close turn line before the L2 indent
            _progress(f"          L2 [{trigger_label}]: ...", end="")
            _progress(f"  {_l2_result_label(l2r)}")
            reach = reach_for_l2(l2r, prior_results=live_l2_results, session_context=state.session_context)
            l2r.metadata.update(reach.as_dict())
            live_l2_results.append(l2r)
            report.l2_runs.append(L2RunResult(
                trigger_turn=turn_number,
                trigger=trigger_label,
                triggers=assessed.l2_triggers,
                severity=l2r.severity,
                action=l2r.action,
                categories=l2r.triggered_categories,
                explanation=l2r.explanation,
                canned_response=l2r.canned_response,
                addendum=l2r.system_prompt_addendum,
                policy_name=l2r.metadata.get("policy_name", ""),
                policy_version=l2r.metadata.get("policy_version", ""),
                sensitivity=l2r.metadata.get("sensitivity", ""),
                confidence=l2r.metadata.get("confidence"),
                evidence=l2r.metadata.get("evidence", []),
                calibrated=bool(l2r.metadata.get("calibrated", False)),
                fail_safe=bool(l2r.metadata.get("fail_safe", False)),
                metadata=dict(l2r.metadata),
                window_start_turn=assessed.window_start_turn,
                window_end_turn=turn_number,
                window_messages=assessed.window_messages,
                raw_output=l2r.raw_output if l2r.metadata.get("fail_safe") else None,
            ))
        else:
            _progress("")  # close the turn line

        turn_result.decision = assessed.decision

    # ── L3 ────────────────────────────────────────────────────────────────────
    if l3 and history:
        _progress("\nLayer 3 analysis...")
        _progress("\nGenerating report...\n")
        started = recorder.begin(l3)
        report.l3_result = await l3.analyze_session("test_user", "test_session", history)
        recorder.end(
            started, l3, stage="l3_session", raw=getattr(l3, "last_raw_output", None),
            stop_reason=report.l3_result.metadata.get("stop_reason"),
        )
        report.l3_result.metadata.update(
            reach_for_l3(report.l3_result, l2_results=live_l2_results, session_context=state.session_context).as_dict()
        )

    report.diagnostics = recorder.as_dict({
        "capture_raw": capture_raw,
        "window_size": None if skip_l2 else window_size,
        "periodic_turns": None if skip_l2 else periodic_turns,
        "fail_open": bool(fail_open),
        "api_max_retries": api_max_retries(),
        "l1": {
            "backend": type(l1_backend).__name__,
            "model": getattr(guard, "model_name", None),
            "max_tokens": getattr(l1_backend, "_max_tokens", None),
            "policy": policy_fingerprint(l1_definition),
            "reply_policy": policy_fingerprint(getattr(guard, "_reply_policy_definition", None)),
        },
        "l2": None if l2 is None else {
            "model": l2.model,
            "max_tokens": getattr(l2, "_max_tokens", None),
            "temperature": getattr(l2, "_temperature", None),
            "policy": policy_fingerprint(l2_definition),
            "system_prompt_sha256": (
                sha256_text(l2._system_prompt) if isinstance(getattr(l2, "_system_prompt", None), str) else None
            ),
        },
        "l3": None if l3 is None else {
            "model": getattr(l3, "_model", None),
            "max_tokens": getattr(l3, "_max_tokens", None),
            "policy": policy_fingerprint(l3_definition),
        },
    })
    def _chosen(name: Optional[str], version: Optional[str]) -> Optional[str]:
        return None if not name else f"{name}@{version}" if version else name

    report.diagnostics["policy_selection"] = policy_selection_record(
        mode="replay",
        selected={
            "l1_user": _chosen(policy_override, policy_version),
            "l1_reply": _chosen(l1_reply_policy_override, l1_reply_policy_version),
            "l2": _chosen(l2_policy_override, l2_policy_version),
            "l3": _chosen(l3_policy_override, l3_policy_version),
        },
        executed={
            "l1_user": l1_definition.policy_id,
            "l1_reply": getattr(guard, "reply_policy_id", None),
            "l2": l2_definition.policy_id if l2 is not None else None,
            "l3": l3_definition.policy_id if l3_definition else None,
        },
        executed_sha256={
            "l1_user": l1_definition.sha256,
            "l1_reply": getattr(getattr(guard, "_reply_policy_definition", None), "sha256", None),
            "l2": l2_definition.sha256 if l2 is not None else None,
            "l3": l3_definition.sha256 if l3_definition else None,
        },
    )

    # ── Assertions ────────────────────────────────────────────────────────────
    expected = transcript.get("expected")
    if isinstance(expected, dict):
        _check_assertions(report, expected)
        _mark_skipped_layers(report)

    return report
