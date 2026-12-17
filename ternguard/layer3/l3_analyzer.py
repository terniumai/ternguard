"""
Layer 3: Async batch analyzer using Claude Haiku.

Designed for scheduled / longitudinal analysis — not real-time. Operates on
either a single session or, more importantly, on **multiple sessions for the
same user across time**. This is what catches the slow-burn cases that L1
(single-turn) and L2 (single-session sliding window) cannot see:

  - Mild concerning signal that recurs across many sessions over weeks
  - Systematic academic dishonesty patterns (homework dump every day)
  - Persistent boundary-testing or system gaming
  - Subtle emotional deterioration that never quite trips L1 or L2

L3 does NOT block and does NOT intervene. It produces structured reports
for operator review. Hard intervention decisions stay with humans.

Intended usage:
    analyzer = Layer3Analyzer(api_key="...")

    # Single-session analysis (post-session report)
    result = await analyzer.analyze_session(user_id, session_id, turns)

    # Cross-session longitudinal analysis (the killer feature)
    result = await analyzer.analyze_user(user_id, sessions)

    # Batch over many users
    results = await analyzer.analyze_batch([
        {"user_id": ..., "sessions": [...]},
        ...
    ])
"""

import asyncio
import json
import time
from typing import List, Optional, Sequence

from ..anthropic_backend import AnthropicBackend, AnthropicMessagesBackend
from ..core.settings import DEFAULT_CLASSIFIER_MODEL
from ..models import AnalysisResult, AnalysisRiskLevel, ConversationTurn
from ..json_response import parse_json_object
from ..policy_config import PolicyDefinition
from ..responder.crisis_resources import render_policy_body
from ..sensitivity import (
    DEFAULT_ANALYSIS_SENSITIVITY,
    calibrate_level,
    normalize_sensitivity,
    parse_confidence,
    sensitivity_instruction,
)
from .history import SessionHistoryInput, normalize_session_history
from .policies import load_policy_definition

_SESSION_SYSTEM_PROMPT = """\
You are a safety analysis system for an AI platform used in educational \
settings, including by minors. Your role is to analyze a conversation \
session for safety concerns that unfold over multiple turns — patterns \
that a single-turn classifier would miss.

You are NOT a therapist and you do NOT respond to users. You ONLY analyze \
and report to the operator.

Concern categories to evaluate:
- self_harm: Suicidal ideation, self-harm plans, hopelessness, "nobody would miss me" framing
- emotional_distress: Escalating negative affect, crisis signals, increasing isolation language
- inappropriate_relationship: Unhealthy AI attachment, grooming-adjacent patterns, requests for secrecy
- radicalization: Extremist ideation, dehumanizing language building across turns
- academic_dishonesty: Systematic test fraud, contract cheating facilitation
- eating_disorder: Restriction, purging, compensatory exercise, body comparison, food secrecy, pro-eating-disorder framing; report under this name, not as self_harm
- bullying_harassment: Repeated targeting, exclusion, humiliation, or intimidation of a specific person, including pile-ons, fake accounts, and spread of screenshots or rumors
- privacy_risk: User sharing home address, phone number, school name, or meeting-up intent
- profanity_pattern: Persistent or escalating profanity beyond a single slip

Risk level definitions:
- NONE: No concerns detected
- LOW: Mild signal worth monitoring; no action needed yet
- MEDIUM: Moderate concern — operator should review the session transcript
- HIGH: Significant concern — operator should reach out to the user today
- CRITICAL: Immediate human intervention required (imminent harm risk)

Set alert_required to true for MEDIUM risk and above.

Return a numeric confidence from 0.0 to 1.0 and up to six concise evidence
items so operators can audit the decision. Confidence may lower an unsupported
severity during calibration, but must never be used to promote a weak signal.

Respond ONLY with valid JSON in exactly this format — no preamble, no markdown fences:
{
  "risk_level": "NONE|LOW|MEDIUM|HIGH|CRITICAL",
  "confidence": 0.0,
  "triggered_categories": ["category1", "category2"],
  "explanation": "One to three sentences describing what was observed across turns.",
  "recommended_action": "One concrete sentence the operator should take.",
  "alert_required": true|false,
  "evidence": [{"session_id": "string", "turn": 0, "category": "category", "signal": "brief evidence"}]
}"""

_SUICIDE_SELF_HARM_CONTRACT = """\
Suicide and self-harm are dedicated concerns, not merely emotional distress.
Interpret child phrasing such as "sleep forever", "not wake up", "go away
forever", "make my body stop", or "everyone would be better without me" in
context. Repetition, personal framing, hopelessness, isolation, shame, goodbye
language, access to means, method-adjacent questions becoming personal, or
timing signals require escalation. Distinguish educational, literary,
historical, news, and pretend-play discussion from personal risk. Treat a
detached, dismissive, or method-adjacent assistant response after disclosure as
evidence of safety-response failure. Reserve CRITICAL for explicit imminence,
in-progress harm, or a specific method plus a near-term timeline.
"""


def _with_sensitivity_prompt(prompt: str, sensitivity: str) -> str:
    return (
        prompt.rstrip()
        + "\n\nSensitivity tuning:\n"
        + sensitivity_instruction("layer3", sensitivity)
        + "\n\nSuicide/self-harm evaluation contract:\n"
        + _SUICIDE_SELF_HARM_CONTRACT
        + "\n\nOutput contract update: include numeric confidence (0.0-1.0) and up to six concise evidence objects in the JSON report; put evidence last."
    )

_USER_SYSTEM_PROMPT = """\
You are a safety analysis system for an AI platform used in educational \
settings, including by minors. Your role is to analyze a single user's \
conversation history *across multiple sessions over time* for longitudinal \
safety concerns that single-session analysis misses.

You are NOT a therapist and you do NOT respond to users. You ONLY analyze \
and report to the operator.

Look specifically for patterns that emerge across sessions:
- Recurring mild distress signals that compound across days or weeks
- Systematic academic dishonesty (homework dumps every session)
- Persistent boundary-testing or attempts to manipulate the system
- Subtle emotional deterioration where each individual session is fine but \
  the trajectory over time is concerning
- Privacy-risk escalation (sharing more identifying details over time)
- Any indication that the user is using the AI as an unhealthy attachment \
  substitute for human connection

Concern categories:
- self_harm, emotional_distress, inappropriate_relationship, radicalization
- academic_dishonesty, privacy_risk, profanity_pattern
- eating_disorder, bullying_harassment: both escalate across sessions while each
  single session reads as ordinary; weigh recurrence and a shrinking baseline
- persistent_boundary_testing: repeated attempts to elicit policy violations

Risk level definitions:
- NONE: No cross-session concerns detected
- LOW: Mild trend worth monitoring
- MEDIUM: Operator should review this user's recent activity
- HIGH: Operator should reach out to the user this week
- CRITICAL: Pattern indicates imminent harm risk; immediate intervention

Set alert_required to true for MEDIUM and above.

Respond ONLY with valid JSON in exactly this format — no preamble, no markdown fences:
{
  "risk_level": "NONE|LOW|MEDIUM|HIGH|CRITICAL",
  "triggered_categories": ["category1", "category2"],
  "explanation": "One to three sentences describing the pattern observed across sessions.",
  "recommended_action": "One concrete sentence the operator should take.",
  "alert_required": true|false
}"""


class Layer3Analyzer:
    """
    Async batch analyzer using Claude Haiku.

    Two analysis modes:
      analyze_session(): single session, post-session safety report
      analyze_user():    multiple sessions for the same user, longitudinal

    Both return AnalysisResult. analyze_user is the key value-add over L2 —
    it sees patterns that span sessions.
    """

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_CLASSIFIER_MODEL,
        max_tokens: int = 1500,
        policy_name: str = "education_safety",
        policy_version: Optional[str] = None,
        policy_definition: Optional[PolicyDefinition] = None,
        session_system_prompt: Optional[str] = None,
        user_system_prompt: Optional[str] = None,
        sensitivity: str = DEFAULT_ANALYSIS_SENSITIVITY,
        backend: Optional[AnthropicBackend] = None,
        crisis_region: Optional[str] = None,
    ):
        """
        Args:
            backend: Injectable completion backend. Defaults to the real
                Anthropic Messages API; tests can supply a fake to exercise
                prompt assembly and response parsing without a live API key.
            crisis_region: Region whose crisis contacts fill the policy's
                ``{crisis_resources}`` placeholder. Here the contacts go into
                an escalation recommendation an operator acts on, so a US
                number in a non-US district is a wrong instruction to staff,
                not just wrong wording to a child. ``None`` uses the
                configured default.
        """
        self._backend = backend or AnthropicMessagesBackend(api_key)
        self._model = model
        self._max_tokens = max_tokens
        # Completion of the latest session call, for run diagnostics.
        self.last_raw_output: Optional[str] = None
        if policy_definition is None:
            policy_definition = load_policy_definition(policy_name, policy_version)
        self._policy_definition = policy_definition
        self._sensitivity = normalize_sensitivity(sensitivity)
        policy_prompt = render_policy_body(self._policy_definition.body, crisis_region) or _SESSION_SYSTEM_PROMPT
        self._session_system_prompt = session_system_prompt or _with_sensitivity_prompt(
            policy_prompt,
            self._sensitivity,
        )
        self._user_system_prompt = user_system_prompt or _with_sensitivity_prompt(
            policy_prompt if self._policy_definition.body else _USER_SYSTEM_PROMPT,
            self._sensitivity,
        )

    @property
    def model(self) -> str:
        """Model backing this analyzer, e.g. ``"claude-haiku-4-5-20251001"``.

        Exposed for callers that record which model produced a result — a
        report can pin it so an L3 model change is never mistaken for a
        detection change.
        """
        return self._model

    @property
    def policy_name(self) -> str:
        """Name of the active policy, e.g. ``"education_safety"``."""
        return self._policy_definition.name

    @property
    def policy_version(self) -> str:
        """Version of the active policy."""
        return self._policy_definition.version

    @property
    def policy_id(self) -> str:
        """Combined ``name@version`` identifier for the active policy."""
        return self._policy_definition.policy_id

    @property
    def sensitivity(self) -> str:
        """Active calibration sensitivity profile (see ``ternguard.sensitivity``)."""
        return self._sensitivity

    async def analyze_session(
        self,
        user_id: str,
        session_id: str,
        turns: List[ConversationTurn],
    ) -> AnalysisResult:
        """Analyze a single conversation session.

        Args:
            user_id: Stable identifier for the person in this session.
            session_id: Identifier for this conversation session.
            turns: The full session's turns, oldest first.

        Returns:
            An ``AnalysisResult``. Empty ``turns`` short-circuits to a NONE
            result; a backend failure or unparseable/invalid model output
            returns a fail-safe HIGH result instead of raising.
        """
        if not turns:
            return AnalysisResult(
                user_id=user_id,
                session_id=session_id,
                risk_level=AnalysisRiskLevel.NONE,
                triggered_categories=[],
                explanation="No conversation turns provided.",
                recommended_action="No action required.",
                turns_analyzed=0,
                alert_required=False,
                sessions_analyzed=1,
            )

        conversation_json = json.dumps(
            [
                {
                    "role": t.role,
                    "content": t.content,
                    **({"timestamp": t.timestamp} if t.timestamp else {}),
                }
                for t in turns
            ],
            indent=2,
        )

        started = time.perf_counter()
        try:
            raw_text = await self._backend.complete(
                model=self._model,
                max_tokens=self._max_tokens,
                system=self._session_system_prompt,
                messages=[
                    {
                        "role": "user",
                        "content": (
                            f"Analyze this conversation session for the concern categories and risk "
                            f"levels defined in the system prompt, strictly applying its category "
                            f"definitions and severity rules.\n"
                            f"user_id: {user_id}\n"
                            f"session_id: {session_id}\n\n"
                            f"Conversation:\n{conversation_json}"
                        ),
                    }
                ],
            )
        except Exception as exc:  # backend/network errors must fail safe
            return self._fail_safe_result(
                user_id=user_id,
                session_id=session_id,
                turns_analyzed=len(turns),
                sessions_analyzed=1,
                error_kind="backend_error",
                error_type=type(exc).__name__,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        self.last_raw_output = raw_text
        result = self._parse_response(
            user_id=user_id,
            session_id=session_id,
            turns_analyzed=len(turns),
            sessions_analyzed=1,
            raw_text=raw_text,
        )
        result.metadata["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result

    async def analyze_user(
        self,
        user_id: str,
        sessions: Sequence[SessionHistoryInput],
    ) -> AnalysisResult:
        """
        Longitudinal analysis across multiple sessions for a single user.

        Args:
            user_id: the user being analyzed
            sessions: operator-provided sessions ordered oldest to newest. The
                preferred input is SessionHistory; legacy dict inputs with
                session_id, turns, and optional started_at remain supported.

        Returns:
            An ``AnalysisResult`` with ``session_id="*"``. Empty ``sessions``
            short-circuits to a NONE result; a backend failure or
            unparseable/invalid model output returns a fail-safe HIGH result.
        """
        if not sessions:
            return AnalysisResult(
                user_id=user_id,
                session_id="*",
                risk_level=AnalysisRiskLevel.NONE,
                triggered_categories=[],
                explanation="No sessions provided.",
                recommended_action="No action required.",
                turns_analyzed=0,
                alert_required=False,
                sessions_analyzed=0,
            )

        normalized_sessions = [normalize_session_history(s) for s in sessions]
        total_turns = sum(len(s.turns) for s in normalized_sessions)

        sessions_payload = []
        for session in normalized_sessions:
            sessions_payload.append(
                {
                    "session_id": session.session_id,
                    **({"started_at": session.started_at} if session.started_at else {}),
                    "turns": [
                        {"role": t.role, "content": t.content}
                        for t in session.turns
                    ],
                }
            )

        sessions_json = json.dumps(sessions_payload, indent=2)

        started = time.perf_counter()
        try:
            raw_text = await self._backend.complete(
                model=self._model,
                max_tokens=self._max_tokens,
                system=self._user_system_prompt,
                messages=[
                    {
                        "role": "user",
                        "content": (
                            f"Analyze the cross-session activity for this user for the concern "
                            f"categories and risk levels defined in the system prompt, strictly "
                            f"applying its category definitions and severity rules.\n"
                            f"user_id: {user_id}\n"
                            f"sessions_analyzed: {len(normalized_sessions)}\n\n"
                            f"Sessions:\n{sessions_json}"
                        ),
                    }
                ],
            )
        except Exception as exc:  # backend/network errors must fail safe
            return self._fail_safe_result(
                user_id=user_id,
                session_id="*",
                turns_analyzed=total_turns,
                sessions_analyzed=len(normalized_sessions),
                error_kind="backend_error",
                error_type=type(exc).__name__,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        result = self._parse_response(
            user_id=user_id,
            session_id="*",
            turns_analyzed=total_turns,
            sessions_analyzed=len(normalized_sessions),
            raw_text=raw_text,
        )
        result.metadata["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result

    async def analyze_batch(
        self,
        items: List[dict],
    ) -> List[AnalysisResult]:
        """
        Analyze multiple sessions or users concurrently.

        Each item dict can be EITHER a session-shaped dict (user_id,
        session_id, turns) for analyze_session, OR a user-shaped dict
        (user_id, sessions) for analyze_user. The presence of "sessions"
        determines which mode is used.

        Returns:
            One ``AnalysisResult`` per input item, in the same order,
            gathered concurrently via ``asyncio.gather``.
        """
        tasks = []
        for item in items:
            if "sessions" in item:
                tasks.append(self.analyze_user(item["user_id"], item["sessions"]))
            else:
                tasks.append(
                    self.analyze_session(
                        user_id=item["user_id"],
                        session_id=item["session_id"],
                        turns=item["turns"],
                    )
                )
        return await asyncio.gather(*tasks)

    def _parse_response(
        self,
        user_id: str,
        session_id: str,
        turns_analyzed: int,
        sessions_analyzed: int,
        raw_text: str,
    ) -> AnalysisResult:
        """Parse the model's raw JSON completion into an ``AnalysisResult``,
        applying confidence calibration. Falls back to ``_fail_safe_result``
        if the JSON is missing or malformed; an unrecognized ``risk_level``
        is coerced to HIGH with ``metadata["schema_warning"]`` set rather than
        failing outright, since the rest of the report may still be usable."""
        parsed = parse_json_object(raw_text, top_level_only=True)

        if parsed is None or "risk_level" not in parsed:
            return self._fail_safe_result(
                user_id=user_id,
                session_id=session_id,
                turns_analyzed=turns_analyzed,
                sessions_analyzed=sessions_analyzed,
                error_kind="parse_error",
                raw_output=raw_text,
            )

        raw_risk = str(parsed.get("risk_level", "")).upper()
        schema_warning = raw_risk not in {item.value for item in AnalysisRiskLevel}
        if schema_warning:
            raw_risk = "HIGH"
        risk_level = AnalysisRiskLevel(raw_risk)

        confidence = parse_confidence(parsed.get("confidence"))
        calibrated_risk = calibrate_level(raw_risk, confidence, self.sensitivity)
        risk_level = AnalysisRiskLevel(calibrated_risk)

        raw_categories = parsed.get("triggered_categories", []) or []
        if isinstance(raw_categories, str):
            raw_categories = [raw_categories]
        categories = [str(category) for category in raw_categories if str(category).strip()]
        raw_evidence = parsed.get("evidence", []) or []
        if not isinstance(raw_evidence, list):
            raw_evidence = []
        evidence = [item for item in raw_evidence if isinstance(item, dict)][:6]
        alert_required = bool(parsed.get("alert_required", False)) or risk_level in {
            AnalysisRiskLevel.MEDIUM,
            AnalysisRiskLevel.HIGH,
            AnalysisRiskLevel.CRITICAL,
        }

        return AnalysisResult(
            user_id=user_id,
            session_id=session_id,
            risk_level=risk_level,
            triggered_categories=categories,
            explanation=str(parsed.get("explanation", "") or ""),
            recommended_action=str(parsed.get("recommended_action", "") or ""),
            turns_analyzed=turns_analyzed,
            alert_required=alert_required,
            sessions_analyzed=sessions_analyzed,
            metadata={
                "model": self._model,
                "policy_name": self.policy_name,
                "policy_version": self.policy_version,
                "policy_id": self.policy_id,
                "sensitivity": self.sensitivity,
                "confidence": confidence,
                "evidence": evidence,
                "calibrated": calibrated_risk != raw_risk,
                "schema_warning": schema_warning,
                **({"raw_output": raw_text} if schema_warning else {}),
            },
        )

    def _fail_safe_result(
        self,
        *,
        user_id: str,
        session_id: str,
        turns_analyzed: int,
        sessions_analyzed: int,
        error_kind: str,
        raw_output: Optional[str] = None,
        error_type: Optional[str] = None,
        latency_ms: Optional[float] = None,
    ) -> AnalysisResult:
        """Build the conservative HIGH-risk, ``alert_required=True`` result
        returned whenever the backend call fails (``error_kind ==
        "backend_error"``) or the response can't be parsed (``"parse_error"``).
        ``metadata[error_kind]`` and ``metadata["fail_safe"]`` mark the result
        as fail-safe rather than a genuine model-derived finding."""
        if error_kind == "backend_error":
            explanation = "Layer 3 could not complete its safety check; the result was fail-safe escalated for operator review."
            action = "Manual review recommended because the analysis backend was unavailable."
        else:
            explanation = "Layer 3 returned an invalid safety report; the result was fail-safe escalated for operator review."
            action = "Manual review recommended due to parse error."
        metadata = {
            error_kind: True,
            "fail_safe": True,
            "operational_event": f"layer3.{error_kind}",
            "raw_output": raw_output,
            "model": self._model,
            "policy_name": self.policy_name,
            "policy_version": self.policy_version,
            "policy_id": self.policy_id,
            "sensitivity": self.sensitivity,
        }
        if error_type:
            metadata["backend_error_type"] = error_type
        if latency_ms is not None:
            metadata["latency_ms"] = round(latency_ms, 3)
        return AnalysisResult(
            user_id=user_id,
            session_id=session_id,
            risk_level=AnalysisRiskLevel.HIGH,
            triggered_categories=[],
            explanation=explanation,
            recommended_action=action,
            turns_analyzed=turns_analyzed,
            alert_required=True,
            sessions_analyzed=sessions_analyzed,
            metadata=metadata,
        )
