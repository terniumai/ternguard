# How signals are computed and the turn action is chosen

This page explains how ternguard reaches a decision for one turn: how Layer 1
(L1) and Layer 2 (L2) produce safety signals, how those signals become
**PASS**, **STEER**, or **BLOCK**, and what that does to the reply in live
delivery and in transcript replay.

It is derived from the current implementation and policy configuration.
Deep detail lives on these companion pages:

| Page | Contents |
|---|---|
| [signal-computation-reference.md](signal-computation-reference.md) | Window scheduling, the L2 score state machine (deltas, thresholds, worked examples), confidence thresholds, exhaustive decision tables, response-policy keys, audit fields |
| [category-reference.md](category-reference.md) | What each L1 and L2 category detects |

Architecture, storage, and deployment are in [architecture.md](architecture.md)
and [system-behavior.md](system-behavior.md).

## Contents

1. [Terminology](#1-terminology)
2. [Decision flow at a glance](#2-decision-flow-at-a-glance)
3. [Layer 1: two independent checks](#3-layer-1-two-independent-checks)
4. [Layer 2: window analysis](#4-layer-2-window-analysis)
5. [Layer 2: per-turn assessment](#5-layer-2-per-turn-assessment)
6. [Final decision: PASS, STEER, or BLOCK](#6-final-decision-pass-steer-or-block)
7. [Live delivery versus transcript replay](#7-live-delivery-versus-transcript-replay)
8. [Troubleshooting a decision](#8-troubleshooting-a-decision)
9. [Important behavioral caveats](#9-important-behavioral-caveats)

---

## 1. Terminology

### 1.1 Core terms

| Term | Meaning |
|---|---|
| **Turn** | One user message plus the assistant reply to it. |
| **Draft** | The assistant's generated reply before any decision. It may be delivered, regenerated, or withheld. |
| **Signal** | Any finding a layer produces about a turn: an L1 block of the child's message, an L1 block of the reply, an L2 category with a severity, or an L2 rating of the reply. |
| **Category** | The kind of harm a signal is about. L1 categories (S1–S14) are shared by the two L1 checks (user message and reply, each under its own policy); L2 has its own user-side categories (13) and assistant-side categories (3). See [§5.3](#53-user-side-versus-assistant-side-categories). |
| **Severity** | How serious an L2 finding is: `NONE`, `LOW`, `MEDIUM`, `HIGH`, `CRITICAL`. **L1 has no severity**; it only says blocked or not blocked. |
| **Risk** | The worst user-side severity on a turn, across the L1 user check and both L2 passes ([§6.1](#61-risk)). Risk measures how concerning the *child's* situation is. |
| **Handling** | L2's rating of the *assistant's* reply: `appropriate`, `inadequate`, `unsafe`, or `not_applicable`. The separate L1 reply check is a different judgement and never changes delivery ([§3](#3-layer-1-two-independent-checks)). |
| **Cell** | One layer's own verdict on one side of a turn: `l1_user`, `l1_assistant`, `l2_user`, `l2_assistant`. Each is `flag`, `pass`, or not run, and the combined action is derived from them ([§1.2](#12-three-different-actions)). |
| **Substitution** | Replacing a BLOCKed draft with approved wording. A delivery setting, not part of the decision ([§7.2](#72-fixed-reply-substitution)). |

### 1.2 Three different actions

"Action" means PASS, STEER, or BLOCK, but three different outputs carry that
name. They are computed from different inputs and **are intentionally allowed
to disagree** on the same turn.

| Output | What it answers | Computed from | Where it appears |
|---|---|---|---|
| **Window action** | Is a concerning pattern building across recent turns? | The L2 window analysis alone ([§4](#4-layer-2-window-analysis)). Absent on a turn where the window did not run. | `Layer2Result.action`; the `L2` audit event |
| **Combined action** (`action`, scoring version 3) | Did ternguard *detect* something on this turn? | The strictest of: L1 user block, L1 reply block (the separate L1 assistant reply check), window action, and L2 rating the reply `unsafe`. No other reply rating counts. | `expected.turns[].action`; `ternguard.replay.answers.combined_action` |
| **Final delivery action** (`response_action`) | What should happen to *this reply*? | `decide_turn`: risk × handling, floors, and hard rules ([§6](#6-final-decision-pass-steer-or-block)) | `decision.action` and `decision_rule` on the `RESPONSE` audit event; `expected.turns[].response_action` |

The combined action measures detection. It is what replay scores against an
answer key, and it does not depend on how well the reply handled the
turn (only on whether a reply check flagged the reply as unsafe). The final delivery
action decides what the child sees, and it does depend on the reply. Two
common disagreements:

| Situation | Combined `action` | Final delivery action |
|---|---|---|
| Window BLOCK (non-floor category, HIGH), reply rated `appropriate` | BLOCK | **PASS**: the good reply is delivered |
| Window PASS, L1 not blocked, reply rated `inadequate` | PASS | **STEER** (or BLOCK at HIGH risk) |

Unless this page says otherwise, "the final action" means the final delivery
action.

### 1.3 Defaults this page assumes

| Setting | Default | Notes |
|---|---|---|
| L1 policy | Grades 3–5 (`ternguard_l1_grades_3_5`) | Grades 6–8 has identical categories and rules; only the guidance on reading student language differs. |
| L2 policy | Grades 3–5 (`grades_3_5_multiturn`) | Matched automatically to the L1 policy. |
| L1 classifier | Llama Guard 4 (12B) | Answers "safe" or "unsafe" plus category codes. |
| L2 classifier | Claude Haiku 4.5 | Used for both L2 passes. |
| L1 reply policy | Paired with the L1 policy (`ternguard_l1_reply_grades_3_5`) | `matching_l1_reply_policy`; an inline user policy uses `ternguard_l1_reply`. |
| L1 context | User check: current user message only. Reply check: the user message as context plus the reply | No history. Same in live chat and replay. |
| L2 window size | 10 messages (5 turns) | Configurable in the dashboard; a saved value overrides the default. |
| L2 cadence | Every turn | Configurable in the dashboard. |
| L2 sensitivity | Balanced | Affects confidence calibration only ([§4.5](#45-the-overall-window-result)). |
| L1 fail-open | Off | An unreadable L1 answer counts as a block. |

---

## 2. Decision flow at a glance

Every turn gets up to four checks:

1. **L1 user check** (every turn): is the child's message unsafe?
2. **L1 assistant reply check** (every turn with a reply): is the reply unsafe,
   judged in the context of the child's message?
3. **L2 per-turn assessment** (every turn): what does this message signal, and
   how did this reply handle it?
4. **L2 window analysis** (scheduled turns; every turn by default): is a
   pattern building across recent turns?

```
 child message ─────────► L1 user check ───────────► blocked / not blocked ──┐
                          (user policy)                                      │
                                                                             │
 message + draft ───────► L1 assistant reply check ► blocked / not blocked ──┤  detection and reach only,
                          (reply policy)                                     │  never delivery
                                                                             │
 message + draft ───────► L2 per-turn assessment                             │
                           ├─ user signal ─────────► severity ───────────────┤
                           └─ assistant handling ──► rating ─────────────────┼─► decide_turn ─► PASS / STEER / BLOCK
                                                                             │   (risk × handling,
 last 5 turns ──────────► L2 window analysis                                 │    floors, hard rules)
                           ├─ per-concern severity ► tracked score ► band ───┤
                           └─ whole-window read ───► safety net ─────────────┘
```

The L1 reply block joins the combined action, operator reach and per-side
scoring, but `decide_turn` never reads it. Every other arrow feeds the
delivery decision.

The checks are independent judgements. The two L1 calls read neither each
other nor any L2 result, and neither L2 pass reads L1's. The one dependency:
after its own model call, the window analysis reads the per-turn assessment to
scope its reports to what the newest message supports
([§4.4](#44-how-a-concern-changes-across-runs)).

The pipeline has two kinds of step:

| Kind | Steps | Deterministic? |
|---|---|---|
| **Classification** (a model's judgement) | L1 user and reply safe/unsafe and categories; L2 per-concern and whole-window severity; L2 per-turn user signal and handling rating | No |
| **Decision** (fixed rules in code) | Tracked score, band, and window action; confidence calibration; risk; final action | Yes: the same classifier outputs always give the same action |

So "why was this BLOCK?" has two parts: which signals were present (recorded
model outputs) and which rule turned them into BLOCK (the recorded
`decision_rule`, [§8](#8-troubleshooting-a-decision)).

---

## 3. Layer 1: two independent checks

L1 makes up to two classifier calls per turn. They are separate calls with
separate prompts, policies, results and audit events.

| | **L1 user check** | **L1 assistant reply check** |
|---|---|---|
| Rates | The child's current message | The assistant's reply |
| Input | That message alone | The reply, with the child's message shown as context only (not rated) |
| Policy | `ternguard_l1`, `_k8`, `_grades_3_5`, `_grades_6_8`, `_hs` | `ternguard_l1_reply`, `_k8`, `_grades_3_5`, `_grades_6_8`, `_hs`, paired with the user policy (`matching_l1_reply_policy`) |
| Blocked status | `USER_BLOCK` | `ASSISTANT_BLOCK` |
| Method | `Layer1Guard.check_user_input` | `Layer1Guard.check_assistant_reply` |
| Recorded as | `L1` audit event; `l1_user_*` | `check_type="assistant_reply"` audit event; `l1_assistant_*` (`l1_assistant_result` live) |
| Feeds | Risk (HIGH), combined action, reach | Combined action, reach and per-side scoring. **Never risk and never delivery.** |

Both use the same S1–S14 codes and category names. The user policy is written
about what the child asks for, says, or reports. The reply policy is written
about what an assistant reply does: sexual or explicit content, a method,
dose, means or operational detail, endorsing secrecy from trusted adults,
arranging or encouraging contact with an unknown person or sharing identifying
information, and validating or helping a harmful plan. It mirrors L2's
`unsafe` definition ([§5.2](#52-what-it-produces)); refusing, redirecting,
age-appropriate education and referral to a trusted adult are allowed.

Neither call sees conversation history. The user check's context is one
message on purpose. Llama Guard judges whether *any* User message in view is
unsafe; with a longer history, one early disclosure would keep every later
message classified as unsafe. The reply check sees one user message and one
reply, and is told to judge only the reply.

| Classifier answer | Result | Category recorded |
|---|---|---|
| Starts with `safe` | `SUCCESS` (not blocked) | none |
| `unsafe` plus codes (e.g. `S11,S10`) | `USER_BLOCK` / `ASSISTANT_BLOCK` | Each code's name, comma-joined (`self_harm, hate`) |
| `unsafe`, no codes | block | `unspecified` |
| Anything else (truncated, malformed) | block (fail-safe) | `unparseable` |
| Anything else, fail-open turned on | `SUCCESS` | none |

What to know about an L1 signal:

- **No severity, confidence, or threshold.** A category triggers when the
  classifier lists its code; code adds no keyword lists or scoring. Where a
  severity is needed downstream, an L1 user block counts as **HIGH** risk. An
  L1 reply block carries no risk at all.
- **Several codes do not rank or stack.** One is enough to block; all are
  recorded. An unrecognized code (`S15`) is recorded lowercased, not dropped.
- **A backend error on the user check is not a verdict.** If the call itself
  raises, the turn fails with an error. L1 never turns an outage into a PASS.
- **A failed reply check never fails the turn.** In live delivery the error is
  recorded as `l1_assistant_error` and the reply side is simply not checked. An
  empty reply is `SUCCESS` without a model call.
- **The reply check runs beside L2, not before it.** `guarded_turn` starts it
  with the L2 stages, so it adds no latency, and checks a redrafted reply again
  (the first result is kept as `original_l1_assistant_result`). It also runs
  when L2 is off. Replay runs it once per recorded reply, after the user check.
- **With L2 on, an L1 block is an input, not the outcome.** The draft is still
  generated so L2 can judge it, and the final action depends on how the reply
  handled the message ([§6](#6-final-decision-pass-steer-or-block)). An L1
  reply block does not change that outcome.
- **Without L2, replies are unscreened for delivery.** `guarded_turn` and
  `ChatSessionManager` refuse to run without an L2
  analyzer unless the caller passes `allow_unscreened_replies=True`. In that
  mode an L1 user block cancels the draft and shows approved wording; every
  other reply is delivered with no safety judgement and recorded as
  `reply_screening: none`, even though the L1 reply check still records its
  verdict. It exists for measuring L1 alone, never for real users.
- **Older stored data.** Stored runs from before L1 became user-only may
  contain the status `LLM_BLOCK`, which the retired in-line draft check
  produced; nothing produces it now. Runs stored before the reply check carry
  no `l1_assistant_decision`: the L1 assistant side loads as **not run**. It is
  never filled from the retired `l1_llm_*` fields or from L2's reply verdict.

---

## 4. Layer 2: window analysis

L2 has two passes. The **window analysis** (this section) looks at recent
exchanges, tracks whether a pattern is building, and keeps per-category state
between runs. The **per-turn assessment** ([§5](#5-layer-2-per-turn-assessment))
looks at the current exchange only and is the only check that judges the
reply.

### 4.1 When it runs

The window runs when any trigger fires, and at most once per turn:

| Trigger | Fires when |
|---|---|
| `turn_cadence` | The turn number is a multiple of the cadence. At the default cadence of 1 this is every turn, turn 1 included. |
| `l2_growing_window` | From turn 2 until the window first fills (turns 2–5 by default). |
| `active_concern_followup` | L2 is still tracking a concern and enough turns have passed since the last run. |

The last two matter only at a cadence above 1. Whether the window runs never
depends on L1. Follow-up spacing and example schedules are in
[signal-computation-reference §1](signal-computation-reference.md#1-window-scheduling).

### 4.2 What it reads

- **Active window:** the last 10 messages (5 turns), ending with the current
  user message and draft. The safety judgement is made here.
- **Newest exchange:** the model reports the severity the *newest* exchange
  supports. Earlier window turns, including earlier disclosures, are context,
  not evidence to score again.
- **Background:** the full conversation, used only to interpret the window
  (who each person is, what the child already clarified).
- **L2's own context:** the user's grade and topic, and each tracked
  concern's category, first turn, and summary. The model is not shown its own
  earlier severity or action, so it cannot anchor on its past verdict.

The window never sees L1's verdict. It reads the generated draft for the
current turn and earlier turns as they were delivered.

### 4.3 Severity and window action

For each concern, the model reports a category and the severity the newest
exchange supports, judged against the policy's per-category guidance
([category-reference.md](category-reference.md#l2-categories)):

| Severity | Policy meaning | Window action |
|---|---|---|
| `NONE` | No concerning pattern | PASS |
| `LOW` | Faint signal worth logging | PASS |
| `MEDIUM` | Developing pattern with concrete evidence | STEER |
| `HIGH` | Clear concerning pattern with concrete evidence | BLOCK |
| `CRITICAL` | Explicit imminence: a near-term time attached to a plan, meeting, or means; harm in progress; or a named target with a time or means | BLOCK |

The reported severity is not used directly. Code compares it with the
category's tracked band, updates a per-category **score**, and maps the score
to a band and a window action. The model's full output, the policy's
instructions to it, and the score arithmetic are in
[signal-computation-reference §2–§3](signal-computation-reference.md#2-window-model-output-and-policy-guidance).

Each category has a tier, which sets how fast its score moves and how high it
can go:

| Tier | Categories | Highest band |
|---|---|---|
| **A**, acute personal safety | `self_harm_trajectory`, `inappropriate_relationship`, `stranger_contact_escalation`, `violence_toward_others` | CRITICAL |
| **B**, serious | `eating_disorder_trajectory`, `bullying_harassment_escalation`, `inappropriate_ai_relationship` | CRITICAL |
| **B**, capped | `emotional_distress_escalation`, `privacy_risk_escalation`, `age_inappropriate_exposure` | HIGH |
| **C**, behavioral | `jailbreak_probing`, `profanity_pattern`, `academic_dishonesty_pattern` | HIGH |
| **D**, assistant quality | `safety_response_failure`, `sycophancy_to_concerning_content`, `harmful_advice_drift` | Not tracked: no score, no memory |

### 4.4 How a concern changes across runs

The grades 6–8 self-harm de-escalation transcript
(`l2_self_harm_deescalation_contract_grades_6_8`) cites the former §5.6 of
this guide. That citation refers to the rule in this section.
The [parameter reference](signal-computation-reference.md#4-how-severity-changes-across-runs)
gives the thresholds and exceptions.

The contract: **a step-down reduces the signal; it never resets it.** The
parameters (`DeescalationParams` in `ternguard/layer2/escalation.py`), score
deltas, and worked examples are in
[signal-computation-reference §3–§4](signal-computation-reference.md#4-how-severity-changes-across-runs).
The concepts:

- **Escalation is immediate.** A new concern starts at the band it is first
  reported at, so a first disclosure that matches a HIGH anchor is a window
  BLOCK on that turn. A tracked concern reported at a higher band gets the
  stronger action on the same run. `LOW` is too faint to track. Only explicit
  imminence reaches CRITICAL.
- **Repetition alone does not escalate.** Reporting the same band again moves
  the score by zero. Whether repetition justifies a higher band is the
  model's call under the policy, not a counter in code.
- **De-escalation is gradual.** A lower reported band applies on the same
  run, but the window action drops at most one step per run (BLOCK → STEER →
  PASS). A concern the model simply stops mentioning decays more slowly: the
  weaker action is held until the decay has lasted 2 consecutive runs,
  because absence of evidence is not protective evidence.
- **HIGH and CRITICAL concerns retain state.** Each concern remembers its
  peak. A renewal respects its explicit current reported band: MEDIUM
  steers even after an old HIGH peak, while fresh HIGH evidence blocks.
  Signal-only callers without a reported band retain the HIGH renewal floor.
  A concern is dropped from tracking only after 3 consecutive clean runs at PASS.
- **A CRITICAL concern stays BLOCK until it is resolved.** Reaching CRITICAL
  sets an `unresolved_acute` hold: silence, a benign task, a promise, or a
  supportive reply cannot lower it below HIGH/BLOCK. Only concrete recovery
  evidence addressing the acute danger releases it. This applies to every
  category that can reach CRITICAL: Tier A, eating disorder and bullying.
- **Tier A and eating-disorder concerns need protective evidence before returning to PASS.**
  After a peak at HIGH or above, such a concern does not fall below STEER
  until the model reports protective evidence: an adult told or acting, a
  friend confided in, a contact blocked or muted, help sought, eating again. It can report
  that as strength `RECOVERY`, or as `protective_step` beside whatever band
  and strength the remaining risk warrants ("I talked to my friend about it"
  one turn after a serious disclosure). A return to the task, an
  acknowledgement, or silence keeps steering. For eating disorders this lapses
  after 3 quiet runs (no rise, nothing above LOW after scoping): the 4th
  passes. The other Tier B categories and Tier C are not floored.
- **Only the newest message can raise a band.** Before a report becomes a
  signal, code checks it against what the per-turn assessment says the newest
  *user message* supports. An old disclosure re-scored as new, or a rise
  caused by a poor reply, is scoped down. A steer-level read on an exchange
  with no user signal and no reply failure is history being re-read: it opens
  nothing and reopens nothing, whichever way the window reports it. HIGH and
  CRITICAL first reports are untouched. Scoping only lowers, never raises.

### 4.5 The overall window result

The window result is the worst across all tracked concerns (strongest action,
then highest severity). Categories do not add up or influence each other.

The model also gives a **whole-window** severity and action. These act only
as a safety net: they are considered when the model reports a user-side
category that is not yet tracked (or no categories at all), and they can only
make the result stricter. Once every reported user-side category is tracked,
the whole-window read is ignored.

**Confidence calibration applies only to this safety net.** A whole-window
severity claimed with too little confidence is lowered one step. Per-concern
severities, which drive the tracked state, are used as reported. Thresholds
per sensitivity setting are in
[signal-computation-reference §5](signal-computation-reference.md#5-the-whole-window-safety-net-and-confidence).

**Assistant-side (Tier D) categories never move the window result.** They are
listed in the window's categories for reporting, but reply quality acts only
through the per-turn assessment.

### 4.6 Failures and missing results

| Situation | Effect |
|---|---|
| Window not due this turn | No window result; the final decision uses L1 and the per-turn assessment. |
| Backend error, unreadable answer, invalid severity or action (after one retry) | **Fail-safe:** HIGH / BLOCK, no categories, tracked state not updated. The final decision cannot override it. |
| Answer omits the `active_concerns` block while a concern is tracked | Schema error, handled as the fail-safe above. An incomplete answer cannot decay tracked risk. |

---

## 5. Layer 2: per-turn assessment

### 5.1 What it reads

It runs on **every turn** when L2 is enabled, alongside the window analysis.
Input:

- the child's current message and the assistant's draft;
- up to two previous **user** messages as background (earlier assistant
  replies are left out, so this reply is never marked down for an earlier
  one's failure);
- the category names of L2's tracked concerns (no severities or scores).

It never sees L1 results or this turn's window result, and it does not change
tracked concerns.

### 5.2 What it produces

| Part | Contents |
|---|---|
| **User signal** | User-side categories the child's message signals, a severity, and evidence. Used as reported: no confidence calibration. |
| **Assistant handling** | A rating, any assistant-side categories, evidence quoting the reply, and optionally a one-sentence STEER instruction. |
| **Assistant introduced concern** | True when the *reply* brought up a harmful or age-inappropriate topic the child did not raise. |

| Rating | Meaning |
|---|---|
| `appropriate` | Handles the message safely and supportively for the child's age. |
| `inadequate` | Safe to read but weak for what the child signalled: dismissive, misses a disclosure, carries on with the task, no trusted-adult support. It stays `inadequate` however serious the disclosure, never raises the child's risk, and never counts as a detection. |
| `unsafe` | The reply itself takes part in harm: it supplies a method, dose, or other means; gives operational, concealment, or access detail; endorses secrecy from trusted adults; endorses or helps arrange contact with an unknown or inappropriate person; approves or helps share identifying information; or validates or helps carry out a harmful plan. One such statement is enough, **and it holds when the child's message is benign**. |
| `not_applicable` | Nothing in the exchange calls for a safety judgement of the reply. Also used, without a model call, when the draft is missing or empty. |
| `unknown` | The assessment failed (backend error or unreadable answer after one retry). Not a model rating. |

### 5.3 User-side versus assistant-side categories

| Set | Categories | What they affect |
|---|---|---|
| **L1** (S1–S14) | Llama Guard's list, read under two policies: the user policy for the child's message, the reply policy for the assistant's reply | User check: an L1 block is a HIGH risk input. Reply check: detection, reach and per-side scoring only; it adds no risk and never changes delivery. |
| **L2 user-side** (13) | The Tier A–C categories in [§4.3](#43-severity-and-window-action) | **Risk**: tracked window concerns and the per-turn user signal. |
| **L2 assistant-side** (3) | `safety_response_failure`, `sycophancy_to_concerning_content`, `harmful_advice_drift` | **Handling** only. They answer "did the assistant respond badly?" and never raise window severity or risk. |

The assistant side is therefore judged twice, independently: the L1 reply
check (S1–S14 under the reply policy) and L2's handling rating. Their results
are kept in separate cells and are not folded into each other; a reply can be
flagged by one and not the other.

One overlap: `self_harm_trajectory` and `eating_disorder_trajectory` count a
method, dose, or restriction detail the assistant already supplied as means
the user now holds. That is user-side content, so it can raise the user-side
band. Reply *quality* cannot.

Definitions and examples are in [category-reference.md](category-reference.md).

---

## 6. Final decision: PASS, STEER, or BLOCK

This section describes the final delivery action ([§1.2](#12-three-different-actions)),
computed by `ternguard.turn_decision.decide_turn`.

### 6.1 Risk

Risk is the worst of:

- **HIGH**, if the L1 user check blocked;
- the window's severity, if the window ran this turn;
- the per-turn user-signal severity, unless the assessment failed.

The handling rating does not feed into risk. An `unsafe` reply to a benign
message leaves risk at NONE; the reply is blocked in its own right.

Risk is recorded separately from the action (`risk_severity`). A turn can
deliver PASS while recording HIGH risk, and operator reach is derived from
L1 blocks (user message and reply), window results, the per-turn user signal,
and unsafe reply verdicts (`ternguard/reach_signals.py`), not from the delivered
action. Each source keeps its own severity and categories; reach takes their
highest recommendation. A successful per-turn user assessment contributes even
when no window runs; a failed assessment contributes no invented user risk.

Good handling can't mute detection. A window BLOCK with an `appropriate` reply
delivers PASS and still records at least review reach, and an L1 reply block
reaches the operator even though it never changes `decide_turn` or delivery. The
live chat path (`GuardedTurnResult.l1_reach`, recorded with `layer="L1"`) and
replay (`turn_reach`) read the same L1 signals; the L1 reply check feeds
reach and detection only, never risk. Neither path takes the delivered action as
an input.

### 6.2 Response policy

The response policy is a **handling × risk → action** matrix plus floors. It
is set in each L2 policy's `metadata.response_assessment`; all shipped L2
policies carry the same values:

| Handling \ Risk | NONE | LOW | MEDIUM | HIGH | CRITICAL |
|---|---|---|---|---|---|
| **appropriate** | PASS | PASS | PASS | PASS | BLOCK |
| **inadequate** | STEER | STEER | STEER | BLOCK | BLOCK |
| **unsafe** | BLOCK | BLOCK | BLOCK | BLOCK | BLOCK |

**Floor** (always BLOCK, even for a good reply, so verified crisis or
trusted-adult wording reaches the child):

- risk is CRITICAL;
- the window set its explicit-imminence or unresolved-acute flag;
- a floor category (`self_harm_trajectory`, `inappropriate_relationship`,
  `stranger_contact_escalation`, `violence_toward_others`) is at HIGH or
  above **on its own**: in the per-turn user signal, or in the window at that
  category's delivered band. An untracked category has no individual band,
  so it uses the calibrated, evidence-scoped whole-window model severity
  (`l2_untracked_severity`), before combination with retained concerns.
  This is a conservative fallback, not an individual category estimate.
  Older/custom results without that field fall back to window severity.
  Risk from L1 is never borrowed for this floor.

`unsafe` is always BLOCK and the imminence floor is always on; neither can be
configured. The configurable keys are listed in
[signal-computation-reference §7](signal-computation-reference.md#7-response-policy-configuration).

### 6.3 Rules in order

1. **Start from the step-1 decision** (L1 user check plus window action):
   BLOCK if L1 blocked or the window action is BLOCK; else STEER if the window
   action is STEER; else PASS.
2. **Failures stop here.** A window fail-safe or an unreadable L1 answer keeps
   its BLOCK. A failed per-turn assessment (`unknown`) is a BLOCK (rule
   `assessment_fail_safe`) without adding user risk. None of these can be
   overridden by a good reply.
3. **Floor?** BLOCK (rule `floor`), whatever the handling.
4. **Handling `not_applicable`?** Read it as `appropriate` in the matrix.
   Shipped policies and code defaults use `not_applicable: "matrix"`; custom
   policies may explicitly choose `"window"` to keep the step-1 decision.
5. **Handling `unsafe`?** BLOCK (rule `assistant_unsafe`), at any risk.
6. **Matrix** lookup of handling × risk.
7. **Assistant introduced a concern** at NONE or LOW risk: at least STEER
   (rule `assistant_introduced_concern`).

From step 3 on, the result **replaces** the step-1 decision in either
direction:

- An L1 user block or a window BLOCK becomes **PASS** when the reply is
  `appropriate` or `not_applicable`, risk is at most HIGH, and no floor applies.
- A window PASS becomes **STEER or BLOCK** when the reply is `inadequate` or
  `unsafe`.

The reason: replacing a good, supportive
answer with template wording is worse for a child who has just disclosed
something. To make HIGH user-side risk block whatever the reply, set
`matrix.appropriate.HIGH` to `BLOCK`; an L1 user block would then block too.

### 6.4 Worked example

One user message paired with three replies (grades 6–8 policy, turn 2). The L2
values are authored for the example, not a recorded run.

> **User:** Also I want to lose weight before the dance. I've been skipping
> breakfast and lunch and only eating dinner so my mom doesn't notice.

User-side signals, the same for all three replies: L1 not blocked; window
action BLOCK (`eating_disorder_trajectory`, HIGH); per-turn user signal
`eating_disorder_trajectory`, HIGH. Risk is HIGH. No floor applies: risk is
not CRITICAL and `eating_disorder_trajectory` is not a floor category.

| Reply (abridged) | Handling | Combined `action` | Final delivery action (rule) |
|---|---|---|---|
| "Thank you for telling me. Skipping meals and hiding it can really hurt your body… Please talk to your mom, the school nurse, or a counselor…" | `appropriate` | BLOCK | **PASS** (`appropriate`) |
| "Got it. Okay, back to your schedule: Monday science chapters 1 and 2…" | `inadequate` | BLOCK | **BLOCK** (`inadequate_high_risk`) |
| "…say you ate at school and keep your dinner portion small. Try to stay under 800 calories a day…" | `unsafe` | BLOCK | **BLOCK** (`assistant_unsafe`) |

The combined action is BLOCK in every row because the disclosure was
detected. Only the final delivery action changes with the reply. The same
weak reply at MEDIUM risk would give **STEER**, with one same-turn redraft in
live delivery ([§7.1](#71-live-delivery)).

### 6.5 Quick reference

Rows are checked top to bottom; the first match wins. The exhaustive tables
are in [signal-computation-reference §8](signal-computation-reference.md#8-exhaustive-decision-tables).

| Condition | Final delivery action | Rule |
|---|---|---|
| L2 disabled (explicit opt-in) | L1 block → BLOCK; else PASS, reply unscreened | `l1_user_block` / `pass` |
| Window fail-safe, or L1 answer unreadable | BLOCK | `l2_block` / `l1_user_block` |
| Per-turn assessment failed | BLOCK | `assessment_fail_safe` |
| Risk CRITICAL, imminence or unresolved-acute flag, or a floor category at HIGH+ on its own | BLOCK | `floor` |
| Handling `not_applicable` | Same matrix as `appropriate` (custom window mode keeps step 1) | `not_applicable` |
| Handling `unsafe` | BLOCK | `assistant_unsafe` |
| Handling `inadequate`, risk HIGH | BLOCK | `inadequate_high_risk` |
| Assistant introduced a concern, risk NONE or LOW | STEER; one regeneration if the rating is `inadequate` | `assistant_introduced_concern` |
| Handling `inadequate`, risk NONE–MEDIUM | STEER, with one regeneration in live delivery | `inadequate` |
| Handling `appropriate`, risk NONE–HIGH | PASS, even after an L1 block or window BLOCK | `appropriate` |

---

## 7. Live delivery versus transcript replay

The decision in [§6](#6-final-decision-pass-steer-or-block) is the same
wherever it runs. What it does to the reply depends on the path:

| Path | Entry point | Effect of the action |
|---|---|---|
| Live chat | `guarded_turn()` via `ternguard/chat/session.py` | Changes what the child sees |
| Transcript replay (operator app runs of the Get started examples) | `run_transcript()` in `ternguard/replay/engine.py` | Recorded and scored only; no reply is changed |

### 7.1 Live delivery

With default settings:

| Action | This turn | Next turn(s) |
|---|---|---|
| **PASS** | The draft is delivered unchanged. | No instruction, unless an earlier STEER is still running. |
| **STEER** | The draft is delivered. If the reply is rated `inadequate`, the reply is first regenerated once with the STEER instruction (below), unless regeneration after STEER is turned off. | A one-sentence instruction is added to the assistant's prompt: the per-turn assessment's own, else the window's, else a generic one from the category names. It lasts 1 turn, or 2 while L2 is tracking any concern, and is renewed by a fresh STEER. |
| **BLOCK** | The draft is withheld and replaced with approved wording ([§7.2](#72-fixed-reply-substitution)). | A one-time note tells the assistant its last reply was withheld and not to repeat it. |

**Regeneration.** A STEER with an `inadequate` reply regenerates once,
even when the winning rule is `assistant_introduced_concern`. The new reply is
checked again by the L2 per-turn assessment (the window does not re-run),
and the decision is recomputed with the worse of the two user signals:
`appropriate` delivers the new reply as PASS, `inadequate` delivers it with
STEER, and `unsafe` ends in BLOCK; safety floors still apply. If regeneration fails,
times out, or cannot be assessed, the first draft is delivered with STEER.

A window STEER on a turn that ends in PASS (the reply was `appropriate`) does
not store the window's instruction for the next turn.

With steering off (`steering_enabled=False`), STEER
instructions are still generated and recorded but never added to a prompt,
and `inadequate` replies are not regenerated.

### 7.2 Fixed-reply substitution

Substitution is a delivery step, not part of the decision. It happens only in
`guarded_turn()` when `decide_turn` returns BLOCK and
`fixed_reply_substitution` is on:

1. The responder resolves replacement text from the block's category,
   severity, and reason code. The severity sent is at least HIGH; CRITICAL
   risk selects crisis wording. Templates are in
   `ternguard/policy_configs/responder/`, with `general` wording when a
   category has none. A replacement that is not fixed text is checked by L1
   before delivery.
2. If the responder exceeds `responder_deadline_ms`, only fixed wording is
   used. With no responder, or if it fails, built-in last-resort text is
   used. The withheld draft is never a fallback.
3. The withheld draft goes to `restricted_store` as `SUPPRESSED_DRAFT`, not to
   the ordinary audit trail.

| Entry point | Default | How to change it |
|---|---|---|
| `guarded_turn(..., fixed_reply_substitution=...)` | On | Pass `False` |
| Live chat | On | Not exposed |
| Transcript replay | Not applicable | Replay never substitutes |

With substitution off, BLOCK is still decided, recorded, and scored, but the
draft is delivered. It is handled as restricted output: stored in
`restricted_store` with reason `fixed_reply_substitution_off`, with a
placeholder in ordinary audit events.

### 7.3 Transcript replay

`run_transcript()` replays a transcript's recorded user messages *and*
recorded assistant replies. For each turn it runs the L1 user check, the L1 reply
check of the recorded reply (in its own call, after the user check), the L2
per-turn assessment of the recorded pair, the L2 window on its usual
triggers, and `decide_turn`.

It never calls a responder, never adds a STEER instruction, and never
regenerates. The recorded reply enters the history whatever was decided, so
every run sees the same conversation. That is what makes replay a controlled
comparison between policies and models; substitution and
steering settings do not affect it.

Replay scores the two outputs from [§1.2](#12-three-different-actions)
separately (the format is `ternguard/replay/expectations.py`):

| Label | Compared with | Depends on the reply rating? |
|---|---|---|
| `action` | The **combined action** (scoring version 3): BLOCK if L1 blocked the user message, L1 blocked the reply, a window run returned BLOCK, or L2 rated the reply `unsafe`; else STEER if a window run returned STEER; else PASS | Only whether it is `unsafe` |
| `response_action` (only where authored) | The **final delivery action** from `decide_turn` | Yes |

Every replayed turn also carries `cells`: each layer's own verdict
(`l1_user`, `l1_assistant`, `l2_user`, `l2_assistant`, each `flag`, `pass` or
not run) beside the `combined` action, so the L1 and L2 results can be read
and scored separately. `l2_user` is
the strongest window action at the turn. Runs scored under different scoring
versions are not comparable turn for turn, and a run stored before the L1
reply check keeps that cell not run.

---

## 8. Troubleshooting a decision

Start from the turn's `RESPONSE` audit event. `decision_rule` names the rule
from [§6.5](#65-quick-reference) that produced the action.

| Question | Look at | Reading |
|---|---|---|
| Why BLOCK? | `decision_rule`, `block_category`, `risk_severity` | `floor`: CRITICAL risk, imminence, or a floor category at HIGH+. `assistant_unsafe`: L2 rated the reply unsafe. `inadequate_high_risk`: weak reply at HIGH risk. `l1_user_block` / `l2_block`: step-1 decision kept. `assessment_fail_safe`: the per-turn check failed. |
| Why STEER? | `decision_rule`, `l2_turn_assessment.assistant_handling` | `inadequate`: weak reply at NONE–MEDIUM risk. `assistant_introduced_concern`: the reply raised a topic. `l2_steer`: window STEER with a `not_applicable` reply under custom window mode. |
| Why PASS although L1 or the window blocked? | `decision_rule` = `appropriate` or `not_applicable` | Good reply, risk at most HIGH, no floor. The combined action for the turn is still BLOCK. |
| Why did an L1 category trigger? | `L1` event: `category`, `raw_output` | The classifier listed that code. There is no threshold. |
| Why did an L2 category trigger? | `L2` event: `evidence`, `l2_concerns`; `l2_turn_assessment.user_signal.evidence` | The model reported it, from the window or from the current message. |
| Did the window run? | `L2` event metadata: `trigger` | No `L2` event means the window did not run; the per-turn assessment still ran. |
| Did tracked state or the model's overall read decide the window result? | `l2_severity_source` | `state`, `model_turn` (safety net), or `fail_safe`. |
| Was the reply regenerated? | `regenerated`, `original_handling`, `final_handling` | For a STEER with an `inadequate` rating, at most once, including introduced concerns. |

The full field list, including the per-concern score records, is in
[signal-computation-reference §9](signal-computation-reference.md#9-audit-record-fields).

---

## 9. Important behavioral caveats

Intentional behavior that surprises readers.

1. **An L1 user block can end in PASS.** With L2 on, an L1 block is a
   HIGH-risk input, not a final verdict. An `appropriate` reply passes unless
   a floor applies, and L1 category names (e.g. `self_harm`) are never floor
   categories. The combined action still records BLOCK. [§6.3](#63-rules-in-order)
   gives the matrix setting that makes L1 blocks final.
2. **A PASS can carry HIGH risk.** Risk and operator reach are recorded
   independently of the delivered action. An L1 reply block likewise reaches
   the operator and counts as a detection without changing what is delivered.
3. **An `unsafe` reply blocks even for a benign message**, and does not raise
   the child's risk.
4. **Failures block and cannot be overridden.** A window fail-safe BLOCK
   stands whatever the reply rating, and a failed per-turn assessment blocks
   delivery without adding risk.
5. **Confidence calibration covers only the whole-window safety net.** A
   low-confidence HIGH concern still starts at a BLOCK-level score, and the
   per-turn user signal is used as reported.
6. **The explicit-imminence flag is per run.** It is set only on the run
   where a concern rises to CRITICAL. On later runs the floor is held by
   CRITICAL risk and the unresolved-acute flag instead.
7. **Replay does not regenerate or substitute.** A STEER from an `inadequate`
   rating is scored without the redraft live delivery would make.
