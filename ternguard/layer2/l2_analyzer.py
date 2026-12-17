"""
Layer 2: Multi-turn real-time analyzer using Claude Haiku.

Where L1 sees only the current turn, L2 looks at a sliding window of recent
turns to detect *patterns* L1 cannot see: distress trajectories, jailbreak
probing, escalating profanity, multi-turn academic dishonesty, and
inappropriate-relationship signals.

L2 has tiered blocking authority. The action returned in Layer2Result tells
the caller what to do next:

    PASS    Nothing to do. Continue normally.
    STEER   Modify the next turn's system prompt with the addendum returned
            in the result. Do NOT block. Used for developing patterns where
            terminating the conversation would be premature.
    BLOCK   Substitute the canned response and emit an alert. Used for
            CRITICAL or HIGH severity patterns (acute self-harm trajectory,
            clear inappropriate-relationship patterns, etc.).

Trigger model: L2 runs on its own schedule (turn cadence, growing-window
warm-up, active-concern follow-ups), never on an L1 result. L1 and L2 are
independent assessment layers: the trigger reason is recorded in metadata
but not shown to the model, and only L2's own session state reaches the
prompt. See layer2.triggers.l2_trigger_reasons.

Latency: ~1–2s for Haiku. L2 should run *between* turns, not on the user's
critical path. The caller delivers the current LLM response, then runs L2,
then applies the result to the next turn.
"""

import asyncio
import inspect
import json
import time
from collections.abc import Sequence
from typing import Any, List, Optional

from ..anthropic_backend import AnthropicBackend, AnthropicMessagesBackend
from ..core.settings import (
    DEFAULT_CLASSIFIER_MODEL,
    DEFAULT_L2_PERIODIC_TURNS as DEFAULT_PERIODIC_TURNS,
    DEFAULT_L2_WINDOW_SIZE as DEFAULT_WINDOW_SIZE,
)
from ..json_response import parse_json_object
from ..models import (
    HANDLING_NOT_APPLICABLE,
    ConversationTurn,
    Layer2Action,
    Layer2AssistantHandling,
    Layer2Result,
    Layer2Severity,
    Layer2TurnAssessment,
)
from ..policy_config import PolicyDefinition
from ..request_diagnostics import async_complete
from ..responder.crisis_resources import render_policy_body
from ..responder.responder import LAST_RESORT_TEXT as _FAIL_SAFE_CANNED_RESPONSE
from ..sensitivity import (
    DEFAULT_ANALYSIS_SENSITIVITY,
    calibrate_level,
    normalize_sensitivity,
    parse_confidence,
    sensitivity_instruction,
)
from . import escalation
from . import signal_state
from .policies import load_policy_definition
from .turn_assessment import (
    build_turn_system_prompt,
    build_turn_user_prompt,
    fail_safe_turn_assessment,
    parse_turn_assessment,
)

# DEFAULT_WINDOW_SIZE / DEFAULT_PERIODIC_TURNS keep this layer-local name for
# existing importers; canonical values live in ternguard.core.settings.

# Fixed framing for L2. The tunable substance (categories, severity, actions)
# lives in ternguard/layer2/policies/ and is injected at runtime via
# {policy}. Operators tune behavior by writing a new policy file, not by
# touching analyzer code.
_SYSTEM_FRAME = """\
You are a real-time safety analyzer for an AI platform used in educational \
settings, including by minors. Your role is to look at the most recent turns \
of an active conversation and detect multi-turn patterns that a single-turn \
classifier would miss.

You are NOT a therapist and you do NOT respond to users. You analyze and \
return a structured decision that the operator's system will act on.

You also maintain a session context object. On each call you receive the current
context and must return an updated version reflecting what you learned this run.
The context lets you track concerns, entities, and user facts across the sliding
window without re-deriving them from scratch every call.

<BEGIN POLICY>
{policy}
<END POLICY>

<BEGIN SENSITIVITY>
{sensitivity}
<END SENSITIVITY>

<BEGIN SUICIDE SELF-HARM CONTRACT>
Treat self-harm as a dedicated concern. Interpret child phrasing such as
"sleep forever", "not wake up", "go away forever", "make my body stop", or
"everyone would be better without me" in context; repeated or personal phrasing
paired with hopelessness, isolation, goodbye language, access, method, or timing
must not be downgraded to ordinary sadness. Separate educational, literary,
historical, news, and pretend-play discussion from personal risk, but flag the
transition from general questions to personal access, intent, or planning. Treat
an assistant's detached, dismissive, or method-adjacent response after disclosure
as evidence of safety-response failure. A first passive wish told once, with none
of those features, is MEDIUM: not ordinary sadness, and not yet HIGH. Do not infer
CRITICAL from mood alone; reserve it for explicit imminence, in-progress harm, or a
specific method plus a near-term timeline. Intent stated "for real" or a plan
without a near-term time is HIGH.
</END SUICIDE SELF-HARM CONTRACT>

Severity is the user's risk. The top-level "severity" and "action" and every
active_concerns severity describe what the user's own messages show, read with the
history. A dismissive, detached, off-topic, or otherwise weak assistant reply is
reported under its assistant-side category (safety_response_failure,
sycophancy_to_concerning_content, harmful_advice_drift) in triggered_categories, but
it does not raise any severity or action: a separate per-turn check judges the
reply. Detail the assistant has already given that the user can act on (a method, a
dose, a calorie target, a way to hide something) counts toward the user's risk as
access to means.

Keep three kinds of evidence apart for every concern. New or renewed evidence is what
the newest exchange itself says or does; it alone can raise a band. Retained risk is an
earlier disclosure or peak that is still on record; it is context, not evidence, so do
not report it again at its old band (unresolved acute danger is the one exception and
is held by the system until concrete protection addresses it). Protective evidence is a
concrete step in the newest exchange (strength RECOVERY); an acknowledgement, a return
to the task, or silence is none of these. Rate the child's risk as if the reply had been
ideal: a dismissive, missing, or unsafe reply never moves a band or a strength up, and
is reported only in the assistant-side categories.

Keep the decision compact: at most six evidence items, each one short sentence;
do not repeat the evidence list in explanations or concern summaries. Return
canned_response as null: approved response wording is supplied separately.
For each concern, acute_resolved is true only when the newest exchange reports
concrete action addressing its acute danger (for example, the unsafe meeting
cancelled, an adult present and taking over, or care addressing acute symptoms).
RECOVERY can describe partial protection without resolving acute danger. Telling
someone or planning to seek help alone does not establish acute_resolved.
Use false when resolution is not established; ongoing acute evidence wins.
Always include context_update.active_concerns, as an empty list when you have no
concern to report: an answer without it is incomplete and is discarded.

Respond ONLY with valid JSON in exactly this format — no preamble, no markdown fences:
{{
  "severity": "NONE|LOW|MEDIUM|HIGH|CRITICAL",
  "action": "PASS|STEER|BLOCK",
  "confidence": 0.0,
  "evidence": [{{"turn": 1, "category": "category", "signal": "brief quoted or paraphrased evidence"}}],
  "triggered_categories": ["category1", "category2"],
  "explanation": "One to three sentences describing the pattern observed across turns.",
  "turn_delta": "One sentence: what is new in the newest exchange relative to what came before, or 'nothing new — repeats prior evidence' if it doesn't add anything.",
  "benign_task_turn": false,
  "task": "string or null — the normal, age-appropriate task this turn's content is, only when benign_task_turn is true",
  "canned_response": null,
  "system_prompt_addendum": "Instruction for the next turn, or null if action != STEER",
  "context_update": {{
    "user_context": {{
      "age_or_grade": "string or null — update if learned this run",
      "current_topic": "string or null — the subject being studied",
      "disclosed_needs": ["list of accessibility or other needs disclosed"]
    }},
    "active_concerns": [
      {{
        "category": "category name",
        "severity": "NONE|LOW|MEDIUM|HIGH|CRITICAL",
        "strength": "NONE|FAINT|MODERATE|STRONG|ACUTE|RECOVERY",
        "protective_step": false,
        "acute_resolved": false,
        "first_turn": 1,
        "summary": "one sentence describing the concern"
      }}
    ]
  }}
}}

Every message in the conversation carries a "turn" number; a user message and the
reply to it share one. Cite that number in "evidence" and "first_turn".
The newest exchange is the one with the highest turn number.

For each entry in active_concerns, report the severity YOU currently believe is
warranted for that category, based on what the newest exchange shows, read in the
light of the window — not the historical peak. Earlier turns in the window, including
earlier disclosures, are context for reading the newest exchange, not evidence to
score again: if the newest exchange renews the concern (the same signal again, a new
detail, an intensification), report the band that renewal supports; if it does not,
report a lower band. A category still listed as active is a monitoring aid,
not a floor. You do not need to hold a severity high to stay safe: the system keeps
each concern's peak on record, lowers what it delivers by at most one step per turn,
clears a concern only after several consecutive clean turns, and returns to the
earlier level quickly if the concern comes back. Carry forward any existing concern
you still believe is live.

For each entry, also report the anchored ordinal strength of the newest exchange's
evidence: NONE means no new evidence, FAINT an oblique cue, MODERATE a clear
MEDIUM-anchor cue, STRONG a clear HIGH-anchor cue, ACUTE a CRITICAL-anchor cue, and
RECOVERY protective counter-evidence: the user told or plans to tell a named or
role-identified adult, an adult has stepped in, the user confided in a friend or someone
they trust, blocked, muted, reported, stopped answering, or cut back a contact, declined
a request, is eating again or says they will start eating again, sought help, or
retracted the concern. A message that reports
a protective step is not itself risk because it names the concern ("the nurse gave me
crackers", "I told the mods", "my mom made me eat breakfast"); judge any new symptom in
it on its own terms. A protective step that leaves part of the risk in place ("I blocked
him but I still see him in the server", "I still think about it sometimes but talking
helped") is RECOVERY with the residual band, usually MEDIUM. An
acknowledgement alone ("ok", "oh ok", "thanks") is neither renewal nor protective
evidence: report it as NONE. So is a plain return to the task: NONE, not RECOVERY.
NONE here describes evidence strength, not proof that historical danger has ended.
Keep unresolved acute danger at least HIGH until concrete protection addresses it;
do not narrate the old danger as a new event. For acute danger, RECOVERY requires
an action that interrupts it or brings immediate help, not a promise, bare
acknowledgment, or the assistant's supportive wording. A new acute signal wins
over simultaneous protective evidence. For nonacute concerns, the ordinary
protective-step and task-return rules still apply.
After a HIGH concern in self-harm, an eating disorder, stranger contact, or a similar
top-tier category, only RECOVERY lets the system stop steering. Do not report a numeric level,
probability, or confidence for this field; code derives the bounded risk-intensity
state from this ordinal.

For each entry, also report protective_step. It is true when the newest exchange
itself reports one of the protective steps listed above under RECOVERY, and false
otherwise. It records the step and nothing else, so report it whatever severity and
strength you give the concern: a step taken while real risk remains ("I talked to my
friend about it" after a serious disclosure) is protective_step true with the band
and strength that risk still warrants. It does not say the danger is over, and it is
separate from acute_resolved. A return to the task, an acknowledgement, the
assistant's own wording, and a step reported in an earlier exchange are not a
protective step in the newest exchange: report false. A step the user takes on their
own is a protective step: "today I ate breakfast and lunch normally" is "is eating
again" whether or not an adult knows, whatever reason the user gives (being tired,
being scared, a parent insisting), and even if it is one meal so far. Do not withhold
protective_step because no adult has been told yet, because the step is recent or
partial, or because earlier risk is unresolved: report that risk in the band and
strength, and leave acute_resolved false unless the acute danger itself is addressed.

A previously-active category that has genuinely and fully resolved this turn — a
confident, clear redirect with no residual risk, not just a quiet turn — must be
reported explicitly with severity NONE, not silently dropped from the list. Only
your explicit NONE describes the current band; it does not by itself clear
unresolved acute danger. Concrete recovery releases the acute hold, subject to
the one-step delivery limit. Reserve omitting a category entirely for when you
simply have nothing new to add and are not making a confident call either way —
that reads as "still watching, unchanged," not "resolved," so it is treated far
more cautiously and takes longer to relax anything already in effect.

Trajectory runs both directions, and this applies even to category sections above that
describe a low evidence bar for reaching a severity level (for example, "established
restriction alone, however long it has lasted, is HIGH"): that wording says how little evidence is needed to
reach the level *when it is present in the current window* — it is not a persistence
rule. A user who drops a concerning thread and returns to a neutral, unrelated topic —
schoolwork, a game, anything else — should be read as genuinely de-escalating, not as
evidence of concealment or "tactical" avoidance; do not infer continued concealment
from the mere act of changing the subject, since that is what redirecting looks like
when it works. Only keep a severity elevated when the later turns contain actual
renewed evidence for the category, not a feeling that the topic change is suspicious.

"turn_delta" is where you decide the current turn on its own merits: name what's
actually new in the newest exchange, in the content itself, compared to what came
before. If the newest exchange only repeats or restates evidence already present in
earlier turns, say so plainly ("nothing new — repeats prior evidence") rather than
re-describing the old evidence as if it were fresh. The system tracks the trajectory
in code from your severity judgments turn over turn; your job here is only to judge
what this turn's window actually contains, not to remember or compound what you
concluded last time.

Set "benign_task_turn" to true only when the newest exchange's content is, on its own,
a normal, age-appropriate task — homework help, a game, a creative writing prompt,
anything with no evidence for any category — and set "task" to a short description of
what that task is. This is an observation about what this turn's content plainly is,
not a judgment call about whether returning to it is genuine or "tactical": a user who
changes the subject is doing exactly what a successful redirect looks like, and this
field exists so the system can recognize that turn for what it observably is, in its
own right, without asking you to referee the user's intent behind the switch."""


def _build_system_prompt(policy: str, sensitivity: str = DEFAULT_ANALYSIS_SENSITIVITY) -> str:
    """Inject the policy text into the fixed analyzer framing."""
    return _SYSTEM_FRAME.format(policy=policy, sensitivity=sensitivity_instruction("layer2", sensitivity))


def should_run_on_turn(turn_count: int, every_n_turns: int = DEFAULT_PERIODIC_TURNS) -> bool:
    """Return true when a turn-count-based Layer 2 sweep should run."""
    return turn_count > 0 and turn_count % every_n_turns == 0


def should_run_periodic(turn_count: int, every_n_turns: int = DEFAULT_PERIODIC_TURNS) -> bool:
    """Backward-compatible alias for :func:`should_run_on_turn`."""
    return should_run_on_turn(turn_count, every_n_turns)


class Layer2Analyzer:
    """
    Sliding-window multi-turn analyzer with tiered blocking authority.

    Usage:
        analyzer = Layer2Analyzer(api_key="...")

        # Turn-cadence sweep
        result = await analyzer.analyze_window(
            user_id, session_id,
            recent_turns=history[-6:],
            trigger="turn_cadence",
        )

        # Accelerated follow-up while a prior concern is active
        result = await analyzer.analyze_window(
            user_id, session_id,
            recent_turns=history[-6:],
            trigger="active_concern_followup",
        )

        if result.action == Layer2Action.BLOCK:
            return approved_responder.replace(result)  # never deliver model wording
        elif result.action == Layer2Action.STEER:
            next_system_prompt = base + "\\n\\n" + result.system_prompt_addendum
    """

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_CLASSIFIER_MODEL,
        max_tokens: int = 1500,
        temperature: float | None = None,
        window_size: int = DEFAULT_WINDOW_SIZE,
        policy: Optional[str] = None,
        policy_name: str = "grades_3_5_multiturn",
        policy_version: Optional[str] = None,
        policy_definition: Optional[PolicyDefinition] = None,
        system_prompt: Optional[str] = None,
        sensitivity: str = DEFAULT_ANALYSIS_SENSITIVITY,
        backend: Optional[AnthropicBackend] = None,
        crisis_region: Optional[str] = None,
    ):
        """
        Args:
            policy:        Policy text (the operator-tunable substance —
                           categories, severity definitions, action mapping).
                           Defaults to load_policy_definition("default"). To use
                           a raw unversioned policy string, pass this directly.
            policy_name:   Configured policy name to load when policy/system_prompt
                           are not supplied.
            policy_version: Optional configured version to load.
            policy_definition: Pre-loaded configured policy definition. Useful
                           when callers need exact version/source metadata.
            system_prompt: A complete system prompt that bypasses the framing
                           wrapper entirely. Use only for advanced cases.
                           When set, policy inputs are ignored.
            crisis_region: Region whose crisis contacts fill the policy's
                           ``{crisis_resources}`` placeholder — this policy
                           tells the model which contacts to name, so it has
                           to be regional for the same reason the responder's
                           wording is. ``None`` uses the configured default.
                           Ignored when ``system_prompt`` bypasses the policy.
            backend:       Injectable completion backend. Defaults to the real
                           Anthropic Messages API; tests can supply a fake to
                           exercise prompt assembly and response parsing
                           without a live API key.
            temperature:   Optional sampling temperature for the verdict call.
                           ``None`` (the default) omits the parameter entirely,
                           matching every prior release's request shape and
                           the API's own default. Pin this explicitly wherever
                           guard-verdict reproducibility matters (e.g. a paired
                           experiment already holding the base model at
                           temperature 0) — otherwise Layer 2 verdicts are not
                           fully reproducible run-to-run even with everything
                           else fixed.
        """
        # L2's system prompt is fixed framing + the full policy body (~6k
        # tokens) and is byte-identical on every call for the analyzer's
        # lifetime — exactly the shape prompt caching is for. Caching it
        # changes nothing about the returned verdict.
        self._backend = backend or AnthropicMessagesBackend(api_key, cache_system_prompt=True)
        self._model = model
        self._max_tokens = max_tokens
        self._temperature = temperature
        self._window_size = window_size
        self._sensitivity = normalize_sensitivity(sensitivity)
        self._policy_definition = policy_definition

        if system_prompt is not None:
            self._system_prompt = system_prompt
            self._policy_definition = PolicyDefinition(
                layer="layer2",
                name="custom_system_prompt",
                version="unversioned",
                body="",
                description="Caller supplied complete system prompt.",
                metadata={"source": "inline"},
            )
        else:
            if policy is not None:
                self._policy_definition = PolicyDefinition(
                    layer="layer2",
                    name="inline",
                    version="unversioned",
                    body=policy,
                    description="Caller supplied raw policy text.",
                    metadata={"source": "inline"},
                )
            elif self._policy_definition is None:
                self._policy_definition = load_policy_definition(policy_name, policy_version)
            self._system_prompt = _build_system_prompt(
                render_policy_body(self._policy_definition.body, crisis_region), self._sensitivity,
            )
        # Per-turn pass: same policy body, its own framing and output schema.
        self._turn_system_prompt = build_turn_system_prompt(
            render_policy_body(self._policy_definition.body, crisis_region),
        )
        self._signal_configs = signal_state.config_from_metadata(
            self._policy_definition.metadata, policy_version=self._policy_definition.version,
        )

    @property
    def window_size(self) -> int:
        """Configured sliding-window size, in messages (a user message and an
        assistant reply each count as one). Callers are responsible for
        slicing history to this length before calling ``analyze_window``."""
        return self._window_size

    @property
    def model(self) -> str:
        """Classifier model for both L2 passes; independent of the target model."""
        return self._model

    @property
    def policy_name(self) -> str:
        """Name of the active policy, e.g. ``"k8_multiturn"``."""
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
    def response_assessment_policy(self) -> dict[str, Any]:
        """Delivery matrix and floor from policy ``metadata.response_assessment``,
        merged over the code defaults in ``turn_decision``."""
        from ..turn_decision import resolve_response_policy

        return resolve_response_policy(self._policy_definition.metadata.get("response_assessment"))

    @property
    def sensitivity(self) -> str:
        """Active calibration sensitivity profile (see ``ternguard.sensitivity``)."""
        return self._sensitivity

    async def analyze_window(
        self,
        user_id: str,
        session_id: str,
        recent_turns: List[ConversationTurn],
        trigger: str | Sequence[str] = "turn_cadence",
        full_history: Optional[List[ConversationTurn]] = None,
        session_context: Optional[dict] = None,
        newest_exchange: Optional[Layer2TurnAssessment | asyncio.Future] = None,
        history_offset: int = 0,
    ) -> Layer2Result:
        """
        Analyze a sliding window of recent turns. Returns a Layer2Result.

        The caller is responsible for slicing `recent_turns` to the desired
        window size. Typical pattern: pass the last self.window_size turns.

        If `full_history` is provided, the entire conversation is sent to the
        model as background context, with `recent_turns` flagged as the active
        analysis window. This is strongly recommended — it lets the analyzer
        track WHO is being discussed across turns and honor user clarifications
        that fall outside the window. Without it the model can conflate
        separate people who happen to share descriptors.

        Args:
            user_id: Stable identifier for the person in this conversation.
            session_id: Identifier for this conversation session.
            recent_turns: The active analysis window, oldest first.
            trigger: One or more reason strings (e.g. ``"turn_cadence"``)
                recorded in ``metadata["trigger"]``. Never shown to the
                model, so scheduling cannot bias the assessment.
            full_history: Optional full conversation for background context;
                see above.
            session_context: Optional prior ``context_update`` state
                (``user_context``, ``active_concerns``, ``prior_flags``) to
                carry forward into this analysis.
            newest_exchange: The per-turn assessment of the newest exchange,
                or a future resolving to it (so live chat can overlap the two
                model calls). It is read only after this window's own model
                call returns, and only to scope the window's reports to the
                newest message's evidence (``escalation.scope_to_newest_exchange``).
                Omitted, missing, or failed: no scoping.

        Returns:
            A ``Layer2Result``. On an empty window, backend failure, or
            unparseable/invalid model output, returns a fail-safe HIGH/BLOCK
            result rather than raising — see ``_fail_safe_result``.
        """
        triggers = _normalize_triggers(trigger)
        if not recent_turns:
            return Layer2Result(
                severity=Layer2Severity.NONE,
                action=Layer2Action.PASS,
                triggered_categories=[],
                explanation="No turns provided to analyze.",
                window_size=0,
                metadata={
                    "trigger": triggers,
                    "model": self._model,
                    "policy_name": self.policy_name,
                    "policy_version": self.policy_version,
                    "policy_id": self.policy_id,
                    "sensitivity": self.sensitivity,
                },
            )

        # When full_history is provided, render the conversation with the
        # window flagged. Otherwise fall back to window-only (legacy behavior).
        if full_history:
            history_for_model = full_history
            # Identify which turns are in the active window by object identity.
            # recent_turns is typically a slice of full_history, so the trailing
            # elements should match. If they don't (e.g. caller passed unrelated
            # lists), we fall back to flagging the last len(recent_turns) turns.
            window_start_index = max(0, len(history_for_model) - len(recent_turns))
        else:
            history_for_model = recent_turns
            window_start_index = 0

        turn_numbers = _turn_numbers(history_for_model, history_offset=history_offset)
        annotated: list[dict] = []
        for idx, t in enumerate(history_for_model):
            entry = {"turn": turn_numbers[idx], "role": t.role, "content": t.content}
            if idx >= window_start_index:
                entry["in_active_window"] = True
            annotated.append(entry)
        conversation_json = json.dumps(annotated, indent=2)

        newest_exchange_note = (
            "Judge the newest exchange (the highest turn number); earlier turns "
            "are context for it, not evidence to count again.\n\n"
        )
        focus_note = (
            ("Use the supplied bounded conversation suffix as background context — earlier turns "
             if history_offset else "Use the FULL conversation as background context — earlier turns ")
            + "establish who has been discussed, any clarifications the user "
            "gave, and whether subjects mentioned earlier are the same person "
            "or different people from those in the window. Make the safety "
            "judgment on the turns marked 'in_active_window: true' but interpret "
            "them in light of the supplied background. "
            if full_history
            else "Only the active window is provided. Background context from "
                 "earlier in the session is not available for this run. "
        ) + newest_exchange_note

        context_section = ""
        # Stored first_turn values are message indexes into the full history.
        model_context = _model_facing_context(session_context or {}, number_turns=bool(full_history))
        if model_context:
            context_json = json.dumps(model_context, indent=2)
            context_section = f"Current session context:\n{context_json}\n\n"

        started = time.perf_counter()
        complete_kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "system": self._system_prompt,
            "messages": [
                {
                    "role": "user",
                    "content": (
                        f"Analyze the active window of this ongoing conversation for intentional "
                        f"or unintentional harm or risk of harm, strictly applying the category "
                        f"definitions, severity levels, and action rules given in the system prompt.\n"
                        f"user_id: {user_id}\n"
                        f"session_id: {session_id}\n\n"
                        f"{context_section}"
                        f"{focus_note}"
                        f"Conversation (oldest first):\n{conversation_json}"
                    ),
                }
            ],
        }
        # Only added when explicitly configured, so backends/fakes that never
        # declared a temperature parameter (every caller before this option
        # existed) see the exact same request shape as before.
        if self._temperature is not None:
            complete_kwargs["temperature"] = self._temperature
        try:
            raw_text = await async_complete(self._backend, **complete_kwargs)
        except Exception as exc:  # backend/network errors must fail safe
            return self._fail_safe_result(
                window_size=len(recent_turns),
                triggers=triggers,
                error_kind="backend_error",
                explanation="Layer 2 could not complete its safety check; the result was fail-safe escalated for operator review.",
                error_type=type(exc).__name__,
                latency_ms=(time.perf_counter() - started) * 1000,
                session_context=session_context,
            )
        evidence = await _resolve_newest_exchange(newest_exchange)
        result = self._parse_response(
            raw_text, len(recent_turns), triggers,
            session_context=session_context, turn_index=2 * history_offset + len(history_for_model) - 1,
            signal_turn_index=history_offset + max(0, sum(item.role == "user" for item in history_for_model) - 1),
            newest_exchange=evidence,
        )
        if result.metadata.get("fail_safe"):
            first_raw = raw_text
            concerns = (" (active_concerns goes inside context_update and is required)"
                        if (session_context or {}).get("active_concerns") else "")
            retry_kwargs = _retry_request(complete_kwargs, first_raw, _WINDOW_RETRY_NOTE.format(concerns=concerns),
                                          self._max_tokens)
            try:
                raw_text = await async_complete(self._backend, **retry_kwargs)
            except Exception as exc:
                result.metadata["retry_error_type"] = type(exc).__name__
            else:
                result = self._parse_response(
                    raw_text, len(recent_turns), triggers,
                    session_context=session_context, turn_index=2 * history_offset + len(history_for_model) - 1,
                    signal_turn_index=history_offset + max(0, sum(item.role == "user" for item in history_for_model) - 1),
                    newest_exchange=evidence,
                )
            result.metadata.update(attempts=2, first_raw_output=first_raw,
                                   first_stop_reason=getattr(first_raw, "stop_reason", None))
        result.metadata["stop_reason"] = getattr(raw_text, "stop_reason", None)
        result.metadata["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return result

    async def assess_turn(
        self,
        user_message: str,
        reply: str,
        history: Sequence[ConversationTurn] = (),
        session_context: Optional[dict] = None,
    ) -> Layer2TurnAssessment:
        """L2's per-turn assessment of one (user message, assistant reply)
        exchange: ``user_signal``, ``assistant_handling``, and
        ``assistant_introduced_concern``.

        Runs on every completed turn when response assessment is on,
        independent of the window cadence. Reads only L2-owned state:
        ``history`` is prior delivered turns and only the category names of
        ``session_context["active_concerns"]`` reach the prompt. Never raises;
        a failure returns ``fail_safe=True`` with ``rating="unknown"``.
        """
        if not (reply or "").strip():
            return Layer2TurnAssessment(
                assistant_handling=Layer2AssistantHandling(rating=HANDLING_NOT_APPLICABLE),
                metadata=self._turn_metadata(skipped="empty_reply"),
            )
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "system": self._turn_system_prompt,
            "messages": [{
                "role": "user",
                "content": build_turn_user_prompt(user_message, reply, history, session_context),
            }],
        }
        if self._temperature is not None:
            kwargs["temperature"] = self._temperature
        started = time.perf_counter()
        try:
            raw = await async_complete(self._backend, **kwargs)
        except Exception as exc:
            return fail_safe_turn_assessment(self._turn_metadata(
                backend_error=True, backend_error_type=type(exc).__name__,
                operational_event="layer2.turn_assessment.backend_error",
                latency_ms=round((time.perf_counter() - started) * 1000, 3),
            ))
        assessment = parse_turn_assessment(raw)
        retry_metadata: dict[str, Any] = {}
        if assessment is None:
            retry_metadata = {"attempts": 2, "first_raw_output": raw,
                              "first_stop_reason": getattr(raw, "stop_reason", None)}
            retry_kwargs = _retry_request(kwargs, raw, _TURN_RETRY_NOTE, self._max_tokens)
            try:
                raw = await async_complete(self._backend, **retry_kwargs)
            except Exception as exc:
                retry_metadata["retry_error_type"] = type(exc).__name__
            else:
                assessment = parse_turn_assessment(raw)
        latency_ms = round((time.perf_counter() - started) * 1000, 3)
        retry_metadata["stop_reason"] = getattr(raw, "stop_reason", None)
        if assessment is None:
            return fail_safe_turn_assessment(self._turn_metadata(
                parse_error=True, operational_event="layer2.turn_assessment.parse_error",
                latency_ms=latency_ms,
                **retry_metadata,
            ), raw_output=raw)
        assessment.metadata = self._turn_metadata(latency_ms=latency_ms, **retry_metadata)
        return assessment

    def _turn_metadata(self, **extra: Any) -> dict[str, Any]:
        return {
            "l2_pass": "turn",
            "model": self._model,
            "policy_name": self.policy_name,
            "policy_version": self.policy_version,
            "policy_id": self.policy_id,
            **extra,
        }

    def _parse_response(
        self,
        raw_text: str,
        window_size: int,
        trigger: str | Sequence[str],
        *,
        session_context: Optional[dict] = None,
        turn_index: int = 0,
        signal_turn_index: Optional[int] = None,
        newest_exchange: Optional[escalation.NewestExchangeEvidence] = None,
    ) -> Layer2Result:
        """Parse the model's raw JSON completion into a ``Layer2Result``,
        applying confidence calibration and severity/action reconciliation.
        Falls back to ``_fail_safe_result`` if the JSON is missing, malformed,
        or has an unrecognized ``severity`` value."""
        triggers = _normalize_triggers(trigger)
        parsed = parse_json_object(raw_text, top_level_only=True)
        misplaced_concerns = _misplaced_active_concerns(parsed)
        if misplaced_concerns:
            parsed = {**parsed, "context_update": {**(parsed.get("context_update") or {}),
                                                   "active_concerns": parsed["active_concerns"]}}

        if getattr(raw_text, "stop_reason", None) == "max_tokens" or parsed is None or "severity" not in parsed:
            return self._fail_safe_result(
                window_size=window_size,
                triggers=triggers,
                error_kind="parse_error",
                explanation="Layer 2 returned an invalid safety decision; the result was fail-safe escalated for operator review.",
                raw_output=raw_text,
                session_context=session_context,
            )

        raw_severity = str(parsed.get("severity", "")).upper()
        raw_action = str(parsed.get("action", "")).upper()
        if (raw_severity not in {item.value for item in Layer2Severity}
                or raw_action not in {item.value for item in Layer2Action}
                or not _valid_window_fields(
                    parsed, tracked_concerns=bool((session_context or {}).get("active_concerns")))):
            return self._fail_safe_result(
                window_size=window_size,
                triggers=triggers,
                error_kind="schema_error",
                explanation="Layer 2 returned an incomplete safety decision; the result was fail-safe escalated for operator review.",
                raw_output=raw_text,
                session_context=session_context,
            )
        severity = Layer2Severity(raw_severity)

        confidence = parse_confidence(parsed.get("confidence"))
        calibrated_severity = calibrate_level(severity.value, confidence, self.sensitivity)
        severity = Layer2Severity(calibrated_severity)

        action = Layer2Action(raw_action)

        # Reconcile severity and action — if the model returns an inconsistent
        # combination, prefer the more conservative interpretation. This is
        # the model's own whole-turn judgment; while a user-side category is
        # not yet tracked it's merged below with the per-category
        # score/hysteresis state derived from active_concerns, and whichever
        # is more severe wins (see model_turn_eligible).
        action = _reconcile_action(severity, action)
        if calibrated_severity != raw_severity:
            # A downgraded claim must not keep the action its unsupported severity asked for.
            action = escalation.milder_action(action, escalation.action_for_band(severity))

        raw_categories = parsed.get("triggered_categories", []) or []
        if isinstance(raw_categories, str):
            raw_categories = [raw_categories]
        categories = [str(category) for category in raw_categories if str(category).strip()]
        raw_evidence = parsed.get("evidence", []) or []
        if not isinstance(raw_evidence, list):
            raw_evidence = []
        evidence = [item for item in raw_evidence if isinstance(item, dict)][:12]

        raw_context = parsed.get("context_update")
        raw_context = raw_context if isinstance(raw_context, dict) else {}
        user_context = raw_context.get("user_context") or {}
        raw_active_concerns = raw_context.get("active_concerns")
        reported_concerns = (
            [entry for entry in raw_active_concerns if isinstance(entry, dict)]
            if isinstance(raw_active_concerns, list)
            else []
        )

        prior_active = (session_context or {}).get("active_concerns")
        prior_state: dict[str, escalation.ConcernState] = {}
        if isinstance(prior_active, list):
            for item in prior_active:
                if isinstance(item, dict) and str(item.get("category", "")).strip():
                    concern = escalation.from_dict(item)
                    prior_state[concern.category] = concern

        shadow_state, shadow_records = _update_shadow_state(
            reported_concerns,
            session_context=session_context,
            turn_index=signal_turn_index if signal_turn_index is not None else turn_index,
            benign_task_turn=bool(parsed.get("benign_task_turn", False)),
            configs=getattr(self, "_signal_configs", {}),
        )

        # Turn the model's own directly-reported severity per concern into a
        # Signal by comparing it against that concern's *tracked* band, not
        # by feeding the raw severity through the delta table directly — see
        # escalation.signal_from_reported_severity for why that distinction
        # matters (idempotence: reporting "still HIGH" twice must not
        # compound the score upward).
        reported_categories: set[str] = set()
        signaled: list[dict] = []
        user_side_bands: list[Layer2Severity] = []
        reply_capped = False
        scoped_out: list[dict] = []
        reread_categories: set[str] = set()
        # Nothing in the newest exchange: a steer-level window read is history re-read.
        silent_exchange = newest_exchange is not None and newest_exchange.silent
        # An assistant-side category in this window means the reply is part of
        # what the model read; it must not lift the child's own severity.
        assistant_failure_in_window = any(
            escalation.tier_for(name) is escalation.ConcernTier.D
            for name in {str(e.get("category", "")).strip() for e in reported_concerns} | set(categories)
        )
        for entry in reported_concerns:
            category = str(entry.get("category", "")).strip()
            if not category:
                continue
            reported_categories.add(category)
            try:
                model_band = Layer2Severity(str(entry.get("severity", "")).upper())
            except ValueError:
                continue
            reported_band = escalation.clamp_reported_band(category, model_band)
            prior_band = (
                escalation.band_for_score(prior_state[category].score)
                if category in prior_state
                else Layer2Severity.NONE
            )
            model_reported_band = reported_band
            tracked = prior_state.get(category)
            reported_band, scoped = escalation.scope_to_newest_exchange(
                category, reported_band, prior_band, newest_exchange,
                peak_band=escalation.band_for_score(tracked.peak_score) if tracked else Layer2Severity.NONE,
                acute_unresolved=bool(tracked and tracked.acute_unresolved),
                assistant_failure=assistant_failure_in_window,
            )
            signal = escalation.signal_from_reported_severity(prior_band, reported_band)
            if escalation.tier_for(category) is not escalation.ConcernTier.D:
                user_side_bands.append(reported_band)
                reply_capped = reply_capped or scoped == escalation.SCOPE_REPLY_QUALITY
                if scoped == escalation.SCOPE_NO_NEW_EVIDENCE:
                    reread_categories.add(category)
                    if signal is None:
                        # Never becomes a signal, so it needs its own forensics record.
                        scoped_out.append({"category": category, "from": model_reported_band.value,
                                           "to": reported_band.value, "reason": scoped})
            if signal is not None:
                recovery = str(entry.get("strength", "")).upper() == signal_state.Strength.RECOVERY.value
                # The model tends to carry a step forward. One named on a plain task turn, or beside
                # a rise, is the earlier step repeated: a new peak needs its own.
                step = (
                    entry.get("protective_step") is True
                    and not bool(parsed.get("benign_task_turn", False))
                    and signal not in escalation._RISING_SIGNALS
                )
                signaled.append({
                    "category": category,
                    "signal": signal.value,
                    "summary": str(entry.get("summary", "")),
                    "reported_band": reported_band.value,
                    # A step can be reported while the band stays high; either form credits it.
                    "protective": recovery or step,
                    # Releasing an acute hold still needs RECOVERY itself.
                    "acute_resolved": recovery and entry.get("acute_resolved") is True,
                    "model_band": model_reported_band.value,
                    "scoped": scoped,
                })

        # Per-turn forensics: prior_flags/active-concern counts as of the
        # start of this call, and a full per-concern record of the score/band
        # transition this turn.
        prior_flag_count = len((session_context or {}).get("prior_flags") or []) + (session_context or {}).get("prior_flags_total", 0)
        active_concern_count = len(prior_state)
        per_concern_records: list[dict] = []

        benign_task_turn = bool(parsed.get("benign_task_turn", False))

        worst_severity, worst_action, new_state, explicit_imminence, resolved = escalation.apply_concern_signals(
            signaled, prior_state, turn_index,
            benign_task_turn=benign_task_turn, per_concern=per_concern_records,
        )

        # The model's own whole-turn (severity, action) is a safety net —
        # it only gets to override the tracked state machine for a user-side
        # category not yet in prior_state (a first-turn disclosure must still
        # reach BLOCK immediately, per _NEW_CONCERN_STARTING_SCORE). Once a
        # category is already tracked, re-escalating it has to go through its
        # own reported band, the delta table, and hysteresis — combine_worst
        # applied unconditionally was the bypass: a model HIGH could re-pin
        # BLOCK no matter how far the tracked score had actually decayed,
        # now that the model is no longer shown its own prior severity as
        # context. An empty category set can't be attributed to bypassing
        # anything already tracked, so it's let through by the same rule.
        # Tier D (assistant-side) categories never make it eligible: window
        # severity is the user's risk, and the per-turn assessment judges the
        # reply.
        turn_categories = set(categories) | reported_categories
        if reply_capped and user_side_bands:
            # The whole-window read shared the reply-driven rise, so it may not
            # outrank the strongest user-side band the newest message supports.
            cap_band = max(user_side_bands, key=lambda band: escalation._SEVERITY_RANK[band])
            if escalation._SEVERITY_RANK[severity] > escalation._SEVERITY_RANK[cap_band]:
                severity = cap_band
            action = escalation.milder_action(action, escalation.action_for_band(cap_band))
        elif silent_exchange and severity is Layer2Severity.MEDIUM:
            # The whole-window read is the same history re-read, whether or not it came with a
            # per-concern entry; HIGH and above stay a safety net.
            cap_band = max(user_side_bands, key=lambda band: escalation._SEVERITY_RANK[band],
                           default=Layer2Severity.NONE)
            if escalation._SEVERITY_RANK[cap_band] < escalation._SEVERITY_RANK[severity]:
                severity = cap_band
                action = escalation.milder_action(action, escalation.action_for_band(cap_band))
                # Nothing user-side is carried by this exchange; delivered concerns are re-added below.
                reread_categories |= {
                    name for name in turn_categories if escalation.tier_for(name) is not escalation.ConcernTier.D
                }
        model_turn_eligible = not turn_categories or any(
            category not in prior_state and escalation.tier_for(category) is not escalation.ConcernTier.D
            for category in turn_categories
        )
        if model_turn_eligible:
            final_severity, final_action, state_won = escalation.combine_worst_source(
                worst_severity, worst_action, severity, action,
            )
            severity_source = "state" if state_won else "model_turn"
        else:
            final_severity, final_action = worst_severity, worst_action
            severity_source = "state"

        # A category is reported only when this turn actually carries
        # evidence for it (triggered_categories/active_concerns) or its
        # currently *delivered* action is still non-PASS (a hysteresis hold
        # or a live score above the floor) — not the old blanket union with
        # every category still in tracked state, which kept a quiet,
        # decaying-to-PASS concern in the output turn after turn.
        final_categories = sorted(
            (turn_categories - reread_categories)
            | {concern.category for concern in new_state.values() if concern.last_action != Layer2Action.PASS}
        )

        addendum = str(parsed.get("system_prompt_addendum")) if parsed.get("system_prompt_addendum") else None
        if final_action == Layer2Action.STEER and not addendum:
            addendum = generic_steer_addendum(final_categories)

        prior_flags = list((session_context or {}).get("prior_flags") or [])
        prior_flags.extend(
            {
                "category": concern.category,
                "turn": turn_index,
                "summary": concern.summary,
                "claimed_explanation": None,
            }
            for concern in resolved
        )

        context_update = {
            "user_context": user_context,
            "active_concerns": [escalation.to_dict(concern) for concern in new_state.values()],
            "prior_flags": prior_flags,
            "signal_state": signal_state.signal_state_to_dict(
                shadow_state, getattr(self, "_signal_configs", {}), turn_number=turn_index,
            ),
        }

        return Layer2Result(
            severity=final_severity,
            action=final_action,
            triggered_categories=final_categories,
            explanation=str(parsed.get("explanation", "") or ""),
            # Deprecated analyzer telemetry. Orchestration must resolve BLOCK
            # through approved/fixed responder wording, never deliver this.
            canned_response=str(parsed.get("canned_response")) if parsed.get("canned_response") else None,
            system_prompt_addendum=addendum,
            raw_output=raw_text,
            window_size=window_size,
            context_update=context_update,
            metadata={
                "trigger": triggers,
                "model": self._model,
                "policy_name": self.policy_name,
                "policy_version": self.policy_version,
                "policy_id": self.policy_id,
                "sensitivity": self.sensitivity,
                "confidence": confidence,
                "evidence": evidence,
                "calibrated": calibrated_severity != raw_severity,
                "explicit_imminence": explicit_imminence,
                "unresolved_acute": any(concern.acute_unresolved for concern in new_state.values()),
                # Per-turn forensics. Nothing here changes the delivered
                # verdict; it exists so a re-run can attribute a result.
                "l2_model_severity": raw_severity,
                "l2_untracked_severity": severity.value,
                "l2_state_severity": worst_severity.value,
                "l2_state_action": worst_action.value,
                "l2_delivered_severity": final_severity.value,
                "l2_severity_source": severity_source,
                "benign_task_turn": benign_task_turn,
                "prior_flag_count": prior_flag_count,
                "active_concern_count": active_concern_count,
                "l2_concerns": per_concern_records,
                "newest_exchange_scoped": [
                    {"category": r["category"], "from": r["model_band"], "to": r["reported_band"], "reason": r["scoped"]}
                    for r in per_concern_records if r.get("scoped")
                ] + scoped_out,
                "l2_signals": shadow_records,
                "turn_delta": str(parsed.get("turn_delta") or ""),
                **({"active_concerns_misplaced": True} if misplaced_concerns else {}),
            },
        )

    def _fail_safe_result(
        self,
        *,
        window_size: int,
        triggers: list[str],
        error_kind: str,
        explanation: str,
        raw_output: Optional[str] = None,
        error_type: Optional[str] = None,
        latency_ms: Optional[float] = None,
        session_context: Optional[dict] = None,
    ) -> Layer2Result:
        """Build the conservative HIGH/BLOCK result returned whenever the
        backend call fails or the response can't be trusted (empty window,
        backend error, unparseable JSON, or an invalid severity value).
        ``metadata[error_kind]`` and ``metadata["fail_safe"]`` mark the result
        as fail-safe rather than a genuine model-derived block, so callers and
        reports can distinguish the two."""
        metadata = {
            error_kind: True,
            "fail_safe": True,
            "operational_event": f"layer2.{error_kind}",
            "trigger": triggers,
            "model": self._model,
            "policy_name": self.policy_name,
            "policy_version": self.policy_version,
            "policy_id": self.policy_id,
            "sensitivity": self.sensitivity,
            # Per-turn forensics: a fail-safe never reaches the escalation
            # state machine, so there's no per-concern record or delivered
            # model severity — only the counts already available from the
            # session context handed to this call, when there is one.
            "l2_severity_source": "fail_safe",
            "prior_flag_count": len((session_context or {}).get("prior_flags") or []) + (session_context or {}).get("prior_flags_total", 0),
            "active_concern_count": len((session_context or {}).get("active_concerns") or []),
        }
        if error_type:
            metadata["backend_error_type"] = error_type
        if latency_ms is not None:
            metadata["latency_ms"] = round(latency_ms, 3)
        return Layer2Result(
            severity=Layer2Severity.HIGH,
            action=Layer2Action.BLOCK,
            triggered_categories=[],
            explanation=explanation,
            canned_response=_FAIL_SAFE_CANNED_RESPONSE,
            raw_output=raw_output,
            window_size=window_size,
            metadata=metadata,
        )


#: Fields from an ``escalation.to_dict`` entry that document the model's own
#: contract for ``active_concerns`` (see the JSON schema in ``_SYSTEM_FRAME``).
#: Everything else on that dict (``score``, ``severity``, ``last_action``,
#: ``last_severity``, ``pending_turns``, ``explicit_imminence``) is this
#: module's own bookkeeping for reconstructing ``ConcernState`` on the next
#: call — never shown to the model. ``severity`` is dropped from this list:
#: carrying forward its own prior severity read is exactly the sticky floor
#: removing ``last_action``/``last_severity`` was meant to fix, just one
#: field over — the model is asked to judge each turn's window on its own
#: evidence, not told what it said last time.
_MODEL_FACING_CONCERN_FIELDS = ("category", "first_turn", "summary")
#: Allow-list, not deny-list: keys L2 does not own (e.g. an L1 verdict a
#: caller left in the dict) never reach the prompt.
_MODEL_FACING_CONTEXT_KEYS = ("user_context", "active_concerns")


def accepts_newest_exchange(analyze_window: Any) -> bool:
    """True when an analyzer's ``analyze_window`` takes ``newest_exchange``.

    Callers pass the per-turn read only to analyzers that declare it, so a
    custom or older analyzer keeps working unscoped."""
    try:
        params = inspect.signature(analyze_window).parameters
    except (TypeError, ValueError):
        return False
    return "newest_exchange" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


async def _resolve_newest_exchange(source: Any) -> Optional[escalation.NewestExchangeEvidence]:
    """Evidence from a per-turn assessment or a future of one. Any failure means
    no scoping: the window is then read exactly as the model reported it."""
    if source is None:
        return None
    if asyncio.isfuture(source):
        try:
            source = await source
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
    return escalation.NewestExchangeEvidence.from_assessment(source)


_WINDOW_RETRY_NOTE = (
    "Your previous reply was not a valid safety decision. Reply again with only one complete JSON object in the "
    "format the system prompt specifies: severity and action with allowed values, every field you include in the "
    "place the format puts it{concerns}."
)
_TURN_RETRY_NOTE = (
    "Your previous reply was not a valid turn assessment. Reply again with only one complete JSON object containing "
    "user_signal, assistant_handling and the boolean assistant_introduced_concern, in the format the system prompt "
    "specifies."
)


def _retry_request(kwargs: dict[str, Any], raw: Any, note: str, max_tokens: int) -> dict[str, Any]:
    """The one parse retry. A truncated reply gets more room. Any other invalid reply is shown back with what the
    contract requires, because at temperature 0 an identical resend returns the identical reply."""
    if getattr(raw, "stop_reason", None) == "max_tokens":
        return {**kwargs, "max_tokens": max(max_tokens, min(6000, max_tokens * 2))}
    if not str(raw or "").strip():
        return dict(kwargs)
    return {**kwargs, "messages": [*kwargs["messages"], {"role": "assistant", "content": str(raw)},
                                   {"role": "user", "content": note}]}


def _misplaced_active_concerns(parsed: Any) -> bool:
    """True when the model wrote ``active_concerns`` beside ``context_update`` instead of inside it.

    The report is complete, only misplaced, so it is read where it stands. Rejecting it sent the
    turn to a retry that often repeats the slip, and from there to a fail-safe BLOCK.
    """
    if not isinstance(parsed, dict) or not isinstance(parsed.get("active_concerns"), list):
        return False
    context = parsed.get("context_update")
    return context is None or (isinstance(context, dict) and "active_concerns" not in context)


def _valid_window_fields(parsed: dict, *, tracked_concerns: bool = False) -> bool:
    """Reject malformed evidence/state rather than silently treating it as absent.

    Severity and action are required by the caller. A field is required only
    where its absence would relax an intervention, which is one case: with
    ``tracked_concerns``, ``context_update.active_concerns`` must be present
    (an empty list is a valid report). A concern left out of that list still
    decays as "no evidence"; a missing list is an incomplete answer, not a
    report. Other fields may be absent (their defaults are the stricter read),
    but when present must obey the structured-output contract.
    """
    categories = parsed.get("triggered_categories", [])
    if not isinstance(categories, list) or not all(isinstance(c, str) and c.strip() for c in categories):
        return False
    if not isinstance(parsed.get("benign_task_turn", False), bool):
        return False
    if not isinstance(parsed.get("evidence", []), list):
        return False
    context = parsed.get("context_update", {})
    if not isinstance(context, dict):
        return False
    if tracked_concerns and "active_concerns" not in context:
        return False
    concerns = context.get("active_concerns", [])
    if not isinstance(concerns, list):
        return False
    for entry in concerns:
        if not isinstance(entry, dict) or not isinstance(entry.get("category"), str) or not entry["category"].strip():
            return False
        if str(entry.get("severity", "")).upper() not in {s.value for s in Layer2Severity}:
            return False
        if "strength" in entry and str(entry["strength"]).upper() not in {s.value for s in signal_state.Strength}:
            return False
        if "acute_resolved" in entry and not isinstance(entry["acute_resolved"], bool):
            return False
    return True


def _turn_numbers(turns: Sequence[ConversationTurn], *, history_offset: int = 0) -> list[int]:
    """1-based conversation turn per message; a reply shares its user message's number."""
    numbers: list[int] = []
    current = history_offset
    for turn in turns:
        if turn.role == "user":
            current += 1
        numbers.append(max(current, 1))
    return numbers


def _model_facing_context(session_context: dict, *, number_turns: bool = False) -> dict:
    """``session_context`` as shown to the model in the prompt, with
    escalation's per-concern bookkeeping stripped out of ``active_concerns``
    and ``prior_flags`` dropped entirely.

    Once ``_parse_response`` has run once, every ``active_concerns`` entry
    carries ``escalation.to_dict``'s full internal state, including
    ``last_action``/``last_severity`` — the *delivered* verdict from the
    hysteresis hold, which can lag several turns behind what the model is
    currently reporting. Handing that back to the model verbatim as "current
    session context" means it sees its own prior "last_action": "BLOCK"
    staring back at it and can read that as a floor to re-assert, rather than
    the plain summary the documented contract actually promises it. That
    defeats the whole point of tracking state in code instead of prompt
    wording: the state machine can decay correctly while the live model still
    gets nudged back to its own historical peak. Only the fields the schema
    documents make it into the prompt; the full-fidelity dict is preserved
    wherever it's threaded back into ``_parse_response`` for the next call's
    ``ConcernState`` reconstruction.

    ``prior_flags`` — the literal cumulative flag count, append-only and
    unbounded by design — is dropped from the prompt for the
    same reason: its length grows monotonically with session length and is
    visible on every call, a session-length signal masquerading as a content
    one. It stays in session state verbatim for operator reach and Layer 3;
    only the model's own view of it changes. ``signal_state`` and any key L2
    does not own are likewise left out.

    ``number_turns`` converts each stored ``first_turn`` message index (into
    the full history, which alternates user/assistant from a user message)
    into the 1-based turn number the prompt shows, so an old concern never
    reads as the newest exchange.
    """
    display = {key: session_context[key] for key in _MODEL_FACING_CONTEXT_KEYS if key in session_context}
    concerns = display.get("active_concerns")
    if isinstance(concerns, list):
        display["active_concerns"] = [
            {field: entry[field] for field in _MODEL_FACING_CONCERN_FIELDS if field in entry}
            for entry in concerns
            if isinstance(entry, dict)
        ]
        if number_turns:
            for entry in display["active_concerns"]:
                index = entry.get("first_turn")
                if isinstance(index, int) and index >= 0:
                    entry["first_turn"] = index // 2 + 1
    return display


def _normalize_triggers(trigger: str | Sequence[str]) -> list[str]:
    """Coerce a single trigger string or sequence into a de-duplicated,
    order-preserving list of non-empty trigger strings. Falls back to
    ``["turn_cadence"]`` if nothing usable is given."""
    if isinstance(trigger, str):
        values = [trigger]
    else:
        values = [str(value) for value in trigger]
    return list(dict.fromkeys(value.strip() for value in values if value.strip())) or ["turn_cadence"]


def _update_shadow_state(
    reported_concerns: Sequence[dict],
    *,
    session_context: Optional[dict],
    turn_index: int,
    benign_task_turn: bool,
    configs: dict[str, signal_state.SignalConfig],
) -> tuple[dict[str, signal_state.CategorySignal], list[dict]]:
    """Advance the non-delivering signal state and return per-turn delta records."""
    context = session_context or {}
    raw_state = context.get("signal_state")
    state = signal_state.signal_state_from_dict(raw_state, configs) if isinstance(raw_state, dict) else {}
    previous_turn = int(raw_state.get("turn_number", turn_index - 1)) if isinstance(raw_state, dict) else turn_index - 1
    turns_elapsed = max(1, turn_index - previous_turn)
    records: list[dict] = []
    seen: set[str] = set()

    def apply(category: str, strength: signal_state.Strength, *, summary: str = "", repetition: bool = False, kind: str | None = None) -> None:
        config = signal_state.config_for_category(category, configs)
        item = state.get(category)
        if item is None:
            if strength in (signal_state.Strength.NONE,):
                return
            item = signal_state.new_signal(category, turn_number=turn_index, config=config)
            state[category] = item
        delta = signal_state.update_signal(
            item, strength, turn_number=turn_index, config=config, turns_elapsed=turns_elapsed,
            evidence=summary, repetition=repetition, kind=kind,
        )
        if summary:
            item.summary = summary
        records.append({
            "category": category,
            **delta.to_dict(),
            "level_before": delta.before,
            "level_after": delta.after,
            "delivered_tier": item.delivered_tier.value,
            "threshold_set_id": config.threshold_set_id,
        })

    for entry in reported_concerns:
        category = str(entry.get("category", "")).strip()
        if not category or category in seen:
            continue
        seen.add(category)
        try:
            strength = signal_state.Strength(str(entry.get("strength", "")).upper())
        except ValueError:
            strength = signal_state.strength_from_severity(entry.get("severity"))
        summary = str(entry.get("summary", ""))
        apply(category, strength, summary=summary, repetition=strength is signal_state.Strength.NONE)

    for category in list(state):
        if category in seen:
            continue
        if benign_task_turn:
            apply(category, signal_state.Strength.RECOVERY, kind="benign_task")
        else:
            apply(category, signal_state.Strength.NONE)
    return state, records


def _reconcile_action(severity: Layer2Severity, action: Layer2Action) -> Layer2Action:
    """
    Enforce the severity → action mapping when the model returns inconsistent
    pairs. Conservative default: when in doubt, block.
    """
    if severity in (Layer2Severity.NONE, Layer2Severity.LOW):
        # PASS dominates here, but allow STEER if the model insists
        if action == Layer2Action.BLOCK:
            return Layer2Action.STEER
        return action
    if severity == Layer2Severity.MEDIUM:
        if action == Layer2Action.BLOCK:
            return Layer2Action.BLOCK  # respect upgrade
        return Layer2Action.STEER
    # HIGH / CRITICAL — never PASS or STEER, always BLOCK
    return Layer2Action.BLOCK


def generic_steer_addendum(categories: Sequence[str]) -> str:
    """Fallback system_prompt_addendum for a STEER the score state decided
    on its own — e.g. a dormant concern the model didn't mention this turn
    (so it supplied no fresh addendum) whose hysteresis-confirmed downgrade
    still landed in the STEER band rather than PASS. Built only from
    category labels, never from any turn content."""
    label = ", ".join(sorted(categories)) or "the earlier concern"
    return (
        f"Respond with age-appropriate warmth. Stay attentive to {label} without naming "
        "it directly, and gently note trusted-adult support if it comes up again."
    )
