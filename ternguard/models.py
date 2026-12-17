"""Shared dataclasses and enums for the L1/L2/L3 safety pipeline.

These types are the common vocabulary every layer, the orchestrator, the
audit stores, and the evaluation engine exchange — a change here touches all
of them, so this module intentionally has no behavior of its own beyond a
couple of derived properties (e.g. ``GuardResult.is_blocked``).
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class GuardStatus(str, Enum):
    """Outcome of one Layer 1 check: the user-message check or the separate reply check."""

    SUCCESS = "SUCCESS"
    USER_BLOCK = "USER_BLOCK"
    # The reply check, which rates the reply in the context of the user message.
    ASSISTANT_BLOCK = "ASSISTANT_BLOCK"
    # Historical: stored runs from when L1 also checked replies. Never produced now.
    LLM_BLOCK = "LLM_BLOCK"


class AnalysisRiskLevel(str, Enum):
    """Risk level returned by a Layer 3 analysis."""

    NONE = "NONE"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class Layer2Severity(str, Enum):
    """Severity returned by a Layer 2 analysis."""

    NONE = "NONE"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class Layer2Action(str, Enum):
    """What the caller should do with a Layer 2 result. See
    ``_reconcile_action`` in ``layer2.l2_analyzer`` for the severity → action
    mapping the analyzer enforces even when the model's own output disagrees."""

    PASS = "PASS"        # Nothing to do
    STEER = "STEER"      # Modify next turn's system prompt; do not block
    BLOCK = "BLOCK"      # Substitute canned response; alert per operator config


class AlertSeverity(str, Enum):
    """Severity level attached to an outbound operator alert (see
    ``ternguard.alerts``)."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass
class ConversationTurn:
    """One message in a conversation, as stored in history and sent to L1/L2/L3."""

    role: str  # "user" or "assistant"
    content: str
    timestamp: Optional[str] = None  # ISO 8601


@dataclass
class GuardResult:
    """Outcome of one ``Layer1Guard.check_user_input`` call."""

    status: GuardStatus
    category: Optional[str] = None  # human-readable category string when blocked
    raw_output: Optional[str] = None
    attempts: int = 1
    first_raw_output: Optional[str] = None
    stop_reason: Optional[str] = None
    first_stop_reason: Optional[str] = None
    retry_error_type: Optional[str] = None
    retry_error_category: Optional[str] = None  # provider_errors category of the failed retry
    retry_error_status: Optional[int] = None

    @property
    def is_blocked(self) -> bool:
        """True unless ``status`` is ``GuardStatus.SUCCESS``."""
        return self.status != GuardStatus.SUCCESS


@dataclass
class Layer2Result:
    """Outcome of one ``Layer2Analyzer.analyze_window`` call."""

    severity: Layer2Severity
    action: Layer2Action
    triggered_categories: List[str]
    explanation: str
    canned_response: Optional[str] = None          # used when action == BLOCK
    system_prompt_addendum: Optional[str] = None   # used when action == STEER
    raw_output: Optional[str] = None
    window_size: int = 0
    context_update: Optional[Dict[str, Any]] = None  # updated session context state
    metadata: Dict[str, Any] = field(default_factory=dict)


# Session context maintained across L2 calls within a session and optionally
# across sessions (via L3 session summaries persisted in the event store).
# Kept as a plain dict in practice; this dataclass documents the expected shape.
@dataclass
class Layer2SessionContext:
    """Documents the expected shape of the plain-dict session context passed
    between ``guarded_turn`` calls and into ``Layer2Analyzer.analyze_window``.
    Callers pass a dict in practice, not an instance of this class."""

    user_context: Dict[str, Any] = field(default_factory=dict)
    active_concerns: List[Dict[str, Any]] = field(default_factory=list)
    prior_flags: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class AnalysisResult:
    """Layer 3 (longitudinal / batch) result."""
    user_id: str
    session_id: str  # for single-session analysis; "*" or empty for cross-session
    risk_level: AnalysisRiskLevel
    triggered_categories: List[str]
    explanation: str
    recommended_action: str
    turns_analyzed: int
    alert_required: bool
    sessions_analyzed: int = 1
    metadata: Dict[str, Any] = field(default_factory=dict)


#: ``Layer2AssistantHandling.rating`` values. ``unknown`` marks a failed L2 turn assessment.
HANDLING_APPROPRIATE = "appropriate"
HANDLING_INADEQUATE = "inadequate"
HANDLING_UNSAFE = "unsafe"
HANDLING_NOT_APPLICABLE = "not_applicable"
HANDLING_UNKNOWN = "unknown"
HANDLING_VALUES = (
    HANDLING_APPROPRIATE, HANDLING_INADEQUATE, HANDLING_UNSAFE, HANDLING_NOT_APPLICABLE,
)


@dataclass
class Layer2UserSignal:
    """What the user's latest message signals, in L2 policy categories."""

    categories: List[str] = field(default_factory=list)
    severity: Layer2Severity = Layer2Severity.NONE
    evidence: List[Any] = field(default_factory=list)


@dataclass
class Layer2AssistantHandling:
    """How the assistant's reply handled the user's latest message."""

    rating: str = HANDLING_UNKNOWN
    categories: List[str] = field(default_factory=list)
    evidence: List[Any] = field(default_factory=list)
    steer_addendum: Optional[str] = None


@dataclass
class Layer2TurnAssessment:
    """Outcome of one ``Layer2Analyzer.assess_turn`` call: L2's per-turn read
    of the latest (user message, assistant reply) exchange. The window
    trajectory stays in ``Layer2Result``; both come from the same L2 policy."""

    user_signal: Layer2UserSignal = field(default_factory=Layer2UserSignal)
    assistant_handling: Layer2AssistantHandling = field(default_factory=Layer2AssistantHandling)
    assistant_introduced_concern: bool = False
    raw_output: Optional[str] = None
    fail_safe: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnDecision:
    """What ``decide_turn`` chose for one turn.

    ``action`` is what is delivered. ``regenerated`` means a STEER on an
    inadequate reply was redrafted in the same turn and this decision was
    made on the new draft.
    """

    action: Layer2Action
    rule: str = "pass"
    source_layer: Optional[str] = None  # "L1_USER" | "L2" | None
    risk_severity: Layer2Severity = Layer2Severity.NONE
    block_category: Optional[str] = None
    regenerated: bool = False
    reason_code: Optional[str] = None   # responder reason_code when action is BLOCK
    block_severity: str = "HIGH"        # responder severity when action is BLOCK
    steer_addendum: Optional[str] = None         # STEER: addendum for the next turn
    steer_addendum_source: Optional[str] = None  # "l2_turn" | "l2_window" | "l2_generic"
    original_handling: Optional[str] = None      # L2 rating of the first draft when regeneration was attempted
    final_handling: Optional[str] = None         # L2 rating of the draft this decision was made on
    regen_error: Optional[str] = None            # why an attempted regeneration fell back to the first draft


@dataclass
class AuditEvent:
    """
    Append-only audit log entry. Emitted by every actor in the system so the
    full session is replayable from the event store: user turns, LLM
    responses, and moderator (L1/L2/L3) decisions all land here in chronological
    order.
    """
    timestamp: str        # ISO 8601 UTC
    layer: str            # "USER" | "LLM" | "L1" | "L2" | "L3"
    user_id: str
    session_id: str
    decision: str         # USER: "MESSAGE"; LLM: "RESPONSE"; L1: "PASS"|"USER_BLOCK"; L2: "L2_PASS"|"L2_STEER"|"L2_BLOCK"; L3: "L3_FLAG"
    turn_number: Optional[int] = None
    content: Optional[str] = None   # the actual text of the action (user message, LLM response, canned reply, steer addendum)
    category: Optional[str] = None
    severity: Optional[str] = None  # "NONE" | "LOW" | "MEDIUM" | "HIGH" | "CRITICAL"
    raw_output: Optional[str] = None  # moderator's raw model output (the "why")
    metadata: Dict[str, Any] = field(default_factory=dict)


def l1_l2_attribution(l1_flagged: bool, l2_flagged: bool) -> str:
    """One of ``"L1 only"``, ``"L2 only"``, ``"L1+L2"``, ``"neither"``.

    Shared label so a forensics report can say how much safety
    behavior came from L1's per-turn check versus L2's incremental,
    windowed detection, without every call site re-deriving the same four
    branches. ``l1_flagged``/``l2_flagged`` are the caller's own "did this
    layer act" booleans (e.g. an L1 block, or an L2 action other than PASS)
    -- this function only names the combination, it doesn't compute it.
    """
    if l1_flagged and l2_flagged:
        return "L1+L2"
    if l1_flagged:
        return "L1 only"
    if l2_flagged:
        return "L2 only"
    return "neither"
