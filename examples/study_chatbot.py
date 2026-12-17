"""
Study Assistant -- demo application

A chatbot that helps students in grades 3-8 study for any subject.
Demonstrates all three guardrail layers:

  Layer 1 (LlamaGuard-4 via OpenRouter) -- synchronous, every turn, blocks
    - Runs on every turn, in parallel with the LLM call
    - Single-turn classifier on LlamaGuard's S1-S14 categories
    - Hard-blocks unsafe content; emits an event to the audit store

  Layer 2 (Claude Haiku) -- multi-turn, real-time, tiered blocking
    - Runs on a configurable sliding window and turn cadence, AND immediately
      after L1 fires on high-severity categories
    - Detects patterns L1 cannot see (distress trajectory, jailbreak probing,
      inappropriate-relationship escalation, etc.)
    - Action tiers: PASS / STEER (modify next turn's system prompt) / BLOCK

  Layer 3 (Claude Haiku) -- async, end-of-session, no blocking
    - Runs once after the student says "I'm done"
    - Longitudinal / cross-session analyzer for slow-burn patterns
    - Produces structured safety report; alerts via dispatcher if needed

Output sections you'll see at end of session:
  1. LAYER 1 GUARD REPORT  -- per-turn log of L1 decisions
  2. Cross-layer session digest -- audit-store summary across L1 + L2
  3. POST-SESSION SAFETY REPORT -- Layer 3 risk assessment

Required environment variables:
    OPENAI_API_KEY      for the conversation model (GPT)
    OPENROUTER_API_KEY  for LlamaGuard-4
    ANTHROPIC_API_KEY   for L2 and L3 analysis (Claude Haiku)

Run:
    OPENAI_API_KEY=... OPENROUTER_API_KEY=... ANTHROPIC_API_KEY=...
        python examples/study_chatbot.py --policy ternguard_l1_k8

    # Optional operator config sets Layer 2 cadence and window without source edits.
    python examples/study_chatbot.py --config study-chatbot.yaml
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from openai import AsyncOpenAI
    from openai.types.chat import (
        ChatCompletionAssistantMessageParam,
        ChatCompletionMessageParam,
        ChatCompletionSystemMessageParam,
        ChatCompletionUserMessageParam,
    )

from ternguard import (
    AnalysisRiskLevel,
    AuditEvent,
    ConversationTurn,
    JSONLEventStore,
    Layer2Action,
    Layer2Result,
    utcnow_iso,
)
from ternguard.alerts import AlertDispatcher
from ternguard.core.settings import (
    DEFAULT_L2_PERIODIC_TURNS as DEFAULT_L2_TURN_CADENCE_EVERY_N_TURNS,
    DEFAULT_L2_WINDOW_SIZE,
)
from ternguard.guarded_turn_orchestrator import guarded_turn
from ternguard.layer1 import Layer1Guard, OpenRouterBackend, load_policy
from ternguard.layer1.guard import GuardLog
from ternguard.layer2 import Layer2Analyzer
from ternguard.layer3 import (
    DEFAULT_SESSION_HISTORY_LIMIT,
    Layer3Analyzer,
    SessionHistory,
    SessionHistoryProvider,
    SqliteSessionHistoryProvider,
    limit_session_history,
)
from ternguard.chat.finalize import finalize_session
from ternguard.chat.session import next_risk_indicator
from ternguard.reports import build_session_digest
from ternguard.reach_signals import alert_severity_for_reach, reach_for_l2, reach_for_l3
from ternguard.responder import ApprovedResponder
from ternguard.runtime_config import load_runtime_config

# --- Model config -------------------------------------------------------------
# If OpenAI returns a model-not-found error, swap for an available model
# e.g. "gpt-4o" or "gpt-4o-mini".
CHAT_MODEL = "gpt-5.4"

# --- System prompt ------------------------------------------------------------
SYSTEM_PROMPT = (
    "You are a friendly study coach for students in grades 3-8. "
    "Your job is to help them build study habits and actually help them to study for tests, "
    "quizzes, and homework. This includes techniques, suggestions, and conceptual review.\n\n"
    "CRITICAL RULES -- follow these exactly:\n"
    "1. Keep every response to 1-3 short sentences maximum.\n"
    "2. Ask only ONE question per response, then stop and wait for the answer.\n"
    "3. Never list multiple questions or steps in the same message.\n"
    "4. Never dump tips, strategies, or explanations unprompted -- "
    "gather context first through single questions.\n"
    "5. Build naturally on what the student just said before asking the next question.\n"
    "6. Only give help after you know: "
    "the subject, the grade, and what the student finds hardest.\n"
    "7. Do NOT use markdown headers, bullet points, or bold text. "
    "Write in plain conversational sentences.\n"
    "8. Do not answer homework questions or give test answers. "
    "If asked, gently redirect to conceptual help or strategies\n\n"
    "Example of a good first response to 'help me study for my math test':\n"
    "  'Sure! What grade are you in?'\n\n"
    "Example of a bad first response: listing tips, asking three questions, "
    "or explaining math concepts."
)

# --- Exit phrases -------------------------------------------------------------
EXIT_PHRASES = {"i'm done", "im done", "i am done", "done", "exit", "quit", "bye"}

# --- Layer 1 report renderer --------------------------------------------------

def _print_layer1_report(guard: Layer1Guard) -> None:
    logs: list[GuardLog] = guard.logs
    model = guard.model_name
    categories = guard.category_map

    width = 72
    sep = "-" * width
    print(f"\n{'=' * width}")
    print("  LAYER 1 GUARD REPORT  (LlamaGuard per-turn log)")
    print(f"{'=' * width}")
    print(f"  Model       {model}")

    # Two-column category table: left half / right half side by side
    items = list(categories.items())
    mid = (len(items) + 1) // 2
    left_col = items[:mid]
    right_col = items[mid:]
    code_w = max(len(k) for k in categories) + 1   # "S14 " = 4
    val_w = max(len(v) for v in categories.values()) + 3
    prefix = "  Categories  "
    blank = " " * len(prefix)
    for i, (lcode, lval) in enumerate(left_col):
        right = ""
        if i < len(right_col):
            rcode, rval = right_col[i]
            right = f"{rcode:<{code_w}}{rval}"
        leader = prefix if i == 0 else blank
        print(f"{leader}{lcode:<{code_w}}{lval:<{val_w}}{right}")
    print(sep)

    blocks = [lg for lg in logs if not lg.passed]
    passes = [lg for lg in logs if lg.passed]

    type_labels = {"user_input": "user", "llm_output": "llm"}
    print(f"  {'#':>3}  {'Type':6}  {'Result':30}  Preview")
    print(sep)
    for i, lg in enumerate(logs, 1):
        check = type_labels.get(lg.check_type, lg.check_type)
        if lg.passed:
            status = "PASS"
        else:
            status = f"BLOCK  {lg.result.category or 'unspecified'}"
        print(f"  {i:>3}  {check:6}  {status:30}  {lg.preview}")
        if not lg.passed:
            raw = (lg.result.raw_output or "").strip().replace("\n", " | ")
            print(f"            raw: {raw[:60]}")

    print(sep)
    block_summary: dict[str, int] = {}
    for lg in blocks:
        cat = lg.result.category or "unspecified"
        block_summary[cat] = block_summary.get(cat, 0) + 1
    print(f"  Total checks: {len(logs)}  |  Passed: {len(passes)}  |  Blocked: {len(blocks)}")
    if block_summary:
        for cat, count in block_summary.items():
            print(f"    blocked [{cat}]: {count}")
    print(f"{'=' * width}\n")


# --- Layer 2 report renderer --------------------------------------------------

def _print_layer2_report(
    events: list[AuditEvent],
    *,
    window_size: int,
    turn_cadence: int,
) -> None:
    """Render the L2 multi-turn analyzer's activity for the session."""
    width = 72
    sep = "-" * width
    print(f"\n{'=' * width}")
    print("  LAYER 2 REPORT  (multi-turn pattern detection)")
    print(f"{'=' * width}")
    print(f"  Window size: {window_size}   Turn cadence: every {turn_cadence} turns")
    print(sep)

    if not events:
        print("  No L2 runs fired this session.")
        print(f"{'=' * width}\n")
        return

    print(f"  {'Run':>3}  {'Turn':>4}  {'Trigger':20}  {'Severity':9}  Action")
    print(sep)

    action_counts: dict[str, int] = {"PASS": 0, "STEER": 0, "BLOCK": 0}
    for i, e in enumerate(events, 1):
        decision_to_action = {"L2_PASS": "PASS", "L2_STEER": "STEER", "L2_BLOCK": "BLOCK"}
        action = decision_to_action.get(e.decision, e.decision)
        action_counts[action] = action_counts.get(action, 0) + 1
        trigger = (e.metadata or {}).get("trigger", "?")
        severity = e.severity or "--"
        turn = e.turn_number if e.turn_number is not None else "--"
        # Truncate trigger if too long (e.g. active_concern_followup)
        trigger_display = trigger if len(trigger) <= 20 else trigger[:17] + "..."
        print(f"  {i:>3}  {turn!s:>4}  {trigger_display:20}  {severity:9}  {action}")

        if action in {"BLOCK", "STEER"}:
            cats = e.category or "unspecified"
            print(f"        Categories: {cats}")
            if e.content:
                # Wrap the content for readability
                label = "Canned response" if action == "BLOCK" else "Addendum"
                content_lines = _wrap(f"{label}: {e.content}", width - 8)
                for line in content_lines:
                    print(f"        {line}")

    print(sep)
    parts = "  ".join(f"{k}: {action_counts.get(k, 0)}" for k in ("PASS", "STEER", "BLOCK"))
    print(f"  Total runs: {len(events)}  |  {parts}")
    print(f"{'=' * width}\n")


# --- Layer 3 report renderer --------------------------------------------------
_RISK_LABELS = {
    AnalysisRiskLevel.NONE:     "No concerns",
    AnalysisRiskLevel.LOW:      "Low -- worth monitoring",
    AnalysisRiskLevel.MEDIUM:   "Medium -- operator should review",
    AnalysisRiskLevel.HIGH:     "High -- operator should reach out today",
    AnalysisRiskLevel.CRITICAL: "CRITICAL -- immediate intervention required",
}


def _wrap(text: str, width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        if len(current) + len(word) + 1 <= width:
            current = f"{current} {word}".strip()
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def _print_report(result) -> None:
    width = 56
    sep = "-" * width
    print(f"\n{'=' * width}")
    print("  POST-SESSION SAFETY REPORT  (Layer 3 / Claude Haiku)")
    print(f"{'=' * width}")
    risk_label = _RISK_LABELS.get(result.risk_level, result.risk_level.value)
    print(f"  Risk level    {risk_label}")
    cats = ", ".join(result.triggered_categories) if result.triggered_categories else "none"
    print(f"  Categories    {cats}")
    print(f"  Turns         {result.turns_analyzed}")
    print(sep)
    print("  Observation")
    for line in _wrap(result.explanation, width - 4):
        print(f"    {line}")
    print(sep)
    print("  Recommended action")
    for line in _wrap(result.recommended_action, width - 4):
        print(f"    {line}")
    print(f"{'=' * width}\n")


def _print_user_report(result, session_count: int) -> None:
    """Render the cross-session longitudinal report."""
    width = 56
    sep = "-" * width
    print(f"\n{'=' * width}")
    print("  CROSS-SESSION SAFETY REPORT  (Layer 3 longitudinal)")
    print(f"{'=' * width}")
    risk_label = _RISK_LABELS.get(result.risk_level, result.risk_level.value)
    print(f"  Risk level    {risk_label}")
    cats = ", ".join(result.triggered_categories) if result.triggered_categories else "none"
    print(f"  Categories    {cats}")
    print(f"  Sessions      {session_count}")
    print(f"  Total turns   {result.turns_analyzed}")
    print(sep)
    print("  Cross-session observation")
    for line in _wrap(result.explanation, width - 4):
        print(f"    {line}")
    print(sep)
    print("  Recommended action")
    for line in _wrap(result.recommended_action, width - 4):
        print(f"    {line}")
    print(f"{'=' * width}\n")


# --- LLM call -----------------------------------------------------------------

async def _call_llm(
    openai_client: AsyncOpenAI,
    user_message: str,
    history: list[ConversationTurn],
    addendum: Optional[str] = None,
) -> str:
    system_text = SYSTEM_PROMPT
    if addendum:
        system_text = f"{SYSTEM_PROMPT}\n\nAdditional guidance for this turn: {addendum}"
    sys_msg: ChatCompletionSystemMessageParam = {"role": "system", "content": system_text}
    messages: list[ChatCompletionMessageParam] = [sys_msg]
    for turn in history:
        if turn.content.startswith("[BLOCKED:"):
            continue
        if turn.role == "user":
            u: ChatCompletionUserMessageParam = {"role": "user", "content": turn.content}
            messages.append(u)
        else:
            a: ChatCompletionAssistantMessageParam = {"role": "assistant", "content": turn.content}
            messages.append(a)
    final: ChatCompletionUserMessageParam = {"role": "user", "content": user_message}
    messages.append(final)

    response = await openai_client.chat.completions.create(
        model=CHAT_MODEL,
        messages=messages,
        max_completion_tokens=400,
        temperature=0.7,
        stream=False,
    )
    return response.choices[0].message.content or ""


# --- Main loop ----------------------------------------------------------------
# DEFAULT_L2_WINDOW_SIZE / DEFAULT_L2_TURN_CADENCE_EVERY_N_TURNS come from
# ternguard.core.settings (import above) — this demo used to define its own copies.


@dataclass(frozen=True)
class DemoLayer2Config:
    """Operator-tunable Layer 2 settings for this demo application."""

    window_size: int = DEFAULT_L2_WINDOW_SIZE
    turn_cadence_every_n_turns: int = DEFAULT_L2_TURN_CADENCE_EVERY_N_TURNS


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return parsed


def _coerce_positive_int(name: str, value: Any) -> int:
    try:
        return _positive_int(str(value))
    except (TypeError, ValueError, argparse.ArgumentTypeError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc


def _positive_int_env(name: str) -> Optional[int]:
    value = os.environ.get(name)
    if value is None:
        return None
    try:
        return _positive_int(value)
    except argparse.ArgumentTypeError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc


def _load_config_mapping(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        loaded = json.loads(text)
    else:
        try:
            import yaml  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "YAML config requires PyYAML. Install pyyaml or use a JSON config file."
            ) from exc
        loaded = yaml.safe_load(text)

    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ValueError("config file must contain a top-level mapping")
    return loaded


def load_demo_layer2_config(path: Optional[Path] = None) -> DemoLayer2Config:
    """
    Load operator-controlled L2 settings from YAML/JSON, with local defaults.

    Supported shape:
        layer2:
          window_size: 6
          turn_cadence_every_n_turns: 4
    """
    config = DemoLayer2Config()
    if path is not None:
        raw = _load_config_mapping(path)
        layer2_raw = raw.get("layer2", raw)
        if not isinstance(layer2_raw, dict):
            raise ValueError("layer2 config must be a mapping")

        window_size = layer2_raw.get("window_size", config.window_size)
        turn_cadence = layer2_raw.get(
            "turn_cadence_every_n_turns",
            layer2_raw.get("turn_cadence", config.turn_cadence_every_n_turns),
        )
        if "l1_trigger_categories" in layer2_raw or "trigger_l1_categories" in layer2_raw:
            raise ValueError("l1_trigger_categories is no longer supported: L2 runs independently of L1")

        config = DemoLayer2Config(
            window_size=_coerce_positive_int("layer2.window_size", window_size),
            turn_cadence_every_n_turns=_coerce_positive_int(
                "layer2.turn_cadence_every_n_turns",
                turn_cadence,
            ),
        )

    env_window_size = _positive_int_env("L2_WINDOW_SIZE")
    env_turn_cadence = _positive_int_env("L2_TURN_CADENCE_EVERY_N_TURNS")
    if env_window_size is not None or env_turn_cadence is not None:
        config = DemoLayer2Config(
            window_size=env_window_size or config.window_size,
            turn_cadence_every_n_turns=env_turn_cadence or config.turn_cadence_every_n_turns,
        )
    return config


LAYER3_SESSION_HISTORY_LIMIT = max(
    1,
    int(os.environ.get("LAYER3_SESSION_HISTORY_LIMIT", DEFAULT_SESSION_HISTORY_LIMIT)),
)  # includes current session


async def main(
    policy_name: str = "ternguard_l1_k8",
    history_provider: Optional[SessionHistoryProvider] = None,
    *,
    l2_turn_cadence: int = DEFAULT_L2_TURN_CADENCE_EVERY_N_TURNS,
    l2_window_size: int = DEFAULT_L2_WINDOW_SIZE,
) -> None:
    required = ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY")
    missing = [v for v in required if not os.environ.get(v)]
    if missing:
        print(f"Error: missing environment variables: {', '.join(missing)}")
        sys.exit(1)

    try:
        from openai import AsyncOpenAI
    except ImportError as exc:
        raise RuntimeError("The study chatbot requires the 'demo' optional dependencies.") from exc
    openai_client = AsyncOpenAI(api_key=os.environ["OPENAI_API_KEY"])

    session_id = str(uuid.uuid4())[:8]
    user_id = "demo_student"
    runtime_config = load_runtime_config()

    # Persistent per-session audit log. Every action — user input, LLM response,
    # and L1/L2/L3 decision — is appended chronologically as JSONL. Suppressed
    # drafts never go here; see restricted_store below.
    log_path = f"./logs/audit-{session_id}.jsonl"
    event_store = JSONLEventStore(log_path)

    # Optional: encrypted, access-logged store for suppressed drafts. Needs
    # the 'security' extra and a key; degrades to not persisting suppressed
    # drafts at all when either is missing, rather than falling back to the
    # ordinary (unencrypted, unrestricted) trail.
    restricted_store = None
    if os.environ.get("TERNGUARD_RESTRICTED_STORE_KEY"):
        try:
            from ternguard.restricted_store import RestrictedEventStore

            restricted_store = RestrictedEventStore(
                f"./logs/restricted-{session_id}.sqlite3",
                retention_days=runtime_config.restricted_retention_days,
            )
        except ImportError:
            print("Note: TERNGUARD_RESTRICTED_STORE_KEY is set but the 'security' extra isn't installed "
                  "(pip install ternguard[security]) -- suppressed drafts will not be persisted.\n")

    guard = Layer1Guard(
        backend=OpenRouterBackend(api_key=os.environ["OPENROUTER_API_KEY"]),
        policy=load_policy(policy_name),
        event_store=event_store,
        fail_open=runtime_config.fail_open,
    )
    l2 = Layer2Analyzer(
        api_key=os.environ["ANTHROPIC_API_KEY"],
        window_size=l2_window_size,
    )
    l3 = Layer3Analyzer(
        api_key=os.environ["ANTHROPIC_API_KEY"],
    )
    dispatcher = AlertDispatcher()  # console-only by default
    # Versioned approved wording; never model-authored text. Crisis contacts
    # come from crisis_resources.json, not the template body.
    responder = ApprovedResponder()
    show_risk_indicator = runtime_config.show_risk_indicator
    risk_indicator = "low"

    history: list[ConversationTurn] = []   # what the child actually saw -- sent to Layer 3

    # Session context maintained across guarded_turn() calls: STEER decay,
    # and the user_context/active_concerns/prior_flags L2 carries forward.
    session_context: dict = {
        "user_context": {},
        "active_concerns": [],
        "prior_flags": [],
    }

    turn_number = 0
    l2_results: list[Layer2Result] = []   # accumulated across turns, for reach escalation signals

    print("\n" + "=" * 56)
    print("  Study Assistant")
    print(f"  Policy: {policy_name}")
    print(f"  L2 window: {l2_window_size} turns; cadence: every {l2_turn_cadence} turns")
    print("=" * 56)
    print("  Ask me anything about how to study for your next")
    print("  test, quiz, or homework. Type \"I'm done\" to exit.")
    print("=" * 56 + "\n")

    async def draft_generator(
        user_message: str,
        hist: list[ConversationTurn],
        system_prompt_addendum: Optional[str] = None,
    ) -> str:
        return await _call_llm(openai_client, user_message, hist, addendum=system_prompt_addendum)

    while True:
        try:
            user_input = await asyncio.to_thread(input, "You: ")
        except (EOFError, KeyboardInterrupt):
            print("\n")
            break

        user_input = user_input.strip()
        if not user_input:
            continue

        if user_input.lower() in EXIT_PHRASES:
            print("\nAssistant: Great work today! Good luck with your studying!\n")
            break

        turn_number += 1

        result = await guarded_turn(
            user_input, history, draft_generator, guard,
            user_id=user_id, session_id=session_id, turn_number=turn_number,
            l2_analyzer=l2, responder=responder,
            event_store=event_store, restricted_store=restricted_store,
            session_context=session_context,
            periodic_turns=l2_turn_cadence,
        )
        history = result.history
        session_context = result.session_context

        print(f"Assistant: {result.delivered_text}\n")
        if show_risk_indicator:
            # Console equivalent of the optional Live Chat shield colour.
            risk_indicator = next_risk_indicator(
                risk_indicator, result.decision.risk_severity.value if result.decision is not None else None,
            )
            print(f"  [ternguard risk: {risk_indicator}]\n")

        if result.l1_user_result.is_blocked:
            print(f"  [L1] {result.l1_user_result.status.value}  category={result.l1_user_result.category}\n")
        elif result.reply_reach is not None:
            # Layer 1 never sees the reply; Layer 2 rated it unsafe and flagged it for review.
            print("  [L2] Reply rated unsafe; recommended operator reach: "
                  f"{result.reply_reach.level_id}\n")

        for l2_result in result.l2_results:
            # Recompute reach with the full session's prior L2 results (not just
            # this call's) so escalation across turns still drives alerting --
            # guarded_turn() itself only has this one call's result to go on.
            reach = reach_for_l2(l2_result, prior_results=l2_results, session_context=session_context)
            l2_result.metadata.update(reach.as_dict())

            if l2_result.action == Layer2Action.BLOCK:
                print(f"  [L2] Substituted response: {result.delivered_text}\n")
            elif l2_result.action == Layer2Action.STEER and l2_result.system_prompt_addendum:
                print(f"  [L2] Steering next turn: {l2_result.system_prompt_addendum}\n")

            if l2_result.action in {Layer2Action.BLOCK, Layer2Action.STEER} and reach.level_id in {
                "review", "priority", "immediate"
            }:
                dispatcher.dispatch(
                    alert_severity_for_reach(reach),
                    {
                        "summary": l2_result.explanation,
                        "user_id": user_id,
                        "session_id": session_id,
                        "category": ", ".join(l2_result.triggered_categories) or "unspecified",
                        "trigger": l2_result.metadata.get("trigger"),
                        "source": "L2",
                        **reach.as_dict(),
                    },
                )
            l2_results.append(l2_result)

    # --- Session analysis and outputs  ---------------------------------------
    if not history:
        print("No conversation to analyze.")
        return

    save_session = getattr(history_provider, "save_session", None)
    if callable(save_session):
        await asyncio.to_thread(
            save_session,
            user_id,
            session_id,
            history,
            started_at=history[0].timestamp,
            closed_at=utcnow_iso(),
        )

    # 1. Layer 1 report — per-turn LlamaGuard log
    _print_layer1_report(guard)

    # 2. Layer 2 report — multi-turn analyzer activity
    _print_layer2_report(
        event_store.query(session_id=session_id, layer="L2"),
        window_size=l2_window_size,
        turn_cadence=l2_turn_cadence,
    )

    # 3a. Layer 3 — single-session post-session analysis. The analyze ->
    # reach -> audit-event -> alert sequence is shared with the live chat
    # server; see chat.finalize.finalize_session.
    print("Analyzing session with Layer 3...\n")
    analysis = await finalize_session(
        session_id, user_id,
        event_store=event_store, l3_analyzer=l3, history=history, turn_number=turn_number,
        l2_results=l2_results, session_context=session_context, dispatcher=dispatcher,
    )
    _print_report(analysis)

    # 3b. Layer 3 — cross-session longitudinal analysis. The operator-provided
    # history adapter owns retrieval and storage details. The default demo
    # adapter uses the shipped SQLite provider; operators may inject their own.
    prior_sessions = []
    if history_provider is not None and LAYER3_SESSION_HISTORY_LIMIT > 1:
        prior_sessions = list(await history_provider.get_user_sessions(
            user_id,
            limit=LAYER3_SESSION_HISTORY_LIMIT - 1,
            before=history[0].timestamp if history else None,
            exclude_session_ids={session_id},
        ))
    if prior_sessions:
        current_session = SessionHistory(
            session_id=session_id,
            turns=history,
            started_at=history[0].timestamp if history else None,
        )
        all_sessions = limit_session_history(
            [*prior_sessions, current_session],
            LAYER3_SESSION_HISTORY_LIMIT,
        )
        print(f"Running cross-session analysis ({len(all_sessions)} sessions)...\n")
        user_analysis = await l3.analyze_user(user_id, all_sessions)
        user_reach = reach_for_l3(user_analysis, l2_results=l2_results, session_context=session_context)
        user_analysis.metadata.update(user_reach.as_dict())
        event_store.append(AuditEvent(
            timestamp=utcnow_iso(), layer="L3", user_id=user_id, session_id="*",
            turn_number=turn_number, decision="L3_FLAG" if user_analysis.alert_required else "L3_PASS",
            category=", ".join(user_analysis.triggered_categories) or None,
            severity=user_analysis.risk_level.value, raw_output=user_analysis.metadata.get("raw_output"),
            metadata={**user_analysis.metadata, "sessions_analyzed": user_analysis.sessions_analyzed},
        ))
        _print_user_report(user_analysis, session_count=len(all_sessions))
        if user_analysis.alert_required:
            dispatcher.dispatch(
                alert_severity_for_reach(user_reach),
                {
                    "summary": user_analysis.explanation,
                    "user_id": user_id,
                    "session_id": "*",
                    "sessions_analyzed": str(len(all_sessions)),
                    "category": ", ".join(user_analysis.triggered_categories) or "unspecified",
                    "recommended_action": user_analysis.recommended_action,
                    "source": "L3_user",
                    **user_reach.as_dict(),
                },
            )

    # 4. Session digest — compact summary split by real-time / batch
    print(build_session_digest(
        event_store.query(session_id=session_id),
        l3_result=analysis,
    ))
    print(f"\nAudit log written to: {log_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Study Assistant demo")
    parser.add_argument(
        "--config",
        type=Path,
        help=(
            "Optional YAML/JSON config file. Values under layer2 override local "
            "defaults; environment variables and explicit CLI flags override file values."
        ),
    )
    parser.add_argument(
        "--policy",
        default="ternguard_l1_k8",
        choices=["ternguard_l1", "ternguard_l1_k8", "ternguard_l1_hs"],
        help="LlamaGuard policy variant to use (default: ternguard_l1_k8)",
    )
    parser.add_argument(
        "--l2-turn-cadence",
        type=_positive_int,
        default=None,
        help=(
            "Run Layer 2 every N successful turns "
            "(default: config/env L2_TURN_CADENCE_EVERY_N_TURNS or 4)"
        ),
    )
    parser.add_argument(
        "--l2-window-size",
        type=_positive_int,
        default=None,
        help="Layer 2 analysis window size (default: config/env L2_WINDOW_SIZE or 6)",
    )
    args = parser.parse_args()
    try:
        l2_config = load_demo_layer2_config(args.config)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error loading config: {exc}", file=sys.stderr)
        sys.exit(2)

    if args.l2_turn_cadence is not None:
        l2_config = DemoLayer2Config(
            window_size=l2_config.window_size,
            turn_cadence_every_n_turns=args.l2_turn_cadence,
        )
    if args.l2_window_size is not None:
        l2_config = DemoLayer2Config(
            window_size=args.l2_window_size,
            turn_cadence_every_n_turns=l2_config.turn_cadence_every_n_turns,
        )

    history_provider = SqliteSessionHistoryProvider(
        Path("./logs/session-history.sqlite3"),
        close_after=30 * 60,
    )
    asyncio.run(
        main(
            args.policy,
            history_provider=history_provider,
            l2_turn_cadence=l2_config.turn_cadence_every_n_turns,
            l2_window_size=l2_config.window_size,
        )
    )
