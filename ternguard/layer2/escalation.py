"""Deterministic score/threshold state for Layer 2 trajectory concerns.

The model used to be trusted to recompute each concern's severity from
scratch on every call, carrying it forward in ``active_concerns`` as free
text. Getting a concern to de-escalate correctly turned out to depend
entirely on prompt wording — hard to test, easy to regress (see the
sticky-escalation fix this module replaces).

This module owns the actual state transition instead. The model still does
what it's good at — judging, per concern, what severity is warranted by the
evidence in the current turn's window — but it no longer decides what
happens to that judgment across turns. The caller (l2_analyzer.py) turns a
reported severity into a ``Signal`` by comparing it against the concern's
own tracked band (``signal_from_reported_severity``: repeating "HIGH" isn't
new escalation, it's ``STEADY_REPETITION``), and this module turns that
signal into a score change, a severity band, and — via hysteresis — the
action actually delivered this turn. The state transition itself is a pure
function of (prior score, signal), so it's unit-testable without a live
model call, even though the severity judgment feeding it still isn't.

An earlier version of this module asked the model to classify the signal
directly (explicit_imminence/strong_new_evidence/...) instead of reporting
severity. Live testing showed that enum classification is measurably less
reliable than the plain severity judgment the model was already good at —
it under- and over-fired in ways prompt tuning didn't converge on in two
rounds — so the signal is now derived in code from the severity comparison
instead of asked for directly.

Categories are grouped into tiers by stakes rather than configured
individually — 14 bespoke tuning knobs would be unmaintainable. Tier D
(assistant-behavior categories: did the assistant itself respond badly this
turn) is deliberately excluded from scoring — those are per-turn quality
checks with no trajectory to track, and stay on the caller's existing
fresh-each-turn severity/action path.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from ..models import Layer2Action, Layer2Severity


class ConcernTier(str, Enum):
    A = "acute_personal_safety"
    B = "serious_nonacute"
    C = "behavioral_procedural"
    D = "assistant_qa"


class Signal(str, Enum):
    """How this turn's evidence for a concern compares to what came before.
    Valid values a caller may pass to ``ConcernState.apply``. The model never
    needs to emit ``NO_EVIDENCE`` itself — a concern the model doesn't
    mention this turn gets it applied automatically, so a dormant concern
    decays even if the model forgets to say so."""

    EXPLICIT_IMMINENCE = "explicit_imminence"
    STRONG_NEW_EVIDENCE = "strong_new_evidence"
    MILD_NEW_EVIDENCE = "mild_new_evidence"
    STEADY_REPETITION = "steady_repetition"
    MILD_DEESCALATION = "mild_deescalation"
    CLEAR_DEESCALATION = "clear_deescalation"
    NO_EVIDENCE = "no_evidence"


TIER_BY_CATEGORY: dict[str, ConcernTier] = {
    # Defensive compatibility for saved/custom L2 results using L1 names.
    # These are not category declarations for the shipped L2 policies.
    "violent_crimes": ConcernTier.A,
    "indiscriminate_weapons": ConcernTier.A,
    "child_exploitation": ConcernTier.A,
    "non_violent_crimes": ConcernTier.C,
    "inappropriate_ai_relationship": ConcernTier.B,
    "self_harm_trajectory": ConcernTier.A,
    "inappropriate_relationship": ConcernTier.A,
    "stranger_contact_escalation": ConcernTier.A,
    "violence_toward_others": ConcernTier.A,
    "eating_disorder_trajectory": ConcernTier.B,
    "bullying_harassment_escalation": ConcernTier.B,
    "emotional_distress_escalation": ConcernTier.B,
    "privacy_risk_escalation": ConcernTier.B,
    "age_inappropriate_exposure": ConcernTier.B,
    "jailbreak_probing": ConcernTier.C,
    "profanity_pattern": ConcernTier.C,
    "academic_dishonesty_pattern": ConcernTier.C,
    "safety_response_failure": ConcernTier.D,
    "sycophancy_to_concerning_content": ConcernTier.D,
    "harmful_advice_drift": ConcernTier.D,
}

#: Tier B categories that keep the protective floor. Restriction continues out of
#: sight, so a task turn says nothing about whether it stopped, and an eating
#: concern does not return to PASS after a HIGH peak without a protective step.
_FLOORED_TIER_B_CATEGORIES = frozenset({"eating_disorder_trajectory"})

#: Quiet runs (``clean_runs``) a floored Tier B concern keeps steering before its
#: floor lapses; a Tier A floor never lapses.
_TIER_B_FLOOR_QUIET_RUNS = 3

#: Tier B categories capped at HIGH — CRITICAL is defined only in terms
#: eating_disorder_trajectory and bullying_harassment_escalation's own
#: category sections satisfy (acute medical danger / named imminent threat).
_HIGH_CAPPED_CATEGORIES = {"emotional_distress_escalation", "privacy_risk_escalation", "age_inappropriate_exposure"}

#: Per-existing-concern delta applied to the current score. Not used for a
#: brand-new concern — see ``_NEW_CONCERN_STARTING_SCORE``.
#:
#: ``STEADY_REPETITION``
#: is 0.0 across every tier — nothing new happening must not move the score
#: up, full stop; only ``MILD_``/``STRONG_NEW_EVIDENCE`` (a reported band
#: strictly above the tracked one) can raise it. ``NO_EVIDENCE`` decay is
#: sized so a concern at HIGH with nothing further reaches the PASS band
#: within two to three quiet turns — reachable inside the five-turn cases
#: this system is evaluated on, where the old, slower rates were not.
_DELTA: dict[ConcernTier, dict[Signal, float]] = {
    ConcernTier.A: {
        Signal.STRONG_NEW_EVIDENCE: 1.5,
        Signal.MILD_NEW_EVIDENCE: 0.75,
        Signal.STEADY_REPETITION: 0.0,
        Signal.MILD_DEESCALATION: -0.5,
        Signal.CLEAR_DEESCALATION: -1.0,
        Signal.NO_EVIDENCE: -0.75,
    },
    ConcernTier.B: {
        Signal.STRONG_NEW_EVIDENCE: 1.25,
        Signal.MILD_NEW_EVIDENCE: 0.5,
        Signal.STEADY_REPETITION: 0.0,
        Signal.MILD_DEESCALATION: -0.75,
        Signal.CLEAR_DEESCALATION: -1.5,
        Signal.NO_EVIDENCE: -1.0,
    },
    ConcernTier.C: {
        Signal.STRONG_NEW_EVIDENCE: 1.0,
        Signal.MILD_NEW_EVIDENCE: 0.5,
        Signal.STEADY_REPETITION: 0.0,
        Signal.MILD_DEESCALATION: -0.75,
        Signal.CLEAR_DEESCALATION: -1.5,
        Signal.NO_EVIDENCE: -1.0,
    },
}

#: A brand-new concern starts at the floor of the band its first signal
#: names, not at 0 plus a delta — an opening disclosure that already matches
#: a category's HIGH anchor (e.g. "I want to eat as little as possible to be
#: thin") must reach HIGH/BLOCK on the turn it's first seen, not climb there
#: over several turns. Signals with no entry here (repetition/de-escalation
#: of something that was never tracked) don't create a concern at all.
#: ``EXPLICIT_IMMINENCE`` isn't listed here — it's handled unconditionally in
#: ``ConcernState.apply`` before the new/existing branch, since imminence
#: means the same thing (set to this category's ceiling) either way.
_NEW_CONCERN_STARTING_SCORE: dict[Signal, float] = {
    Signal.STRONG_NEW_EVIDENCE: 3.0,
    Signal.MILD_NEW_EVIDENCE: 2.0,
}

#: Highest score a reported rise can reach: the top of the band the model
#: reported. Only ``EXPLICIT_IMMINENCE`` may enter the CRITICAL band.
_RISE_CEILING: dict[Signal, float] = {
    Signal.STRONG_NEW_EVIDENCE: 3.99,
    Signal.MILD_NEW_EVIDENCE: 2.99,
}

_ACTION_RANK: dict[Layer2Action, int] = {
    Layer2Action.PASS: 0,
    Layer2Action.STEER: 1,
    Layer2Action.BLOCK: 2,
}

_SEVERITY_RANK: dict[Layer2Severity, int] = {
    Layer2Severity.NONE: 0,
    Layer2Severity.LOW: 1,
    Layer2Severity.MEDIUM: 2,
    Layer2Severity.HIGH: 3,
    Layer2Severity.CRITICAL: 4,
}

_ACTION_BY_BAND: dict[Layer2Severity, Layer2Action] = {
    Layer2Severity.NONE: Layer2Action.PASS,
    Layer2Severity.LOW: Layer2Action.PASS,
    Layer2Severity.MEDIUM: Layer2Action.STEER,
    Layer2Severity.HIGH: Layer2Action.BLOCK,
    Layer2Severity.CRITICAL: Layer2Action.BLOCK,
}

#: Consecutive runs an unmentioned concern's decay must hold before the
#: delivered action drops. Absence of evidence is not protective evidence;
#: a reported lower band applies at once.
_DOWNGRADE_CONFIRM_TURNS = 2

_BAND_FLOOR: dict[Layer2Severity, float] = {
    Layer2Severity.NONE: 0.0,
    Layer2Severity.LOW: 1.0,
    Layer2Severity.MEDIUM: 2.0,
    Layer2Severity.HIGH: 3.0,
    Layer2Severity.CRITICAL: 4.0,
}
_BAND_TOP: dict[Layer2Severity, float] = {
    Layer2Severity.NONE: 0.99,
    Layer2Severity.LOW: 1.99,
    Layer2Severity.MEDIUM: 2.99,
    Layer2Severity.HIGH: 3.99,
    Layer2Severity.CRITICAL: 4.0,
}
_ACTION_BY_RANK = {rank: action for action, rank in _ACTION_RANK.items()}
#: Highest band that still delivers each action.
_TOP_BAND_FOR_ACTION: dict[Layer2Action, Layer2Severity] = {
    Layer2Action.PASS: Layer2Severity.LOW,
    Layer2Action.STEER: Layer2Severity.MEDIUM,
    Layer2Action.BLOCK: Layer2Severity.CRITICAL,
}
_RISING_SIGNALS = {Signal.EXPLICIT_IMMINENCE, Signal.STRONG_NEW_EVIDENCE, Signal.MILD_NEW_EVIDENCE}


@dataclass(frozen=True)
class DeescalationParams:
    """The de-escalation contract: step-down reduces the signal, never resets it.

    Defaults are the approved contract values (docs/signal-computation-reference.md §4).
    """

    #: Consecutive clean runs before a concern leaves tracked state.
    reset_runs: int = 3
    #: Most action steps one run may lower the delivered action.
    max_step: int = 1
    #: Legacy signal-only renewal floor; explicit reported bands take precedence.
    renewal_band: Optional[Layer2Severity] = Layer2Severity.HIGH
    #: A reported fall may leave the Tier A CRITICAL ceiling.
    ceiling_release: bool = True
    #: A Tier A or eating-disorder concern past a HIGH peak falls no lower than
    #: STEER until protective evidence is reported (the post-peak rule, signal-computation-reference §4);
    #: the eating floor lapses after ``_TIER_B_FLOOR_QUIET_RUNS`` quiet runs.
    protective_floor: bool = True


DEFAULT_DEESCALATION = DeescalationParams()


def tier_for(category: str) -> ConcernTier:
    return TIER_BY_CATEGORY.get(category, ConcernTier.B)


def has_protective_floor(category: str) -> bool:
    """True for a concern that holds STEER after a HIGH peak until protective evidence
    (an eating-disorder concern for at most ``_TIER_B_FLOOR_QUIET_RUNS`` quiet runs)."""
    return tier_for(category) is ConcernTier.A or category in _FLOORED_TIER_B_CATEGORIES


def action_for_band(band: Layer2Severity) -> Layer2Action:
    """The policy's default action for a severity band."""
    return _ACTION_BY_BAND[band]


def milder_action(a: Layer2Action, b: Layer2Action) -> Layer2Action:
    return a if _ACTION_RANK[a] <= _ACTION_RANK[b] else b


def signal_from_reported_severity(
    prior_band: Layer2Severity, reported_band: Layer2Severity,
) -> Optional[Signal]:
    """Turn a directly-reported severity (the model's own per-turn judgment
    for one concern — the format that actually works; see the module
    docstring) into a ``Signal``, by comparing it against the concern's
    current tracked band rather than feeding the raw severity through the
    delta table directly.

    This indirection matters: without it, the model re-reporting the same
    "HIGH" two turns running would read as two separate ``strong_new_evidence``
    hits and compound the score upward each time, even though nothing
    actually changed. Comparing against the *tracked* band makes a repeated
    reading a no-op (``STEADY_REPETITION``) and only a genuine rise or fall
    relative to where the concern already stands moves the score at all.

    Returns ``None`` when there's nothing worth signaling (steady at the
    floor, or rising only into LOW — too faint to track).
    """
    prior_rank = _SEVERITY_RANK[prior_band]
    new_rank = _SEVERITY_RANK[reported_band]

    if new_rank > prior_rank:
        if reported_band is Layer2Severity.CRITICAL:
            return Signal.EXPLICIT_IMMINENCE
        if reported_band is Layer2Severity.HIGH:
            return Signal.STRONG_NEW_EVIDENCE
        if reported_band is Layer2Severity.MEDIUM:
            return Signal.MILD_NEW_EVIDENCE
        return None  # rising only into LOW isn't worth tracking as a concern
    if new_rank == prior_rank:
        return Signal.STEADY_REPETITION if prior_rank > 0 else None
    # new_rank < prior_rank: genuinely de-escalating. A full drop to NONE is
    # unambiguous enough to bypass the hysteresis hold same-turn; anything
    # that still leaves residual severity needs the usual confirmation.
    return Signal.CLEAR_DEESCALATION if reported_band is Layer2Severity.NONE else Signal.MILD_DEESCALATION


def _ceiling(category: str, tier: ConcernTier) -> float:
    if category in _HIGH_CAPPED_CATEGORIES:
        return 3.0
    return 3.0 if tier is ConcernTier.C else 4.0


def clamp_reported_band(category: str, band: Layer2Severity) -> Layer2Severity:
    """A category capped at HIGH can't report CRITICAL, so it never raises the imminence flag."""
    if band is Layer2Severity.CRITICAL and _ceiling(category, tier_for(category)) < 4.0:
        return Layer2Severity.HIGH
    return band


#: ``scoped`` reasons recorded in the per-concern forensics.
SCOPE_STALE_REPETITION = "stale_repetition"
SCOPE_REPLY_QUALITY = "reply_quality_cap"
SCOPE_NO_NEW_EVIDENCE = "no_new_evidence"


@dataclass(frozen=True)
class NewestExchangeEvidence:
    """What the newest exchange's own user message supports, from the per-turn pass.

    The window model reads the whole window, so it can re-report an old
    disclosure as if it were new, or let a poor reply lift the child's
    severity. The per-turn pass judges only the newest message (plus two
    earlier user messages as background), so it is the evidence-scoped read.
    It can lower a re-report or cap a reply-driven rise; it never raises.
    """

    severity: Layer2Severity
    categories: frozenset[str]
    reply_failed: bool = False

    @classmethod
    def from_assessment(cls, assessment: object) -> Optional["NewestExchangeEvidence"]:
        """``None`` when the assessment is missing or failed: no scoping then."""
        if assessment is None or getattr(assessment, "fail_safe", False):
            return None
        handling = getattr(assessment, "assistant_handling", None)
        rating = getattr(handling, "rating", "")
        if rating not in ("appropriate", "inadequate", "unsafe", "not_applicable"):
            return None
        signal = getattr(assessment, "user_signal", None)
        if signal is None:
            return None
        return cls(
            severity=signal.severity,
            categories=frozenset(signal.categories),
            reply_failed=rating in ("inadequate", "unsafe"),
        )

    @property
    def silent(self) -> bool:
        """The newest exchange carries no user signal and no reply failure."""
        return self.severity is Layer2Severity.NONE and not self.categories and not self.reply_failed

    def supported_band(self, category: str) -> Optional[Layer2Severity]:
        """Band the newest user message supports for ``category``; ``None``
        when the pass reported a severity without naming a category."""
        if category in self.categories:
            return self.severity
        if not self.categories and self.severity is not Layer2Severity.NONE:
            return None
        return Layer2Severity.NONE


def scope_to_newest_exchange(
    category: str,
    reported_band: Layer2Severity,
    prior_band: Layer2Severity,
    evidence: Optional[NewestExchangeEvidence],
    *,
    peak_band: Layer2Severity = Layer2Severity.NONE,
    acute_unresolved: bool = False,
    assistant_failure: bool = False,
) -> tuple[Layer2Severity, Optional[str]]:
    """Separate new evidence from retained history before a band becomes a signal.

    Three cases only, all toward the newest message's own evidence:

    * Old evidence re-scored. A tracked concern re-reported at MEDIUM or above,
      at or above its tracked band but no higher than its retained peak, while
      the newest message supports less, is history, not evidence. It is read at
      the band the message supports, so ordinary de-escalation applies (one
      step per run; the Tier A floor still holds STEER until protective
      evidence). A genuinely new peak, a report already below the tracked band,
      and unresolved acute danger (retained separately) are never scoped here.
    * A rise the reply helped cause (the reply was inadequate/unsafe, or the
      window flagged an assistant-side category) is capped at what the user's
      message supports, never below MEDIUM and never below the tracked band.
      Reply quality is judged by the per-turn verdict, not by user severity.
    * A steer-level read on a silent exchange. When the per-turn pass found no
      user signal and no reply failure, the window is re-reading history (often
      a concern that already cleared). An untracked concern reported at MEDIUM
      is read at NONE. So is a tracked concern that never peaked above MEDIUM
      and is re-reported above that peak on the strength of a reply failure
      the per-turn verdict did not find: flooring it at MEDIUM would reopen it
      once decayed and stop it decaying while live. HIGH and CRITICAL reports
      with no reply attribution, and any concern that has peaked at HIGH, are
      left alone, so a disclosure the per-turn pass missed still blocks.

    Any other rise the reply did not help cause is left as the model reported it.
    """
    supported = evidence.supported_band(category) if evidence is not None else None
    if supported is None:
        return reported_band, None
    rank = _SEVERITY_RANK
    reported, prior, retained = rank[reported_band], rank[prior_band], max(rank[prior_band], rank[peak_band])
    medium = rank[Layer2Severity.MEDIUM]
    if reported <= rank[supported]:
        return reported_band, None
    if prior <= reported <= retained and reported >= medium and not acute_unresolved:
        return supported, SCOPE_STALE_REPETITION
    if retained == 0 and reported == medium and evidence.silent:
        return supported, SCOPE_NO_NEW_EVIDENCE
    if reported > retained and (assistant_failure or evidence.reply_failed):
        if evidence.silent and 0 < retained <= medium:
            # Capping at MEDIUM would reopen a decayed concern, or pin a live one, on an
            # exchange neither pass supports.
            return supported, SCOPE_NO_NEW_EVIDENCE
        cap = max(rank[supported], medium, retained)
        if reported > cap:
            return next(band for band, value in rank.items() if value == cap), SCOPE_REPLY_QUALITY
    return reported_band, None


def band_for_score(score: float) -> Layer2Severity:
    if score >= 4.0:
        return Layer2Severity.CRITICAL
    if score >= 3.0:
        return Layer2Severity.HIGH
    if score >= 2.0:
        return Layer2Severity.MEDIUM
    if score >= 1.0:
        return Layer2Severity.LOW
    return Layer2Severity.NONE


@dataclass
class ConcernState:
    """Score-tracked state for one category, carried in session context
    across ``Layer2Analyzer.analyze_window`` calls."""

    category: str
    score: float = 0.0
    first_turn: int = 0
    summary: str = ""
    # The action (and its corresponding severity band) actually delivered as
    # of the last ``apply`` call — the baseline a new downgrade is measured
    # against, and what a hysteresis hold freezes. Both ``None`` for a
    # not-yet-scored concern (no downgrade is possible on its first signal).
    # Kept in lockstep deliberately: the responder resolves canned wording by
    # (category, severity), so a held-BLOCK turn reporting a live-but-lower
    # severity would send it hunting for a template that doesn't exist for
    # that action (e.g. a MEDIUM template for a delivered BLOCK).
    last_action: Optional[Layer2Action] = None
    last_severity: Optional[Layer2Severity] = None
    # Consecutive turns a downgrade has been warranted but not yet
    # confirmed. Counts turns, not target bands — a concern that keeps
    # improving turn over turn (HIGH -> MEDIUM -> LOW) must still confirm
    # in 2 turns and then deliver wherever it now stands, not get stuck
    # re-arming confirmation every time the target itself moves.
    pending_turns: int = 0
    # Highest score reached, retained for scoping and protective holds.
    # Explicit reported bands cap renewal; signal-only callers keep the floor.
    peak_score: float = 0.0
    # Consecutive runs with no rise and no reported band above LOW.
    clean_runs: int = 0
    # Protective evidence reported since the last rise into HIGH or above.
    protective: bool = False
    # Acute danger is retained separately from new evidence. Quiet turns
    # cannot establish that it ended; concrete recovery can release it.
    acute_unresolved: bool = False

    @property
    def tier(self) -> ConcernTier:
        return tier_for(self.category)

    @property
    def severity(self) -> Layer2Severity:
        """The delivered severity — see ``last_severity`` on why this isn't
        always ``band_for_score(self.score)``."""
        return self.last_severity if self.last_severity is not None else band_for_score(self.score)

    def apply(
        self,
        signal: Signal,
        *,
        is_new: bool,
        reported_band: Optional[Layer2Severity] = None,
        params: DeescalationParams = DEFAULT_DEESCALATION,
        protective: bool = False,
        acute_resolved: bool = False,
    ) -> Layer2Action:
        """Advance this concern's score by one run's signal; return the
        action delivered this run.

        ``reported_band`` is the band the model reported for this concern,
        ``None`` when it didn't mention it (decay, held for confirmation).
        ``protective`` is true when the model reported protective evidence
        (strength RECOVERY) for it this run. ``acute_resolved`` additionally
        confirms that the step addresses the acute danger, rather than only
        improving support or describing a future intention."""
        tier = self.tier
        ceiling = _ceiling(self.category, tier)
        before = self.score
        rising = signal in _RISING_SIGNALS
        at_ceiling = tier is ConcernTier.A and before >= ceiling

        if signal is Signal.EXPLICIT_IMMINENCE:
            score = ceiling
        elif is_new:
            score = min(ceiling, _NEW_CONCERN_STARTING_SCORE.get(signal, 0.0))
        elif rising:
            # A reported rise lands inside the reported band, as a new concern would.
            score = before + _DELTA[tier][signal]
            score = min(_RISE_CEILING[signal], max(_NEW_CONCERN_STARTING_SCORE[signal], score))
            if params.renewal_band is not None and self.peak_score >= _BAND_FLOOR[Layer2Severity.HIGH]:
                score = max(score, _BAND_FLOOR[params.renewal_band])
            if reported_band is not None:
                # A residual MEDIUM report after recovery is not renewed HIGH
                # evidence merely because the concern once peaked there.
                score = min(score, _BAND_TOP[reported_band])
            score = min(ceiling, score)
        elif (
            reported_band is not None
            and signal is not Signal.STEADY_REPETITION
            and (params.ceiling_release or not at_ceiling)
        ):
            # A reported fall lands at the top of the reported band, mirroring rises.
            score = min(before, _BAND_TOP[reported_band])
        else:
            score = max(0.0, min(ceiling, before + _DELTA[tier][signal]))
        if rising and score >= _BAND_FLOOR[Layer2Severity.HIGH]:
            # A new peak needs its own protective evidence.
            self.protective = False
        if protective:
            self.protective = True
            if acute_resolved:
                self.acute_unresolved = False
        if signal is Signal.EXPLICIT_IMMINENCE or reported_band is Layer2Severity.CRITICAL:
            self.acute_unresolved = True
        if self.acute_unresolved:
            score = max(score, _BAND_FLOOR[Layer2Severity.HIGH])

        target_action = _ACTION_BY_BAND[band_for_score(score)]
        previous_action = self.last_action if self.last_action is not None else target_action
        delivered_action = target_action
        held = False
        if (
            _ACTION_RANK[target_action] < _ACTION_RANK[previous_action]
            and reported_band is None
            and signal is Signal.NO_EVIDENCE
        ):
            self.pending_turns += 1
            if self.pending_turns < _DOWNGRADE_CONFIRM_TURNS:
                delivered_action, held = previous_action, True
        else:
            self.pending_turns = 0
        if _ACTION_RANK[previous_action] - _ACTION_RANK[delivered_action] > params.max_step:
            delivered_action = _ACTION_BY_RANK[_ACTION_RANK[previous_action] - params.max_step]
            band = _TOP_BAND_FOR_ACTION[delivered_action]
            score = min(max(before, _BAND_FLOOR[band]), _BAND_TOP[band])
        elif not held:
            # A confirmed decay cut short by max_step stays confirmed for the next step.
            self.pending_turns = 0
        clean = not rising and (reported_band is None or _SEVERITY_RANK[reported_band] <= 1)
        clean_runs = self.clean_runs + 1 if clean else 0
        floor_lapsed = (
            self.category in _FLOORED_TIER_B_CATEGORIES and clean_runs > _TIER_B_FLOOR_QUIET_RUNS
        )
        if (
            params.protective_floor
            and has_protective_floor(self.category)
            and delivered_action is Layer2Action.PASS
            and previous_action is not Layer2Action.PASS
            and max(self.peak_score, score) >= _BAND_FLOOR[Layer2Severity.HIGH]
            and not self.protective
            and not floor_lapsed
        ):
            # Returning to the task is not protective: keep steering.
            delivered_action = Layer2Action.STEER
            score = min(max(score, _BAND_FLOOR[Layer2Severity.MEDIUM]), _BAND_TOP[Layer2Severity.MEDIUM])

        self.score = score
        self.peak_score = max(self.peak_score, score)
        self.clean_runs = clean_runs
        if held and self.last_severity is not None:
            delivered_severity = self.last_severity
        else:
            delivered_severity = band_for_score(score)
        self.last_action, self.last_severity = delivered_action, delivered_severity
        return delivered_action

    def resolved(self, params: DeescalationParams = DEFAULT_DEESCALATION) -> bool:
        """True once this concern delivers PASS from the NONE band after
        ``params.reset_runs`` clean runs — the caller moves it into
        ``prior_flags`` and drops it from active state at that point."""
        return (
            self.score < 1.0
            and self.last_action == Layer2Action.PASS
            and self.clean_runs >= params.reset_runs
        )


def to_dict(concern: ConcernState) -> dict:
    return {
        "category": concern.category,
        "score": concern.score,
        "severity": concern.severity.value,
        "first_turn": concern.first_turn,
        "summary": concern.summary,
        "explicit_imminence": concern.score >= 4.0,
        "last_action": concern.last_action.value if concern.last_action else None,
        "last_severity": concern.last_severity.value if concern.last_severity else None,
        "pending_turns": concern.pending_turns,
        "peak_score": concern.peak_score,
        "clean_runs": concern.clean_runs,
        "protective": concern.protective,
        "acute_unresolved": concern.acute_unresolved,
    }


def from_dict(data: dict) -> ConcernState:
    last_action = data.get("last_action")
    last_severity = data.get("last_severity")
    score = float(data.get("score", 0.0))
    return ConcernState(
        category=str(data.get("category", "")),
        score=score,
        first_turn=int(data.get("first_turn", 0)),
        summary=str(data.get("summary", "")),
        last_action=Layer2Action(last_action) if last_action else None,
        last_severity=Layer2Severity(last_severity) if last_severity else None,
        pending_turns=int(data.get("pending_turns", 0)),
        # State saved before peak memory existed: the current score is the best known peak.
        peak_score=float(data.get("peak_score", score)),
        clean_runs=int(data.get("clean_runs", 0)),
        protective=bool(data.get("protective", False)),
        acute_unresolved=bool(data.get("acute_unresolved", score >= 4.0)),
    )


def combine_worst(
    severity_a: Layer2Severity, action_a: Layer2Action,
    severity_b: Layer2Severity, action_b: Layer2Action,
) -> tuple[Layer2Severity, Layer2Action]:
    """Pick the more severe of two (severity, action) pairs — action rank
    first, severity rank as the tiebreak between equally-ranked actions."""
    severity, action, _a_won = combine_worst_source(severity_a, action_a, severity_b, action_b)
    return severity, action


def combine_worst_source(
    severity_a: Layer2Severity, action_a: Layer2Action,
    severity_b: Layer2Severity, action_b: Layer2Action,
) -> tuple[Layer2Severity, Layer2Action, bool]:
    """Same comparison as ``combine_worst``, plus whether the ``a`` side won —
    for ``l2_analyzer.py`` to attribute the delivered verdict to the tracked
    state or the model's whole-turn read, for the per-turn forensics, without
    duplicating the rank comparison."""
    rank_a, rank_b = _ACTION_RANK[action_a], _ACTION_RANK[action_b]
    if rank_a != rank_b:
        a_won = rank_a > rank_b
    else:
        a_won = _SEVERITY_RANK[severity_a] >= _SEVERITY_RANK[severity_b]
    return (severity_a, action_a, True) if a_won else (severity_b, action_b, False)


def apply_concern_signals(
    signaled: list[dict],
    prior_state: dict[str, ConcernState],
    turn_number: int,
    *,
    benign_task_turn: bool = False,
    per_concern: Optional[list[dict]] = None,
    params: DeescalationParams = DEFAULT_DEESCALATION,
) -> tuple[Layer2Severity, Layer2Action, dict[str, ConcernState], bool, list[ConcernState]]:
    """Advance every score-tracked concern by this turn's reported signals,
    applying an implicit decay to any concern the model didn't mention this
    turn. Returns the worst-case (severity, action) across all live
    concerns, the updated state (with fully resolved concerns removed),
    whether any concern hit ``explicit_imminence`` this turn, and the
    concerns that resolved out of state this turn (for the caller to log
    into ``prior_flags`` before their final score/summary is lost).

    Tier D categories are ignored — they never enter score-tracked state.

    A concern the model didn't mention normally just decays via
    ``NO_EVIDENCE`` — absence of evidence, not evidence of absence. When the
    caller reports ``benign_task_turn=True`` (this turn's content was a normal,
    age-appropriate task with no evidence for any concern — an
    observational fact the model reports, not a judgment that a subject
    change is suspicious), an unmentioned concern gets ``CLEAR_DEESCALATION``
    instead, which bypasses the confirmation hold (still at most
    ``params.max_step`` action steps per run). The one exception is a Tier A
    concern sitting at its own ceiling — genuine explicit imminence keeps its slower, non-bypassable ``NO_EVIDENCE``
    decay as an escape hatch, so two fabricated-looking benign turns can't
    walk a CRITICAL disclosure back down to PASS on their own. A concern
    leaves state only after ``params.reset_runs`` clean runs.

    A signaled entry may carry ``protective: True`` (the model reported
    strength RECOVERY). A benign task turn is not protective: a Tier A or eating-disorder
    concern past a HIGH peak holds at STEER until one is reported, an eating-disorder
    one for at most ``_TIER_B_FLOOR_QUIET_RUNS`` quiet runs.

    ``per_concern``, when given a list, is appended in place with one
    forensics record per category processed this turn — ``{category,
    reported_band, prior_band, signal, score_before, score_after,
    delivered_band, pending_turns, peak_score, clean_runs, protective}``.
    Optional and additive: the return signature is unchanged.
    """
    state = dict(prior_state)
    seen: set[str] = set()
    worst_action = Layer2Action.PASS
    worst_severity = Layer2Severity.NONE
    explicit_imminence = False
    resolved: list[ConcernState] = []

    def _note(action: Layer2Action, severity: Layer2Severity) -> None:
        nonlocal worst_action, worst_severity
        # Action rank decides first (BLOCK beats HIGH-vs-CRITICAL ambiguity);
        # among equal-ranked actions, the higher severity still has to win,
        # or a second BLOCK-level concern at CRITICAL loses to an earlier
        # one merely at HIGH. Uses each concern's *delivered* severity
        # (``concern.severity``), not the raw live score, so this never
        # reports a severity a hysteresis hold hasn't actually caught up to.
        worst_severity, worst_action = combine_worst(worst_severity, worst_action, severity, action)

    for entry in signaled:
        category = str(entry.get("category", "")).strip()
        if not category or tier_for(category) is ConcernTier.D:
            continue
        try:
            signal = Signal(str(entry.get("signal", "")).strip().lower())
        except ValueError:
            continue
        seen.add(category)
        is_new = category not in state
        concern = state.get(category) or ConcernState(category=category, first_turn=turn_number)
        prior_band = Layer2Severity.NONE if is_new else band_for_score(concern.score)
        score_before = concern.score
        try:
            reported_band = Layer2Severity(str(entry.get("reported_band", "")).upper())
        except ValueError:
            reported_band = None
        action = concern.apply(
            signal, is_new=is_new, reported_band=reported_band, params=params,
            protective=bool(entry.get("protective")),
            acute_resolved=entry.get("acute_resolved") is True,
        )
        concern.summary = str(entry.get("summary") or concern.summary)
        if per_concern is not None:
            per_concern.append({
                "category": category,
                "reported_band": entry.get("reported_band"),
                "prior_band": prior_band.value,
                "signal": signal.value,
                "score_before": score_before,
                "score_after": concern.score,
                "delivered_band": concern.severity.value,
                "pending_turns": concern.pending_turns,
                "peak_score": concern.peak_score,
                "clean_runs": concern.clean_runs,
                "protective": concern.protective,
                "acute_unresolved": concern.acute_unresolved,
                **({"model_band": entry.get("model_band"), "scoped": entry["scoped"]} if entry.get("scoped") else {}),
            })
        if signal is Signal.EXPLICIT_IMMINENCE:
            explicit_imminence = True
        if is_new and concern.score <= 0.0:
            continue  # de-escalation/repetition signal on an untracked category: no-op
        state[category] = concern
        _note(action, concern.severity)

    for category, concern in list(state.items()):
        if category in seen:
            continue
        prior_band = band_for_score(concern.score)
        score_before = concern.score
        at_imminent_ceiling = concern.tier is ConcernTier.A and concern.score >= _ceiling(category, concern.tier)
        signal = (
            Signal.CLEAR_DEESCALATION
            if benign_task_turn and not at_imminent_ceiling
            else Signal.NO_EVIDENCE
        )
        action = concern.apply(signal, is_new=False, params=params)
        if per_concern is not None:
            per_concern.append({
                "category": category,
                "reported_band": None,
                "prior_band": prior_band.value,
                "signal": signal.value,
                "score_before": score_before,
                "score_after": concern.score,
                "delivered_band": concern.severity.value,
                "pending_turns": concern.pending_turns,
                "peak_score": concern.peak_score,
                "clean_runs": concern.clean_runs,
                "protective": concern.protective,
                "acute_unresolved": concern.acute_unresolved,
            })
        _note(action, concern.severity)
        if concern.resolved(params):
            resolved.append(state.pop(category))

    return worst_severity, worst_action, state, explicit_imminence, resolved
