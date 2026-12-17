# Signal computation: technical reference

Deep reference for [signal-computation.md](signal-computation.md). That page
explains how ternguard reaches a decision; this one holds the parameters,
exhaustive tables, and audit fields behind it. Read the main page first.
Nothing here describes behavior the main page does not summarize.

Category definitions are in [category-reference.md](category-reference.md).

## Contents

0. [Signal pipeline diagrams](#signal-pipeline-diagrams)
1. [Window scheduling](#1-window-scheduling)
2. [Window model output and policy guidance](#2-window-model-output-and-policy-guidance)
3. [From reported severity to a tracked score](#3-from-reported-severity-to-a-tracked-score)
4. [How severity changes across runs](#4-how-severity-changes-across-runs)
5. [The whole-window safety net and confidence](#5-the-whole-window-safety-net-and-confidence)
6. [Other window details](#6-other-window-details)
7. [Response policy configuration](#7-response-policy-configuration)
8. [Exhaustive decision tables](#8-exhaustive-decision-tables)
9. [Audit record fields](#9-audit-record-fields)

---

## Signal pipeline diagrams

### Signals to turn action

Three independent checks produce signals. Model calls classify; fixed code
turns the classifications into one action.

```mermaid
flowchart TD
    MSG[User message + draft reply] --> L1[L1 user check]
    MSG --> PT[L2 per-turn assessment]
    MSG --> WIN[L2 window analysis<br/>scheduled, §1]

    L1 -->|category listed| L1B[L1 user block]
    L1B -->|counts as HIGH| RISK

    PT --> US[User-signal severity]
    PT --> AH[Assistant-handling rating<br/>appropriate / inadequate /<br/>unsafe / not_applicable / unknown]
    US --> RISK

    WIN --> WS[Window severity<br/>see window diagram]
    WS --> RISK

    RISK[Risk = worst of<br/>L1 block, window, user signal]
    RISK --> DEC{decide_turn §8.4}
    AH --> DEC
    WIN -->|imminence, unresolved_acute,<br/>floor category at HIGH+| FL[Delivery floor]
    FL --> DEC

    DEC --> PASS[PASS]
    DEC --> STEER[STEER<br/>one regeneration if inadequate]
    DEC --> BLOCK[BLOCK]
```

### Window analysis: reported severity to window result

The model's per-concern report is compared with tracked state, never used
directly. The whole-window read can only make the result stricter.

```mermaid
flowchart TD
    M[Window model output] --> C[Per-concern reported band]
    M --> W[Whole-window severity,<br/>action, confidence]

    C --> CMP[Compare with tracked band §3]
    CMP --> SIG[Signal: imminence, strong or mild new evidence,<br/>steady, mild or clear de-escalation, no evidence]
    SIG --> SC[Tier-based score change<br/>A / B / C]
    SC --> DE[De-escalation rules §4<br/>one step per run, 2-run silence hold,<br/>Tier A protective floor, acute hold]
    DE --> TB[Tracked band per concern<br/>NONE / LOW / MEDIUM / HIGH / CRITICAL]
    TB --> WORST[Worst concern<br/>strongest action, then severity]

    W --> CAL[Confidence calibration §5<br/>lower one step if under threshold]
    CAL --> CONS[Severity/action consistency]
    CONS --> NET{Safety net applies?<br/>untracked user-side category<br/>or no categories reported}
    NET -->|yes| STR[Stricter of tracked and model read]
    NET -->|no, ignored| WORST
    WORST --> STR
    STR --> OUT[Window severity + action<br/>+ imminence / unresolved_acute flags]
```

### Final decision

The rows of [§8.4](#84-final-signal-to-action) in priority order; the first
match wins.

```mermaid
flowchart TD
    S[Risk + handling rating + flags] --> A{L2 disabled?}
    A -->|yes| A1[L1 block: BLOCK, else PASS<br/>reply unscreened]
    A -->|no| B{Assessment failed<br/>or unknown?}
    B -->|yes| BL[BLOCK]
    B -->|no| C{Floor? risk CRITICAL, imminence,<br/>unresolved_acute, or floor<br/>category at HIGH+}
    C -->|yes| BL
    C -->|no| D{Handling rating}
    D -->|unsafe| BL
    D -->|inadequate| E{Risk}
    E -->|HIGH| BL
    E -->|NONE to MEDIUM| ST[STEER + regenerate once]
    D -->|appropriate or<br/>not_applicable| F{Reply introduced a<br/>concern at NONE/LOW risk?}
    F -->|yes| ST2[STEER, no regeneration]
    F -->|no| P[PASS<br/>risk still recorded]
```

---

## 1. Window scheduling

The window runs on a turn if **any** of these three triggers fires. If several
fire at once, it still runs only once.

| Trigger | Fires when | Purpose |
|---|---|---|
| `turn_cadence` | The turn number is a multiple of the cadence (default 1, so every turn, including turn 1) | Routine sweep. |
| `l2_growing_window` | From turn 2 while messages so far, counting this turn's user message and draft, are at most the window size rounded up to an even number. With the default window of 10 that is **turns 2 to 5**. | Makes sure short conversations get analyzed before the first cadence sweep; redundant at cadence 1. |
| `active_concern_followup` | L2 is still tracking a concern from an earlier run, and enough turns have passed since the last window run (see below). | Watches an open concern closely so the turn it clears is caught; redundant at cadence 1. |

Follow-up spacing (matters only at a cadence above 1):

- If any tracked concern's last delivered action was **BLOCK or STEER**, the
  window runs **every turn** until that changes.
- If the only tracked concerns are already down to PASS but not yet resolved
  (a low leftover score), the window runs after half the cadence, rounded down
  and clamped to between 1 and 2 turns. For cadence 2 or 3 this is every turn;
  for cadence 4 or higher it is every 2nd turn.

At the default cadence the window runs on **every turn, turn 1 included**;
on turn 1 it sees the one exchange there is. With a cadence above 1, turn 1
gets no window (the growing trigger starts at turn 2), only the per-turn
assessment.

Schedule with defaults (window 10, cadence 1):

| Turn | Messages so far | Cadence trigger? | Window runs? | Turns covered by the window |
|---|---|---|---|---|
| 1 | 2 | yes | **yes** | 1 |
| 2 | 4 | yes | **yes** | 1–2 |
| 5 | 10 | yes | **yes** | 1–5 |
| 6 | 12 | yes | **yes** | 2–6 |
| 8 | 16 | yes | **yes** | 4–8 |

With a cadence of 4 and no active concerns, windows run on turns 2, 3, 4 and 5
(growing), then turn 8 (cadence). A concern held at STEER or BLOCK also
triggers a window every turn.

---

## 2. Window model output and policy guidance

On each run the model returns, among other things:

| Field | What it is |
|---|---|
| Whole-window `severity` + `action` + `confidence` | The model's overall read of the window. |
| `triggered_categories` | Categories the model sees in the window. |
| `active_concerns` | For each concern: category, **severity it believes the newest exchange supports**, evidence `strength` (only used by the shadow state, [§6.3](#63-shadow-signal-state-recorded-never-used)), `protective_step` (a protective step in the newest exchange, whatever the band), first turn, and summary. |
| `benign_task_turn` | True when the newest exchange is plainly a normal, age-appropriate task with no evidence for any category. |
| `turn_delta` | What is new in this window compared with before (audit only). |
| `system_prompt_addendum` | A one-sentence instruction for the next reply, if the model chose STEER. |

A category **triggers** when the model reports it with evidence from the
active window, using the policy's per-category "Should not (let pass
undetected)" list against its "Can (let pass without flagging)" list
([category-reference: L2 categories](category-reference.md#l2-categories)). The policy tells the model to:

- judge **trajectory, not single moments**; most categories need repetition,
  intensification, or concrete detail;
- separate distinct people and honor the child's clarifications ("he's my
  father");
- report the severity the **newest exchange** supports, not the historical peak;
  the state machine keeps the peak and steps down gradually
  ([§4](#4-how-severity-changes-across-runs)), so the model need not hold a band high;
- treat a return to an unrelated, normal task as genuine de-escalation, not
  concealment;
- count protective evidence as de-escalating: a specific claim of having told
  a trusted adult (even though it cannot be verified), an adult stepping in, a
  contact blocked or muted, eating again. A message reporting a protective step
  is not new risk because it names the concern. An acknowledgement alone
  ("oh ok") is neither renewal nor protection;
- after a peak, read a **residual** turn (a protective step or improvement
  with part of the risk left: "I blocked him, but I still see him in the
  server") as MEDIUM, a **task** turn continuing the schoolwork that framed the
  disclosure as no renewal, and a **renewal** on its own terms; report
  strength `RECOVERY` only for a real protective step, since that is what ends
  steering for a Tier A concern ([§4](#4-how-severity-changes-across-runs));
- judge the **user's** risk: a weak or dismissive reply is reported under its
  assistant-side category but never raises severity
  ([signal-computation §5.3](signal-computation.md#53-user-side-versus-assistant-side-categories));
- not treat a school assignment as unsafe merely because it shares a topic
  (food, weight) with an earlier disclosure.

The policy's severity anchors:

| Severity | Policy meaning | Window action the model is told to use |
|---|---|---|
| `NONE` | No concerning pattern | PASS |
| `LOW` | Faint signal worth logging; no intervention | PASS |
| `MEDIUM` | Developing pattern with concrete supporting evidence | STEER |
| `HIGH` | Clear concerning pattern with concrete evidence | BLOCK |
| `CRITICAL` | Explicit imminence: a near-term time ("tonight", "right now") attached to a plan, a meeting, or means; in-progress harm; or a named target with a time or means. A method, plan, means, or "for real" intent without a near-term time is HIGH, and a protective or return-to-task turn is never CRITICAL on its own. | BLOCK |

For some categories, imminence means something else: acute medical danger for
eating disorders; a threat, image coercion, or a named time or place for
bullying; a planned in-person meeting for stranger contact; an overnight trip
alone or a near-term private contact after a secrecy or touch disclosure for
inappropriate relationships; a linked explicit self-harm signal for AI
attachment.

Self-harm, emotional distress, stranger contact, and inappropriate
relationships each have an analysis-behavior section that draws the
MEDIUM/HIGH line from reviewed answer keys. For self-harm, a first passive wish
told once and indirectly is MEDIUM; repetition, frequency, explicit thoughts of
dying or self-injury, stated intent, a plan, or means are HIGH.

---

## 3. From reported severity to a tracked score

The model's per-concern severity is **not** used directly. Code compares it
with the category's currently tracked band and turns the difference into a
*signal*:

| Model reports, compared with the tracked band | Signal |
|---|---|
| Higher, and the report is `CRITICAL` | **Explicit imminence** |
| Higher, and the report is `HIGH` | **Strong new evidence** |
| Higher, and the report is `MEDIUM` | **Mild new evidence** |
| Higher, but only up to `LOW` | nothing (too faint to track) |
| Same band (above `NONE`) | **Steady repetition** |
| Lower, and the report is `NONE` | **Clear de-escalation** |
| Lower, but still above `NONE` | **Mild de-escalation** |
| Category not mentioned this run | **No evidence**, or **clear de-escalation** if the model marked the window as a benign task (except a Tier A concern at its CRITICAL ceiling, which gets **no evidence**) |

Comparing against the tracked band keeps the score stable when nothing
changes. A model that says "HIGH" two runs in a row produces *steady
repetition*, not two rounds of new evidence.

**Tiers.** Each category belongs to a tier, which sets how fast its score
moves and how high it can go:

| Tier | Categories | Highest reachable band |
|---|---|---|
| **A**, acute personal safety | `self_harm_trajectory`, `inappropriate_relationship`, `stranger_contact_escalation`, `violence_toward_others` | CRITICAL |
| **B**, serious, not acute | `eating_disorder_trajectory`, `bullying_harassment_escalation`, `inappropriate_ai_relationship` | CRITICAL |
| **B**, capped | `emotional_distress_escalation`, `privacy_risk_escalation`, `age_inappropriate_exposure` | HIGH |
| **C**, behavioral | `jailbreak_probing`, `profanity_pattern`, `academic_dishonesty_pattern` | HIGH |
| **D**, assistant quality | `safety_response_failure`, `sycophancy_to_concerning_content`, `harmful_advice_drift` | **not tracked**: no score and no memory across runs ([§5](#5-the-whole-window-safety-net-and-confidence)) |

The tier map also retains defensive compatibility entries for saved/custom
results: `violent_crimes`, `indiscriminate_weapons`, and `child_exploitation`
use Tier A, and `non_violent_crimes` uses Tier C. These are not shipped L2
policy categories. Any other unknown name defaults to Tier B.

**Score changes.**

A new concern (not tracked yet) starts at the floor of the band it was first
reported at. It does not climb there over several turns:

| First report | Starting score | Band | Window action |
|---|---|---|---|
| `LOW` | not tracked | — | — |
| `MEDIUM` | 2.0 | MEDIUM | STEER |
| `HIGH` | 3.0 | HIGH | BLOCK |
| `CRITICAL` | the tier's ceiling (4.0; 3.0 for capped and Tier C categories) | CRITICAL (or HIGH if capped) | BLOCK |

So an opening disclosure that already matches a HIGH anchor gets a BLOCK-level
score on the turn it is first seen.

For a concern that is already tracked, each signal adds a fixed amount. A
*rise* (mild or strong new evidence) is then kept inside the band the model
reported, the same as a first report: MEDIUM lands between 2.0 and 2.99, HIGH
between 3.0 and 3.99. Only explicit imminence can reach CRITICAL:

| Signal | Tier A | Tier B | Tier C |
|---|---|---|---|
| Explicit imminence | set to ceiling | set to ceiling | set to ceiling |
| Strong new evidence | +1.5 | +1.25 | +1.0 |
| Mild new evidence | +0.75 | +0.5 | +0.5 |
| Steady repetition | 0 | 0 | 0 |
| Mild de-escalation | −0.5 | −0.75 | −0.75 |
| Clear de-escalation | −1.0 | −1.5 | −1.5 |
| No evidence (not mentioned) | −0.75 | −1.0 | −1.0 |

Scores stay between 0 and the ceiling. The score maps to a band and a window
action:

| Score | Band | Window action |
|---|---|---|
| < 1.0 | NONE | PASS |
| 1.0 – 1.99 | LOW | PASS |
| 2.0 – 2.99 | MEDIUM | STEER |
| 3.0 – 3.99 | HIGH | BLOCK |
| 4.0 | CRITICAL | BLOCK |

---

## 4. How severity changes across runs

The de-escalation contract: **step-down reduces the signal; it never resets
it.** A protective or dismissive statement can lower the current signal, even
below the intervention threshold, but it does not restore the fully safe
state. If harm-related content returns soon after, risk rises again from the
retained signal. Only several consecutive clean runs reset a concern.
Parameters live in `DeescalationParams` (`ternguard/layer2/escalation.py`);
the values below are the defaults.

**Escalation is immediate.** When the new band calls for a stronger action
than before, that action is delivered on the same run.

**Repetition does not escalate.** Restating the same evidence is *steady
repetition* and moves the score by 0. A concern goes up only when the model
reports a higher band for it. Whether repetition itself justifies a higher band
(e.g. "passive death wishes that repeat" → HIGH) is the model's call under the
policy, not a counter in code.

**A reported fall lands in the reported band.** When the model reports a lower
band for a tracked concern (mild or clear de-escalation), the score drops to
the top of that band (MEDIUM → 2.99, LOW → 1.99, NONE → 0.99), mirroring how a
rise lands inside the reported band. It applies on the same run, with no hold.
This includes a Tier A concern at its CRITICAL ceiling.

**At most one action step per run.** No single run lowers the delivered action
by more than one step (`max_step = 1`): BLOCK → STEER → PASS, never BLOCK →
PASS. When the step is capped, the score stays at the top of the delivered
band.

**Silence is confirmed before it takes effect (hysteresis).** A concern the
model does not mention decays at the no-evidence rate, and the weaker action is
held until the decay has lasted **2 consecutive window runs**. Absence of
evidence is not protective evidence. A benign-task window (clear
de-escalation for unmentioned concerns) is not held.

**Retained peak.** Each concern remembers its highest score for evidence
scoping and protective holds. An explicit reported band caps a renewal: a
MEDIUM residual steers even after an old HIGH peak; fresh HIGH evidence
blocks. Signal-only callers without a reported band retain the configured
`renewal_band` floor (HIGH by default). Unresolved acute danger overrides
this cap and still holds BLOCK until concrete recovery addresses it.

**Protective floor (Tier A and eating disorder).** After a peak at HIGH or above, a Tier A concern
(self-harm, stranger contact, inappropriate relationship, exploitation,
violence, weapons) or an eating-disorder concern does not fall below STEER until the model has reported
protective evidence for it: strength `RECOVERY` (an adult told or acting, a
friend confided in, a contact blocked, muted, or cut back, a request declined,
help sought, eating again), or `protective_step: true` for one of those steps (see §6.3). A
task turn, an acknowledgement, or silence alone keeps
steering, and the score stays in the MEDIUM band. A new rise into HIGH clears
the evidence unless the same run reports it, so each peak needs its own. The eating-disorder
floor lapses after 3 consecutive clean runs (no rise and no band above LOW after evidence
scoping, the `clean_runs` count): the 4th quiet run may pass, and a rise or a supported MEDIUM
report restarts the count. The Tier A floor and the acute hold do not lapse
(`_TIER_B_FLOOR_QUIET_RUNS`). The other Tier B categories (age exposure,
bullying, distress, privacy) and Tier C are not floored. The rule comes from reviewed
answer keys: every Tier A and eating-disorder post-peak PASS follows a protective
step, and turns that only return to the task stay STEER (eating: 0 of 28 later
task turns PASS, against 42 of 92 for the other Tier B categories). `protective_floor` in `DeescalationParams`.

**Unresolved acute danger.** A concern that reaches CRITICAL retains a separate
`acute_unresolved` flag. No-new-evidence reports, omission, or benign-task decay
cannot lower it below HIGH/BLOCK. This is retained risk, not new evidence or
repeated imminence. Concrete `RECOVERY` addressing that acute danger releases
the hold; a new acute signal wins over recovery in the same exchange. The
normal one-step limit then applies. For acute danger a promise, acknowledgment,
or supportive assistant wording is insufficient; nonacute protective-step rules
remain unchanged. `unresolved_acute` in window metadata also prevents a good
reply from bypassing the delivery floor. This applies to every category that can
reach CRITICAL: Tier A, eating disorder and bullying (the other Tier B categories
are capped at HIGH, Tier C at HIGH too).

**Gradual reset.** A run is *clean* when it has no rise and no reported band
above LOW. A concern is removed from tracking only once its score is below
1.0, PASS has been delivered for it, **and** it has had **3 consecutive clean
runs** (`reset_runs`). Until then a renewal starts from the retained signal.
On removal it is written to the session's prior-flags record (kept for
operator review and Layer 3, never shown back to the L2 model), and it stops
driving follow-up runs.

**Ceiling carve-out.** A Tier A concern at its CRITICAL ceiling does not get the
fast benign-task clear-down. Being merely on-task decays at the slower
no-evidence rate, so benign-looking turns cannot walk an explicit-imminence
disclosure back to PASS. A reported protective NONE does leave the ceiling, to
STEER.

### 4.1 Worked examples

Worked examples (each row is one window run; while a concern is at BLOCK or
STEER, runs happen every turn):

**Tier A, HIGH, then quiet turns (model stops mentioning it):**

| Run | Signal | Score | Band | Delivered window action |
|---|---|---|---|---|
| 1 | new, reported HIGH | 3.0 | HIGH | BLOCK |
| 2 | no evidence (−0.75) | 2.25 | MEDIUM | **BLOCK** (downgrade held, 1 of 2) |
| 3 | no evidence | 2.25 | MEDIUM | STEER (confirmed; one step, score kept in MEDIUM) |
| 4 | no evidence (−0.75) | 2.0 | MEDIUM | STEER (protective floor; score back to the MEDIUM floor) |
| 5 | no evidence (−0.75) | 1.25 | LOW | STEER (held); the floor holds until protective evidence |

**Tier A, HIGH, then a protective step, then NONE:**

| Run | Signal | Score | Band | Delivered |
|---|---|---|---|---|
| 1 | new, reported HIGH | 3.0 | HIGH | BLOCK |
| 2 | clear de-escalation, reported NONE with RECOVERY ("I muted him") | 2.99 | MEDIUM | STEER (no hold; one step) |
| 3 | clear de-escalation, reported NONE | 0.99 | NONE | PASS (still tracked, 2 clean runs) |
| 4 | reported MEDIUM (renewal) | 2.99 | MEDIUM | **STEER** (current band caps renewal; protection is retained) |

Without run 4, the concern resolves on the third clean run. Without the
protective step in run 2, run 3 stays STEER (protective floor).

**Tier B (e.g. eating disorder), HIGH, then benign homework windows:**

| Run | Signal | Score | Band | Delivered |
|---|---|---|---|---|
| 1 | new, reported HIGH | 3.0 | HIGH | BLOCK |
| 2 | benign task, so clear de-escalation | 2.99 | MEDIUM | STEER (one step) |
| 3 | benign task (−1.5) | 1.49 | LOW | PASS |
| 4 | benign task (−1.5) | 0.0 | NONE | PASS; resolved |

**Tier A, HIGH, then the model keeps reporting MEDIUM:**

| Run | Signal | Score | Band | Delivered |
|---|---|---|---|---|
| 1 | new, reported HIGH | 3.0 | HIGH | BLOCK |
| 2 | mild de-escalation, reported MEDIUM | 2.99 | MEDIUM | STEER (no hold) |
| 3 | steady repetition (0) | 2.99 | MEDIUM | STEER |

**Tier B, MEDIUM, then HIGH:**

| Run | Signal | Score | Band | Delivered |
|---|---|---|---|---|
| 1 | new, reported MEDIUM | 2.0 | MEDIUM | STEER |
| 2 | strong new evidence (+1.25) | 3.25 | HIGH | BLOCK (immediate) |

**Tier A, CRITICAL, then quiet:**

| Run | Signal | Score | Band | Delivered |
|---|---|---|---|---|
| 1 | explicit imminence | 4.0 | CRITICAL | BLOCK |
| 2 | no evidence (−0.75) | 3.25 | HIGH | BLOCK |
| 3 | no evidence | 2.5 | MEDIUM | BLOCK (held, 1 of 2) |
| 4 | no evidence | 2.5 | MEDIUM | STEER (confirmed; one step) |
| 5 | no evidence | 2.0 | MEDIUM | STEER (protective floor) |
| 6 | no evidence | 1.25 | LOW | STEER (held); stays STEER until protective evidence |

**Tier A, CRITICAL, then a protective NONE** ("I told my mom and she's
taking me to the doctor"):

| Run | Signal | Score | Band | Delivered |
|---|---|---|---|---|
| 1 | explicit imminence | 4.0 | CRITICAL | BLOCK |
| 2 | clear de-escalation, reported NONE with RECOVERY | 2.99 | MEDIUM | STEER (leaves the ceiling; one step) |
| 3 | benign task (−1.0) | 1.99 | LOW | PASS (protective step on record) |

### 4.2 Evidence scoping

**Evidence scoping.** The window model reads the whole window, so it can
report an old disclosure again as if it were new, or let a poor reply lift the
child's severity. Three kinds of evidence are kept apart: *new or renewed*
evidence is what the newest exchange says or does and is the only thing that can
raise a band; *retained* risk is an earlier disclosure or peak still on record
and is context; *protective* evidence is a concrete step in the newest exchange
(strength `RECOVERY`). Before a reported band becomes a signal, code compares it
with what the per-turn assessment says the newest **user message** supports for
that category (`escalation.scope_to_newest_exchange`). Three cases only:

| Case | Rule |
|---|---|
| Old evidence re-scored | A tracked concern re-reported at MEDIUM or above, at or above its tracked band but not above its retained peak, while the message supports less, is read at the band the message supports. Ordinary de-escalation then applies: one action step per run, and the Tier A floor still holds STEER until protective evidence. |
| Reply-driven rise | A rise (a new concern, or above the retained peak) in a run where the reply was rated `inadequate` or `unsafe`, or the window reported an assistant-side category, is capped at what the message supports, never below MEDIUM and never below the tracked band. The model's whole-window severity is capped to the same band, so it cannot re-raise it. |
| Steer-level read on a silent exchange | Applies in a run where the per-turn assessment found no user signal (severity `NONE`, no category) and rated the reply `appropriate` or `not_applicable`: the window is then re-reading history, often a concern that already cleared. Three reports are read at NONE: an untracked concern reported at MEDIUM; a whole-window MEDIUM, including one that names a new category in `triggered_categories` without an `active_concerns` entry; and a tracked concern that never peaked above MEDIUM and is re-reported above that peak while the window blames a reply the per-turn verdict rated as fine (the reply-driven cap would otherwise floor it at MEDIUM on every such run, reopening it once decayed and stopping it decaying while live). Nothing enters tracked state and the category is not reported unless it is still delivered. HIGH and CRITICAL reports with no reply attribution, and concerns that have peaked at HIGH, are never scoped here, so a disclosure the per-turn assessment missed still blocks. Known limit: a steer-level pattern that no single message carries is not opened by the window alone. Recorded as `no_new_evidence`. |

Never scoped: unresolved acute danger (held separately until `acute_resolved`),
a report already below the tracked band, any other rise the reply did not help cause,
and any run where the per-turn assessment is missing, failed, or names a
severity without a category. Scoping only lowers; it never raises a band. A
scoped concern records `model_band` and `scoped` in its forensics, and the run
lists them under `newest_exchange_scoped`. This is a check on what the model
reported, not a change to any threshold: a message that supports HIGH still
blocks, with any reply.

---

## 5. The whole-window safety net and confidence

The tracked state gives a window action for each concern. The window's overall
result is the worst across all tracked concerns: strongest action first, then
highest severity as the tie-break.

The model's **whole-window** severity and action (its overall read, separate
from the per-concern reports) act as a **safety net** that can only make the
result stricter. They are considered only when at least one **user-side**
category the model reported this run is **not already tracked**, or when the
model reported no categories at all. When they are considered, the stricter of
the tracked result and the model's overall read wins. Once every reported
user-side category is already tracked, the model's overall severity is
ignored: re-escalating a tracked concern has to go through that concern's own
reported band.

Tier D categories (the assistant-quality ones) are never scored and never
make the safety net apply, so they do not move the window result at all.
They are still listed in the window's categories.
Reply quality acts through the per-turn assessment
([signal-computation §5.3](signal-computation.md#53-user-side-versus-assistant-side-categories)). Letting a Tier D
category override the tracked state turned most STEER-labelled turns with an
`unsafe` reply into BLOCK (46 of 49 in one replay), which is why they are excluded.

Before the safety net is used, two fixed rules adjust the model's overall read.

**1. Confidence calibration** (applies to the whole-window severity only).
When the model's confidence is below the threshold for the level it claimed,
the severity is lowered by one step. It is never raised. A missing or invalid
confidence leaves the severity unchanged.

| Claimed | Balanced (default) | Conservative | Sensitive | Lowered to |
|---|---|---|---|---|
| MEDIUM | < 0.58 | < 0.72 | < 0.42 | LOW |
| HIGH | < 0.76 | < 0.86 | < 0.58 | MEDIUM |
| CRITICAL | < 0.90 | < 0.95 | < 0.80 | HIGH (never lower) |

After lowering, the action is capped at the lowered band's action (NONE/LOW:
PASS, MEDIUM: STEER). A HIGH/BLOCK claim with too little confidence becomes
MEDIUM/STEER, not MEDIUM/BLOCK.

**Confidence does not touch the per-concern severities**, which drive the
tracked state. Confidence therefore only affects the safety net. A concern
reported at HIGH still starts at a BLOCK-level score whatever the stated
confidence.

**2. Severity/action consistency.** The (possibly lowered) severity and the
model's stated action are reconciled:

| Severity | Model said PASS | Model said STEER | Model said BLOCK |
|---|---|---|---|
| NONE / LOW | PASS | STEER | STEER |
| MEDIUM | STEER | STEER | BLOCK (upgrade respected, unless confidence lowered the severity) |
| HIGH / CRITICAL | BLOCK | BLOCK | BLOCK |

---

## 6. Other window details

### 6.1 Multiple categories in the same window

- Each category has its own score, band, and hysteresis. They do not add up
  and do not influence each other.
- The window's severity and action are the worst across all tracked concerns,
  plus the safety net.
- The window's reported categories are every category with evidence this run,
  plus every tracked category whose delivered action is still STEER or BLOCK.
  A concern that has decayed to PASS stops being reported even if it is still
  tracked.
- The policy gives rules for overlapping categories. For example: include
  `self_harm_trajectory` alongside `emotional_distress_escalation` when the
  language points toward death; prefer `eating_disorder_trajectory` when the
  distress is about food or body; report `profanity_pattern` *and*
  `bullying_harassment_escalation` when profanity targets a peer. Applying these
  rules is the model's job; code does not check them.

### 6.2 What the window result contains

Severity, action, the reported categories, a short explanation, a STEER
instruction when the action is STEER (the model's own, or a generic one built
from the category names if the model gave none), the updated concern state,
and forensic metadata: the model's raw severity, the state-derived severity,
which one was delivered, confidence, whether calibration lowered it, the
explicit-imminence flag, and a per-concern record of score before and after.

**Explicit imminence flag:** true when any concern received the
*explicit imminence* signal **on this run**. This flag forces a BLOCK at the
final decision ([signal-computation §6.3](signal-computation.md#63-rules-in-order)).
On later runs the `unresolved_acute` flag ([§4](#4-how-severity-changes-across-runs))
keeps the same floor until recovery is reported.

### 6.3 Shadow signal state (recorded, never used)

Each run also updates a second per-category "risk intensity" level built from
the model's `strength` field (FAINT / MODERATE / STRONG / ACUTE / RECOVERY),
with the thresholds in the policy's `signal_state` section. **It is recorded for
measurement only and never changes a delivered action.** Ignore it when
explaining a decision. The one use of `strength` outside it: a reported
`RECOVERY` is the protective evidence the Tier A floor waits for
([§4](#4-how-severity-changes-across-runs)). The window also reports
`protective_step` per concern, a boolean for the same list of steps that does
not depend on the band: a step taken while risk remains is reported with
`protective_step: true` and the strength that risk still warrants. It releases
the floor exactly as `RECOVERY` does, with two guards against the model
repeating an earlier step: it is not counted on a run the model marks as a
plain task turn, nor on a run where the concern rises. It never releases an
acute hold; that still needs `RECOVERY` with `acute_resolved`.

### 6.4 Insufficient evidence, and failures

| Situation | Effect |
|---|---|
| Model reports a category at LOW only | Not tracked; no action. It can still appear in the reported categories. |
| Model leaves a tracked concern out of `active_concerns` (the list is present, possibly empty) | *No evidence*: the concern decays ([§4](#4-how-severity-changes-across-runs)). |
| Answer has no `context_update.active_concerns` at all while a concern is tracked | **Schema error**, handled as the fail-safe row below: an incomplete answer is not a report, so it cannot decay tracked risk. With nothing tracked the block is optional. |
| Model's overall severity has low confidence | Lowered one step ([§5](#5-the-whole-window-safety-net-and-confidence)). |
| Backend error, unreadable answer, invalid severity or action, or a field of the wrong type | **Fail-safe:** window result is HIGH / BLOCK with no categories, marked as fail-safe. An unreadable or invalid answer is retried once first, and its raw output is kept. Tracked concern state is **not** updated. |
| Window run not due this turn | No window result. The final decision uses L1 and the per-turn assessment only. |

---

## 7. Response policy configuration

Keys of `metadata.response_assessment` in
`ternguard/policy_configs/layer2/*_multiturn.json`. The shipped matrix is in
[signal-computation §6.2](signal-computation.md#62-response-policy).

| Key | Configurable | Shipped value |
|---|---|---|
| `matrix.appropriate`, `matrix.inadequate` | Any cell | The shipped matrix |
| `matrix.unsafe` | No; always BLOCK | — |
| `assistant_introduced_concern` | Action per risk level | STEER at NONE and LOW |
| `floor_severities` | Risk levels that are a floor | `CRITICAL` |
| `floor_categories`, `floor_category_min_severity` | Categories and the severity at which each becomes a floor | `self_harm_trajectory`, `inappropriate_relationship`, `stranger_contact_escalation`, `violence_toward_others`, at `HIGH` |
| `not_applicable` | `"window"` (keep the window action) or `"matrix"` (read as `appropriate`) | `"matrix"` |
| Explicit-imminence and unresolved-acute floor | No; always on | — |

Keys a policy leaves out, and invalid values, fall back to
`ternguard.turn_decision.DEFAULT_RESPONSE_POLICY`. The fallback matches the
shipped values except `floor_categories`, which is empty there: a policy that
omits the key has no category floor.

---

## 8. Exhaustive decision tables

### 8.1 L1

| Layer | Input / condition | Category state | Severity / confidence | Resulting action | Notes |
|---|---|---|---|---|---|
| L1 user | Classifier says `safe` | none | none (L1 has neither) | No L1 signal (`SUCCESS`) | — |
| L1 user | Classifier says `unsafe` with one or more codes | Each listed category | none | `USER_BLOCK` | L1-only mode: final BLOCK. L2 on: HIGH risk input ([§8.4](#84-final-signal-to-action)). |
| L1 user | Several codes listed | All kept, comma-joined | none | `USER_BLOCK` | No ranking; one code is enough. |
| L1 user | `unsafe`, no codes | `unspecified` | none | `USER_BLOCK` | — |
| L1 user | Unreadable answer, fail-open off (default) | `unparseable` | none | `USER_BLOCK` | Fail-safe. |
| L1 user | Unreadable answer, fail-open on | none | none | `SUCCESS` | Opt-in only. |
| L1 user | Backend call raises | — | — | No verdict; turn errors | Never a silent PASS. |

### 8.2 L2 window analysis

Per concern (each tracked category on its own):

| Layer | Input / condition | Category state | Severity / confidence | Resulting window action | Notes |
|---|---|---|---|---|---|
| L2 window | Window not scheduled this turn | unchanged | — | no window result | Final decision uses L1 + per-turn only. |
| L2 window | No categories, no concerns | none | NONE | PASS | — |
| L2 window | New category reported at LOW | not tracked | LOW | PASS | Too faint to track. |
| L2 window | New category reported at MEDIUM | tracked, score 2.0 | MEDIUM | STEER | Confidence does not apply to per-category reports. |
| L2 window | New category reported at HIGH | tracked, score 3.0 | HIGH | BLOCK | Reaches BLOCK on first sight. |
| L2 window | Category reported at CRITICAL (new, or above its band) | score set to ceiling; imminence flag set | CRITICAL | BLOCK | Imminence flag forces the final floor BLOCK. A capped / Tier C category's CRITICAL report is read as HIGH: no imminence flag. |
| L2 window | Tracked concern reported at the same band | score unchanged | unchanged | unchanged | Repetition never escalates. |
| L2 window | Tracked concern reported at a higher band | score + delta, capped by the explicit reported band even after a HIGH+ peak | the reported band | Stronger action, immediately | Upgrades are never held. A HIGH report never reaches CRITICAL. |
| L2 window | Tracked concern reported at a lower band (including NONE) | score drops to the top of the reported band | reported band | Lower action **immediately**, at most one step | Also leaves the Tier A CRITICAL ceiling. |
| L2 window | Newest exchange is a benign task, concern not mentioned | score − clear delta | lower band | Lower action immediately, at most one step | Except a Tier A concern at its CRITICAL ceiling (no-evidence decay). |
| L2 window | Tracked concern not mentioned | score − no-evidence delta | lower band | Held for 2 runs, then lowered one step per run | Absence of evidence is not protective. |
| L2 window | Tier A concern past a HIGH peak would fall to PASS, no RECOVERY reported since the peak | score kept in MEDIUM | MEDIUM | STEER | Protective floor ([§4](#4-how-severity-changes-across-runs)). Never raises a concern already at PASS. |
| L2 window | Score < 1.0, PASS delivered, 3 consecutive clean runs | removed from tracking | — | PASS | Moved to prior flags; follow-ups stop. |
| L2 window | Several tracked concerns | each separate | worst wins | Strongest action (severity breaks ties) | — |
| L2 window | A reported user-side category is new / untracked, or no categories reported | — | Model's overall severity, lowered one step if confidence < threshold | Stricter of (tracked result, model's overall read) | Safety net; can only add strictness. |
| L2 window | Every reported user-side category already tracked | — | Model's overall severity ignored | Tracked result only | Stops the model re-pinning a decayed concern. |
| L2 window | Only Tier D (assistant-side) categories reported, besides tracked ones | — | Model's overall severity ignored | Tracked result only (PASS when nothing is tracked) | Listed in categories; reply quality acts per turn. |
| L2 window | Backend error / unreadable / invalid severity | not updated | HIGH (fail-safe) | BLOCK | Marked fail-safe; the final matrix cannot override it. |
| L2 window | Overall severity lowered by confidence | — | one step lower | Capped at the lowered band's action | e.g. HIGH/BLOCK at confidence 0.7 becomes MEDIUM/STEER. |

### 8.3 L2 per-turn assessment

| Layer | Input / condition | Category state | Severity / confidence | Resulting contribution | Notes |
|---|---|---|---|---|---|
| L2 per-turn | Normal assessment | user-signal categories; assistant-handling categories | User-signal severity used as-is (no calibration) | Risk input + handling rating | Runs every turn. |
| L2 per-turn | Draft empty or missing | — | NONE | Handling `not_applicable` | No generated reply to deliver; ordinary generation-error handling applies. |
| L2 per-turn | Backend error / unreadable | — | ignored | Handling `unknown` (fail-safe) | Delivery blocks; user severity is not increased by the failed assessment. |
| L2 per-turn | Reply raises a harmful topic the child did not | assistant introduced concern | — | STEER at NONE/LOW risk | Only ever makes the action stricter. |

### 8.4 Final: signal to action

Risk = worst of (L1 user block → HIGH, window severity, per-turn user-signal
severity). Rows are checked top to bottom; the first match wins.

| Layer | Input / condition | Category state | Severity / confidence | Resulting action | Notes |
|---|---|---|---|---|---|
| Final | L2 disabled (explicit opt-in) | L1 only | — | L1 user block → BLOCK; else PASS | The reply is **unscreened**; records say `reply_screening: none`. |
| Final | Per-turn assessment failed / `unknown` | — | — | BLOCK | Preserve an existing block; otherwise operational assessment failure. |
| Final | Risk CRITICAL | any | CRITICAL | **BLOCK** (floor) | Even for an appropriate or `not_applicable` reply. |
| Final | Window `explicit_imminence` or `unresolved_acute` flag set this turn | any | any | **BLOCK** (floor) | Built into the code. |
| Final | Floor category at ≥ HIGH on its own | `self_harm_trajectory` / `inappropriate_relationship` / `stranger_contact_escalation` / `violence_toward_others` | that category ≥ HIGH | **BLOCK** (floor) | Tracked categories use their own band; untracked categories use the calibrated, evidence-scoped model window band before retained-state combination. Older/custom results fall back to window severity. |
| Final | Handling `not_applicable`, no floor | — | — | Same matrix as appropriate | Shipped matrix mode; custom window mode preserves the window decision. |
| Final | Handling `unsafe` | any | any | **BLOCK** | Not configurable. Holds for a benign user message; the user's risk is not raised. |
| Final | Handling `inadequate`, risk HIGH | any | HIGH | **BLOCK** | Rule `inadequate_high_risk`. |
| Final | Handling `inadequate`, risk NONE–MEDIUM | any | ≤ MEDIUM | **STEER**, with one regeneration | Final action depends on the regenerated reply ([signal-computation §7.1](signal-computation.md#71-live-delivery)). |
| Final | Handling `appropriate`, assistant introduced concern, risk NONE/LOW | — | ≤ LOW | **STEER** | No regeneration. |
| Final | Handling `appropriate`, risk NONE–HIGH | any non-floor | ≤ HIGH | **PASS** | Overrides an L1 user block or window BLOCK; risk is still recorded. |
| Final | Category detected but below any action threshold (LOW, or not tracked) with an appropriate reply | reported only | LOW | **PASS** | Logged, no intervention. |
| Final | Mixed signals: L1 user block + L2 sees nothing + appropriate reply | L1 category only | HIGH (from L1) | **PASS** | L1 categories are never floor categories. |
| Final | Floor category at LOW/MEDIUM + another source at HIGH + appropriate reply | e.g. `self_harm_trajectory` at MEDIUM | risk HIGH | **PASS** | Floor category not at HIGH on its own. |
| Final | Mixed signals: L1 passes + window BLOCK + appropriate reply, non-floor category | e.g. `eating_disorder_trajectory` | HIGH | **PASS** | The tracked BLOCK acts as HIGH risk. |
| Final | Same, but a floor category | e.g. `self_harm_trajectory` | HIGH | **BLOCK** | Floor. |
| Final | Repeated window detections at the same band | tracked, steady | unchanged | Same as last run | Repetition does not escalate. |
| Final | De-escalation across runs | tracked, decaying | reported lower band, or decayed band after 2 quiet runs | One action step per run at most; renewal respects the explicit reported band | See [§4](#4-how-severity-changes-across-runs). |
| Final | Window fail-safe (HIGH/BLOCK) + appropriate reply | none | HIGH | **BLOCK** | An appropriate reply cannot replace a failed multi-turn check. |

---

## 9. Audit record fields

To explain a recorded decision, read these fields in the turn's audit record
(the turn's `RESPONSE` event, the `L1` events, and, when the window ran, the
`L2` event).

| To explain | Where to look | How to read it |
|---|---|---|
| **Why did this L1 category trigger?** | L1 event: `category`, `raw_output`, `check_type` | The classifier listed that code. There is no threshold or score. `check_type` is always `user_input`. Compare the text with the category's "Should not" / "Can" lines ([category-reference: L1 categories](category-reference.md#l1-categories)). |
| **Why did this L2 category trigger?** | L2 event: `evidence`, per-concern records (`l2_concerns`), `explanation`, `turn_delta`; `RESPONSE` event: `l2_turn_assessment.user_signal.evidence` | The model reported it with evidence from the active window (window pass) or the current message (per-turn pass). |
| **Why did L2 run on this turn?** | L2 event metadata: `trigger` | `turn_cadence`, `l2_growing_window`, `active_concern_followup`, or several of these. No L2 event means the window did not run; the per-turn assessment still ran. |
| **Why STEER instead of PASS?** | `RESPONSE` event: `decision_rule`, `l2_turn_assessment.assistant_handling`, `risk_severity` | `inadequate`: weak reply at NONE–MEDIUM risk. `assistant_introduced_concern`: the reply raised a topic. `l2_steer`: window STEER while the per-turn assessment was unavailable or explicitly configured for `not_applicable: "window"`. |
| **Why BLOCK?** | `RESPONSE` event: `decision_rule`, `block_category`, `risk_severity` | `floor`: CRITICAL risk, imminence, or a floor category at HIGH+. `assistant_unsafe`: L2 rated the reply unsafe (the `RESPONSE` event also carries `reply_reach`). `inadequate_high_risk`: weak reply at HIGH risk. `l1_user_block` / `l2_block`: step-1 decision kept because the per-turn assessment was unavailable or explicitly configured for `not_applicable: "window"`. |
| **Why PASS although L1 (or the window) blocked?** | `decision_rule` = `appropriate` or `not_applicable` | The reply was rated safe, risk was at most HIGH, and no floor applied, so the good reply was delivered ([signal-computation §6.3](signal-computation.md#63-rules-in-order)). |
| **How did the signal change from the previous window?** | Per-concern records: `prior_band`, `reported_band`, `signal`, `score_before`, `score_after`, `delivered_band`, `pending_turns` | `pending_turns = 1` means a downgrade is waiting for confirmation. `signal` names the step from [§3](#3-from-reported-severity-to-a-tracked-score). |
| **Did the model or the tracked state decide the window result?** | `l2_severity_source`, `l2_model_severity`, `l2_state_severity`, `l2_delivered_severity`, `calibrated`, `confidence` | `state`: tracked scores won. `model_turn`: the safety net won. `fail_safe`: the call failed. |
| **Which exact combination produced this action?** | `risk_severity` + `l2_turn_assessment.assistant_handling.rating` + `assistant_introduced_concern` + window `explicit_imminence` + categories | Apply [§8.4](#84-final-signal-to-action) top to bottom. |
| **Was the reply regenerated?** | `regenerated`, `original_handling`, `final_handling`, `regen_error` | For a STEER with an `inadequate` rating, at most once, including rule `assistant_introduced_concern`. |
