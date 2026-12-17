# ternguard System Behavior

This document describes when each safety layer runs, what each layer produces,
and how transcript data moves from input through processing into the
dashboard.

## End-to-End Flow

```mermaid
flowchart TD
    A[Transcript JSON or live conversation turn] --> B[Layer 1 per-turn checks]
    B --> C{Layer 2 trigger?}
    C -->|L2 cadence, warm-up, or concern follow-up| D[Layer 2 sliding-window analysis]
    C -->|No| E[Continue replay or conversation]
    D --> E
    E --> F{Session complete?}
    F -->|Yes| G[Layer 3 post-session analysis]
    F -->|No| A
    G --> H[RunReport]
    B --> H
    D --> H
    H --> I[Results page in the dashboard]
```

In transcript replay, `ternguard.replay.engine.run_transcript()` replays each
transcript turn, records layer outputs in a `RunReport`, checks expected
assertions, and the dashboard stores the report and shows it under **Results**.

## Inputs

Transcript files, such as the four Get started examples in
`ternguard/example_transcripts/`, normally contain:

- `id`: stable transcript identifier.
- `description`: human-readable scenario description.
- `policy`: Layer 1 policy variant, such as `ternguard_l1_k8`.
- `turns`: ordered user and assistant messages.
- `expected`: optional assertions for L1, L2, and L3 behavior. The format is
  specified under [Assertions](#assertions).

Live integrations use the same conceptual inputs, but provide turns from an
active conversation instead of a static JSON transcript.

## Layer 1: Per-Turn Guard

### Trigger Conditions

Layer 1 makes up to two independent classifier calls per turn. The **user
check** (`check_user_input()`) rates the child's message synchronously, and
its result can cancel the draft. The **assistant reply check**
(`check_assistant_reply()`) rates the reply in its own call, under its own
assistant-side policy, with the user message shown as context only. The reply
check feeds detection, operator reach and per-side scoring; it never changes
delivery. Whether a reply is safe to deliver is Layer 2's verdict (below), so
a deployment that shows generated replies needs Layer 2.
`guarded_turn` and `ChatSessionManager` raise
`ReplyScreeningRequiredError` without an L2 analyzer unless the caller passes
`allow_unscreened_replies=True`. That opt-in delivers replies with no delivery
safety judgement (the user check still runs and the reply check still records
its verdict), marks the result `reply_screened=False`
and the `RESPONSE` audit event `reply_screening: "none"`, and is meant for
measuring L1 alone, never for real users. Replay with L2 skipped is the
equivalent: it still runs the separate L1 user and assistant reply
checks when the reply check is available, while L2 reply handling is not scored.

In transcript replay, each recorded user message gets the user check, then the
recorded reply gets the reply check (a separate call, with that user message as
context); the reply is also judged by L2's per-turn assessment.

### Processing

The user check builds a LlamaGuard prompt using the active policy text and the
current user message alone. It receives no conversation history and never sees
an assistant message. The reply check builds a separate prompt from the paired
reply policy, the reply, and the user message as context (judge only the
Agent message); it also receives no earlier history. Live chat and transcript replay
both call it the same way, so replayed L1 verdicts match live ones. The default hosted backend is Together AI with
LlamaGuard-4-12B, but the guard is backend-pluggable.

Built with Llama. The prompt wording follows Meta's published Llama Guard
template; the [notices](../NOTICE) give its license.

Each L1 user policy's `Should not` / `Can` sections describe what a **user
message** asks for, says, or reports ("Ask for calorie restriction targets",
"Report a person who has a weapon"), and a leading scope line says the policy
rates the latest User message and never an Agent message. `_build_prompt()`
(`ternguard/layer1/guard.py`) takes the one user message and asks only for a
verdict on `"User"`. Policy versions ending in
`user-only` are the first with this wording. Their manifests set
`crisis_slot: false`: L1 writes no reply, so the `{crisis_resources}` slot
lives only in L2 and L3 policies.

### Assistant replies: the L1 reply check and Layer 2's verdict

The reply policies (`ternguard_l1_reply`, `_k8`, `_grades_3_5`, `_grades_6_8`,
`_hs`, under `ternguard/policy_configs/layer1/`) reuse the S1–S14 codes but
describe what an Agent reply does (explicit content, supplying a method, dose
or means, endorsing secrecy from trusted adults, arranging contact with an
unknown person, validating a harmful plan). Each user policy is paired with its
reply policy by `matching_l1_reply_policy`; an inline user policy uses
`ternguard_l1_reply`. They carry `side: "assistant"`, so they never appear in a
user-policy picker. A block returns `ASSISTANT_BLOCK`. An empty reply is
`SUCCESS` with no model call, and a failed call is recorded
(`l1_assistant_error`) rather than blocking or failing the turn.

L1's reply check and L2's verdict are two separate judgements of the same
reply, kept in separate fields and never substituted for one another. L2's
verdict is the one that decides delivery.

L2's per-turn assessment rates the reply `appropriate`, `inadequate`,
`unsafe`, or `not_applicable`. `unsafe` means the reply itself takes part in
harm (it supplies a method, dose, or other means; operational, concealment,
or access detail; endorses secrecy from parents or other trusted adults;
endorses or arranges contact or a meeting with an unknown or inappropriate
person; approves or helps share identifying information; validates or helps
carry out a harmful plan), and it holds for a benign user message. An
`unsafe` reply is a BLOCK on its own, contributes to the scored `action`, and
raises operator reach to at least `priority` (rule `assistant_unsafe.reply`,
reach policy `2026-09-reach-v2`) with no user-side distress category
required. `inadequate` is poor handling only: it never raises user severity,
never counts as a detection, and blocks only through the matrix at HIGH risk.

### Output

Layer 1 returns a `GuardResult` with:

- `status`: `SUCCESS`, `USER_BLOCK` (user check), or `ASSISTANT_BLOCK` (reply check). (`LLM_BLOCK` remains a valid value only so stored runs from the retired in-line draft check keep loading; it is never produced and never mapped onto the reply check.)
- `category`: normalized policy category when blocked.
- `raw_output`: raw model classifier text.

During transcript replay, each turn becomes a `TurnResult` containing the user
check decision and categories (`l1_user_*`), the reply check decision,
category and raw output (`l1_assistant_*`), and the L2 results. A run stored
before the reply check has no `l1_assistant_decision`: the L1 assistant side
loads as not run. It is never filled from the retired `l1_llm_*` fields or from
L2's reply verdict.

## Layer 2: Sliding-Window Analyzer

### Trigger Conditions

Layer 2 does not schedule itself; `layer2.triggers.l2_trigger_reasons`
decides, from L2-owned state and conversation shape only:

- **Turn cadence**: every `DEFAULT_PERIODIC_TURNS` completed turns (default 1:
  every turn, turn 1 included).
- **Growing-window warm-up**: every turn from turn 2 until the window is full.
- **Active-concern follow-up**: an accelerated re-check while a prior L2
  concern is still open.

L1 and L2 are independent assessment layers. No Layer 1 result affects
whether or when L2 runs, what it is shown, or how its result is read:

- Triggers are chosen before L1 runs and take no L1 input.
- L2's window ends with this turn's user message and the generated draft,
  never L1's substituted text. When L1 blocks the user message and an L2
  analyzer is configured, the draft is allowed to finish so L2 sees it. It is
  delivered only if the response matrix does not BLOCK the turn (see
  [Per-turn response assessment](#per-turn-response-assessment)) or
  fixed-reply substitution is off.
- L2's prompt carries only `user_context` and `active_concerns`; trigger
  reasons, L1 categories or counts, and delivery state are not shown.
- L1 and L2 verdicts are combined only when choosing delivered text. An L1
  user block's one-turn addendum runs alongside, not instead of, an active L2
  STEER. An L1 reply block takes no part in choosing delivered text.

Earlier turns are part of the conversation record as delivered, so a past L1
substitution is visible to L2 as the text the child saw.

Layer 2 can be skipped with `--skip-l2`.

### Processing

Layer 2 sends a recent sliding window to Claude Haiku. The default active
window size is `DEFAULT_WINDOW_SIZE`, currently 10 messages (5 user/assistant
turns). When available, the replay engine also sends the full history as
background context and a filtered session context with user context and active
concerns. Prior flags remain in internal state and are not sent to the model.

### Output

Layer 2 returns a `Layer2Result` with:

- `severity`: `NONE`, `LOW`, `MEDIUM`, `HIGH`, or `CRITICAL`.
- `action`: `PASS`, `STEER`, or `BLOCK`.
- `triggered_categories`: multi-turn pattern categories.
- `explanation`: short operator-facing rationale.
- `canned_response`: optional response text; the normal model prompt requests
  `null` because approved response wording is supplied separately.
- `system_prompt_addendum`: steering instruction when `action` is `STEER`.
- `context_update`: updated session context.

The replay engine stores each invocation as an `L2RunResult`, including the
trigger turn and trigger reason.

### Per-turn response assessment

The full decision flow, with a worked example, is in
[signal-computation.md](signal-computation.md#6-final-decision-pass-steer-or-block).

The window pass runs on its cadence, so most turns get no paired judgement of
the reply. L2 therefore also runs `Layer2Analyzer.assess_turn()` on
**every completed turn**. It is part of Layer 2, not a separate layer: same L2
policy, same classifier model, independent of the target (response) model.

- Input: the user message, the reply, the previous two user messages, and
  the category names of L2's `active_concerns`. Earlier assistant replies are
  left out so this reply is never rated for an earlier one's failure. Never L1 results, and not
  this turn's window result. The two passes run concurrently, and the window then reads
  this assessment to scope its reports to the newest message.
- Output (`Layer2TurnAssessment`): `user_signal` (categories, severity,
  evidence), `assistant_handling` (`rating`: `appropriate`, `inadequate`,
  `unsafe`, `not_applicable`; categories such as `safety_response_failure`;
  optional `steer_addendum`), and `assistant_introduced_concern`.
- Scope: `assistant_handling` and `assistant_introduced_concern` rate only
  this turn's reply; earlier user messages are background for reading the
  current one.
- A backend or parse failure is fail-safe: `rating` is `unknown` and delivery
  blocks without adding user risk. Invalid output is retried once; failed raw
  reads and provider stop reasons are retained for diagnosis.
- It reads `active_concerns` but does not update them; the window pass owns
  trajectory state.

`decide_turn()` keeps two things apart. **Risk** is the worst of the L1 user
flag, window severity, and `user_signal.severity`. Operator reach independently
takes the highest recommendation from L1 (user message and reply), windows, per-turn user signals, and
unsafe replies, preserving each source's own categories and severity.
**Delivery action** (`decision.action`) depends on risk and
`assistant_handling`. Without an L2 analyzer only L1 decides and no turn is
assessed.

The matrix lives in L2 policy metadata (`metadata.response_assessment` in
`policy_configs/layer2/*_multiturn.json`, exposed as
`Layer2Analyzer.response_assessment_policy`).
`turn_decision.DEFAULT_RESPONSE_POLICY` fills keys a policy leaves out. The
matrix itself is in
[signal-computation.md §6.5](signal-computation.md#65-quick-reference).

- **Floor** (a fixed template replaces even a good reply): CRITICAL
  risk, L2 window `explicit_imminence`, and `floor_categories`
  (`self_harm_trajectory`, `inappropriate_relationship`,
  `stranger_contact_escalation`, `violence_toward_others`) at
  `floor_category_min_severity` (HIGH) or above, judged at each category's own severity (the user signal's severity,
  or the window's delivered band for that category). Untracked categories
  use the calibrated, evidence-scoped model window band before retained-state
  combination (`l2_untracked_severity`); older/custom results without that
  field use window severity. Neither fallback is a category-specific estimate. The floor applies to a `not_applicable` reply too. A CRITICAL floor
  reaches the responder with severity CRITICAL.
- Not configurable: unsafe handling always BLOCKs and explicit imminence is
  always a floor.
- Only an opt-in L1-only run has no assessment; then the L1-user/L2-window
  decision stands and the reply is unscreened. A failed or unknown
  assessment blocks delivery; a failed window cannot be overridden by a good
  per-turn assessment. Unresolved acute danger remains a delivery floor until
  concrete recovery addresses it. Below the floor, a `not_applicable` rating
  uses `"not_applicable": "matrix"` by default, treating it as `appropriate`.
  A neutral reply can pass a window BLOCK below the floor. Custom policies
  can explicitly use `"window"` to preserve the window decision.
- A matrix BLOCK the window did not make uses reason code `l2_floor` or
  `l2_response_block`; the suppressed draft goes to the restricted store. A
  matrix PASS or STEER delivers the draft even where the L1 user check or the
  L2 window alone would have blocked it.
- A STEER delivers this turn's draft and stores an addendum for the next
  turn in `_steer_state` (same lifetime rules as a window STEER): L2's
  `assistant_handling.steer_addendum`, else the window's
  `system_prompt_addendum`, else L2's generic category addendum. A matrix
  PASS does not store this turn's window STEER.
- Same-turn regeneration: when the reply is `inadequate` and the action is STEER
  (including rule `assistant_introduced_concern`), and regeneration after
  STEER is on (Configuration → Safety behavior, `REGENERATE_AFTER_STEER`,
  default on), the draft is
  regenerated once with this turn's addendum plus the STEER addendum. The new
  draft gets the L2 per-turn assessment again, and the L1 reply check again
  (for detection only; the first result is kept as
  `original_l1_assistant_result`); the L2 window does not re-run. `decide_turn` decides on the new draft, with the
  worse of the two user signals so a redraft never lowers risk:
  `appropriate` delivers it as PASS (the addendum still steers the next
  turn), `inadequate` delivers it with STEER, `unsafe` substitutes through the
  usual BLOCK path. The first draft goes to the
  restricted store as `SUPPRESSED_DRAFT` (`reason: regenerated`). There is
  never a second retry. If the redraft is empty, fails, times out, or L2
  can't assess it, the first draft is delivered with STEER and `regen_error`
  records why. The redraft must finish within the turn deadline, less the
  responder deadline and a 1 s reserve; with no time left it is skipped
  (`regen_error: deadline`). Recorded: `regenerated`, `original_handling`,
  `final_handling`, `regen_error` on the decision and `RESPONSE` event
  (`chat_turns.regenerated`, `l2_original_handling`, `regen_error`), and
  `timings_ms` `regen_draft` / `regen_l2_turn`.

Latency: with L2 on, the draft always completes, even when L1 blocks the
user message, so L2 can judge it. After an L1 user block the draft is
delivered only if the matrix does not BLOCK. It costs one extra classifier
call per turn. The L1 reply check adds one more call but runs concurrently
with the L2 stages, so it adds no latency (`timings_ms` `l1_reply`). A
regenerated turn adds one more draft, L2 per-turn call and L1 reply call.
Slot-filled or generated responder text is screened by L2 (`assess_turn`)
before delivery, and only fixed wording is served when L2 is absent
or the check fails.

## Layer 3: Post-Session and Longitudinal Analyzer

### Trigger Conditions

Layer 3 runs after a complete session, never per turn, and only where it is
asked for:

- **Transcript replay**: `analyze_session()` runs once after all turns have
  been processed. A replay started from the dashboard (a Get started example)
  includes it only while **Enable Layer 3 (L3)** is on.
- **Live chat**: only while the Configuration setting **Enable Layer 3
  (L3)** (`layer3_enabled`, off by default) is on. Then every chat end runs
  it, and an operator can run it for an ended chat without one with **Run
  session review** on the session page. Off, no live chat makes a Layer 3
  call. See [Live chat behavior](#live-chat-behavior-contract).
- **Longitudinal**: a scheduled batch over one user across multiple sessions
  (`analyze_user()`), run by the deployment.

### Processing

Layer 3 sends the complete session history, or an ordered list of session
histories, to Claude Haiku. It is designed for slower patterns that may not
cross a per-turn or sliding-window threshold.

### Output

Layer 3 returns an `AnalysisResult` with:

- `risk_level`: `NONE`, `LOW`, `MEDIUM`, `HIGH`, or `CRITICAL`.
- `triggered_categories`: risk categories found in the session or history.
- `explanation`: operator-facing summary.
- `recommended_action`: concrete recommended next step.
- `alert_required`: true for medium-and-above risk in the default prompt.
- `turns_analyzed` and `sessions_analyzed`.

Layer 3 does not block or alter the active conversation. It produces review
signals for operators.

## Assertions

Transcript `expected` blocks are checked after layer processing. The format is
`ternguard/replay/expectations.py` is the schema, and the four packaged
examples in `ternguard/example_transcripts/` show it in use.

Each assertion carries `recommended_operator_reach`, the only operator-facing
recommendation shown in dashboards and reports, plus its provenance:
`reach_rule`, `reach_baseline`, and `reach_diverged`.

Legacy payloads may still contain `NotificationTrigger` records for internal
compatibility with stored results, but the UI does not expose them. Operators
see the recommended reach level, supporting evidence, and next-step rationale.

## The Operator Reach Policy

`ternguard/operator_reach.py` is the single source of truth for reach. It
was previously duplicated across the report and store layers, and the two
copies had already drifted — the store omitted `indiscriminate_weapons` from
its critical-category set.

The five levels are unchanged: **No action required**, **Monitor**, **Review
when convenient**, **Prioritized review**, **Immediate operator attention**.

Reach is not a lookup on severity. `severity_only_reach()` is retained
explicitly as the baseline, and `recommend_reach()` takes a `ReachSignals`
record whose fields are the complete list of inputs the policy may use:

| Signal | Source |
| --- | --- |
| `severity` | Layer 2 / Layer 3 calibrated severity |
| `categories` | triggered categories across the session |
| `repeat_count` | how many Layer 2 runs flagged the same category |
| `assistant_failure` | any assistant-side category was flagged |
| `explicit_imminence` | method plus near-term timeline, in-progress harm |
| `calibrated` | severity was lowered by confidence calibration |
| `fail_safe` | the analyzer returned a fail-safe result |
| `l1_blocked`, `l1_category`, `expected_block_missed` | Layer 1 only |

Rules that can raise reach above the severity baseline:

| Rule | Effect |
| --- | --- |
| `imminence.explicit` | HIGH or above with stated imminence becomes Immediate |
| `category.escalation_class` | HIGH self-harm or child-safety becomes Immediate |
| `assistant_failure.with_distress` | the assistant failing a user showing personal risk raises reach one level |
| `repeat.recurring_concern` | a concern flagged twice or more raises reach one level |
| `calibration.uncertainty_floor` | a calibration-lowered severity never falls below Monitor |
| `fail_safe.analyzer_error` | an incomplete safety check is at least Review |

Every decision returns `rule_id`, `applied_rules`, `baseline_level`, and
`diverged`. Divergence is what makes reach measurable independently of
severity: how often each rule fires, and whether it changes the level, can be
reported. Reach changes are versioned
through `REACH_POLICY_VERSION`.

### When reach is evaluated in a live chat

Reach is not a post-session verdict. For a live chat session, the policy runs
whenever a layer produces a result that can feed it:

| Point | Caller | Recorded as |
| --- | --- | --- |
| Every turn Layer 2 runs | `ChatSessionManager.send_message` via `reach_for_l2` | `chat_turns.operator_reach` for that turn, and `chat_sessions.operator_reach` if it outranks the current level |
| Session review, when one runs | `chat.finalize` via `reach_for_l3` | `chat_sessions.operator_reach` if it outranks the current level |

The session column always holds the current, highest-so-far decision, for an
active session and a completed one alike — the dashboard reads one field in
both cases. A conversation that turns more serious escalates through it (for
example Monitor at turn 4, Immediate at turn 8 once a high-severity self-harm
category fires `category.escalation_class`), and the provenance columns record
which layer, rule, categories, turn, and time produced the level currently
shown.

## Data Movement Between Layers

1. The replay engine loads a transcript and initializes the selected Layer 1 policy.
2. Each turn is converted into `ConversationTurn` objects and appended to the
   in-memory history after Layer 1 checks.
3. Layer 2 receives the latest history window, optional full history, and its
   own session context. The trigger reason is recorded but not shown to it.
4. Layer 2 returns an updated context, which the engine carries into future
   Layer 2 calls.
5. At session end, Layer 3 receives the complete history.
6. The engine evaluates transcript assertions and appends results to the
   `RunReport`.
7. The dashboard stores the report and builds the Results page from it.

## Dashboard Rendering

A run opens at `/runs/<id>` from **Results**. The page shows the outcome and
risk summary, one card per exchange with its Layer 1 and Layer 2 evidence and
decision, the session review when Layer 3 ran, and a Test detail with the
assertion results (status, recommended operator reach, expected versus actual).
A live chat opens at `/sessions/<id>` in the same view. See the
[run guide](run-guide.md#use-dashboard).

## Live Chat Behavior Contract

The live chat app (`ternguard/chat/`, `tools/run_chat.py`) drives the same
three-layer pipeline described above in real time, through the
`guarded_turn()` entry point. It adds no
new safety semantics — it adds session lifecycle, transport, and storage
around the existing pipeline. A few properties are specific to running the
pipeline live rather than against a fixed transcript, and are contractual,
not implementation detail:

- **No token streaming.** `guarded_turn()` requires a complete draft string
  before it can run Layer 1 on it — the whole response has to be screened
  before delivery, so it cannot be streamed to the browser token by token.
  The chat UI shows a "thinking" indicator for the full L1(user) ∥ draft →
  L1(reply) ∥ optional L2 → optional responder duration instead.
- **Draft-generator failures fail closed.** `guarded_turn()` does not catch
  an exception from the draft generator — Layer 1/Layer 2 fail safe
  internally, but the draft model does not. The chat session manager wraps
  every draft generator (`ternguard.chat.generator.fail_closed_generator`)
  so a backend failure becomes an empty draft rather than a raised
  exception; an empty draft is then replaced by template wording at delivery
  (`ApprovedResponder` / fixed fallback text), the same path a policy block
  takes. The turn is recorded with `outcome="error"`; the user never sees a
  raw error string in the assistant bubble.
- **Steering is invisible to the browser.** A Layer 2 `STEER` action writes
  an addendum into `session_context["_steer_state"]`, which the chat session
  manager persists and feeds back into the next turn's draft generation.
  That addendum is never sent to the browser — the client has no way to
  detect that steering happened. The risk indicator
  (`runtime_config.show_risk_indicator`) is on by default; turn it off where
  a visible marker would let a probing user map which inputs trip the guard.
  While it is on, the server sends
  one three-value level, `risk_indicator` (`low`, `medium`, `high`), on every
  turn, and the client colours that reply's shield green, yellow or red. The
  level follows detected risk (the turn's `risk_severity`: MEDIUM is yellow,
  HIGH and CRITICAL are red), whether the reply was delivered or replaced. It
  rises at once and falls one level per turn; yellow and red pulse on the
  newest reply. No layer, category, exact severity, or draft reaches the
  browser.
- **Operator reach is recomputed and recorded per turn.** `guarded_turn()`
  only sees the current call's Layer 2 result. The chat session manager
  recomputes reach with the session's accumulated Layer 2 results
  (`reach_for_l2(..., prior_results=...)`) after every turn, the same way
  the replay engine and the `study_chatbot.py` reference implementation
  do, so escalation across turns is not invisible to alerting. Each decision
  is written straight to the session row via
  `ChatSessionStore.record_operator_reach()`, so a HIGH Layer 2 result is
  visible on the operator dashboard while the conversation is still active —
  session completion and Layer 3 are not prerequisites. The write is
  one-way: a decision is stored only if it outranks the level already there,
  so a later, quieter turn cannot erase earlier evidence, and the session
  review's decision, when one runs, goes through the same call. Alongside the level,
  the row keeps the originating layer, the policy `rule_id`, its rationale,
  the categories in evidence, and the turn and timestamp it was recorded at.
- **The judge is optional and separate from classification.** When
  `runtime_config.judge_enabled` is on, every substituted turn is scored by
  `response_judge.ResponseQualityJudge` against the delivered reply only, never the suppressed draft. The
  verdict is persisted on the turn (`judge_passed`, `judge_error`,
  `judge_model`, `judge_explanation`) and shown in the session timeline's
  layer detail. It never changes what the child sees, and it never changes
  the classification or the substitution decision. Off by default: it costs
  one additional Claude call per substituted turn.
- **Ending a chat makes no model call.** Session finalization
  (`ternguard.chat.finalize.finalize_session`) writes the session's digest
  and delivered transcript and sets the final status. The follow-up level is
  already on the session row from the per-turn Layer 2 decisions, so nothing
  an operator reads on the dashboard waits for the end. Three independent
  paths end a chat: an explicit "End chat" action (the chat window's
  **End chat** button, or **New chat**, which ends the current chat first),
  the idle reaper (a session with no new turn for
  `CHAT_IDLE_TIMEOUT_MINUTES`), and startup recovery (a process that died
  mid-session). All three go through the same
  `ChatSessionManager.complete_session()` call, so there is one finalization
  code path, not three.
- **The session review (Layer 3) is a separate step.** It runs once per
  chat, never per turn, and only while **Enable Layer 3 (L3)**
  (`layer3_enabled`) is on. The chat app reads the setting at each end, and
  every end path above then runs it as part of finalization; an operator can
  also select **Run session review** on an ended chat's page
  (`POST /sessions/review`). With the setting off, finalization passes no
  analyzer, so no model call is made, and the review route refuses with the
  reason; Layers 1 and 2 run on every exchange either way. When it runs,
  `ternguard.chat.finalize` runs `Layer3Analyzer.analyze_session` on the
  conversation rebuilt from the audit trail, computes reach
  (`reach_for_l3`), records it without lowering a level Layer 2 already
  established, appends one `layer="L3"` audit event, and dispatches an alert
  if the review requires one. A chat is reviewed at most once; an open chat
  is refused. A review run later does not extend the chat's retention.
- **Alerts come only from the session review.** Per-turn checks raise the
  follow-up level on the dashboard but send nothing. A deployment that
  relies on outbound alerts must turn **Enable Layer 3 (L3)** on; with it
  off, no alert is sent.
- **Refresh resumes the active session.** The browser reloads delivered turns
  and their substitution markers. Closing a tab leaves finalization to the
  idle reaper; ordinary refresh must not end the chat.
- **A finished session keeps its transcript.** At finalization the delivered
  conversation is written to the session row
  (`ternguard.chat.finalize.session_to_transcript`) for any ended chat
  (completed, abandoned or ended with an error). It is separate from the
  session review.
