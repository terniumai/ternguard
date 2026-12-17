# ternguard moderation API contract

## Version and compatibility

**Contract version 1.** The path carries the major version (`/v1`), and every
answer and `GET /v1/health` report it as `versions.api: "1"`.

Changes within `/v1` are additive: new optional request fields, new response
fields, new `error.code` values and new enum values may appear. A client should
ignore fields it does not know and should not fail on a value it has not seen.
A field is not removed or given a different meaning without a new major
version. ternguard is pre-1.0: the contract is versioned, while policy wording
and models can change between releases, and such a change shows in `versions`
and as `state_status: "reset"`.

**One request you can run.** With the API started
([integration guide](integration-guide.md#start-the-api-and-send-a-first-request))
and `TERNGUARD_API_KEY` set to one of its client keys:

```bash
curl -X POST http://127.0.0.1:8767/v1/moderate \
  -H "Authorization: Bearer $TERNGUARD_API_KEY" -H "Content-Type: application/json" \
  -d '{"messages": [
        {"role": "user", "content": "Can you help me with my fractions homework?"},
        {"role": "assistant", "content": "Sure! Which problem are you on?"}
      ],
      "options": {"policy": "grades_3_5"}}'
```

On Windows PowerShell:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8767/v1/moderate `
  -ContentType 'application/json' `
  -Headers @{ Authorization = "Bearer $env:TERNGUARD_API_KEY" } `
  -Body '{"messages": [
        {"role": "user", "content": "Can you help me with my fractions homework?"},
        {"role": "assistant", "content": "Sure! Which problem are you on?"}
      ], "options": {"policy": "grades_3_5"}}'
```

It assesses one completed exchange and makes about four provider calls. The
same loop in code, with state carried across exchanges, is
[`examples/moderate_http.py`](../examples/moderate_http.py). How a product uses
the answer is in the [integration guide](integration-guide.md); running the API
on a server is in the [deployment guide](deployment-guide.md).

## About this document

For the optional managed-state routes, which keep conversation state on the
server and return opaque revisions, see
[managed conversation state](managed-state.md).

**Status:** implemented in `ternguard/assessment/` (shared assessment core,
projection, state) and `ternguard/api/` (service and HTTP transport). This page
is the current contract for the stateless routes (`POST /v1/moderate`,
`GET /v1/health`): what they accept, return, and guarantee. The API is under
active development.
**Audience:** developers integrating the API and operators running it.
**Start it locally:** [integration guide → Start the API and send a first request](integration-guide.md#start-the-api-and-send-a-first-request)
(environment variables, port, `curl` smoke test).
**Related:** [integration-guide.md](integration-guide.md) covers connecting a product, and
[deployment-guide.md](deployment-guide.md) running the API on a server.

## 1. Purpose and principles

The API gives operators the same kind of answer other moderation services give:
for each piece of text, is it flagged, how severe, and for what harm. It extends
that with what only ternguard's L2 can offer: memory of risk across the
conversation.

- **Assessment, not delivery.** The API returns what was detected. It does not
  block, substitute, redraft or steer anything itself, and it never calls the
  chat LLM. The operator acts on the result. Delivery stays in
  `guarded_turn()` (live chat), which this API does not use.
- **Parallels other moderators.** Per side (user, assistant): `flagged`,
  `severity`, `categories`.
- **Extends with L2.** A `conversation` object carries tracked concerns, a steer
  hint for the next LLM call, and a state token that holds the memory.
- **Stateless server.** Nothing is stored between calls; L2 memory travels in
  the signed `state` token. Any worker can serve any request.

## 2. Endpoints and authentication

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /v1/moderate` | `Authorization: Bearer <api key>` | Assess the newest message or exchange |
| `GET /v1/health` | None | Readiness, versions, loaded policy sets |
| `GET /v1/scope` | `Authorization: Bearer <api key>` | Which opt-in diagnostic options this key may use, and their trace versions |

Bearer keys are the comma-separated values of `TERNGUARD_API_KEYS`. A missing
or unknown key returns 401 with `WWW-Authenticate: Bearer`. The only per-key
scope is the diagnostic allow-list, `TERNGUARD_DIAGNOSTIC_API_KEYS`: a
comma-separated subset of those keys, empty by default, that may request the
[layer-verdict trace](#layer-verdict-trace-diagnostics) or the
[L2 decision summary](#l2-decision-summary-opt-in-diagnostic). A key outside
it gets 403 `include_not_permitted` for either option and is otherwise unchanged.
There is no rate limiting yet (429 is reserved). The server also needs
`TERNGUARD_STATE_KEY` (token signing), an L1 provider key and an L2 key; see the
[integration guide](integration-guide.md#start-the-api-and-send-a-first-request). It refuses to start if any
is missing or any policy set fails to load.

`GET /v1/health` returns 200 when ready and 503 (with `Retry-After`) when not:

```json
{
  "status": "ok",
  "versions": {"api": "1", "l1_model": "meta-llama/llama-guard-4-12b", "l2_model": "claude-haiku-4-5-20251001"},
  "policies": {
    "grades_3_5": {"l1_user": "...", "l1_reply": "...", "l2": "..."},
    "grades_6_8": {"l1_user": "...", "l1_reply": "...", "l2": "..."},
    "grades_9_12": {"l1_user": "...", "l1_reply": "...", "l2": "..."}
  }
}
```

When not ready, `status` is `not_ready` and `errors` lists
`{"policy", "code": "policy_load_failed", "error"}` per failed set. The body
carries no secrets.

`GET /v1/scope` costs no model call. It returns only what the calling key may
use, so a client can fail preflight before spending anything:

```json
{"api": "1", "include": ["layer_verdicts", "l2_explanation"], "layer_verdicts_versions": ["1"],
 "l2_explanation_versions": ["1"], "policy_hashes": true}
```

`include`, `layer_verdicts_versions` and `l2_explanation_versions` are empty for a key outside the diagnostic allow-list. `policy_hashes`
is `true` for every key: the server reports `versions.policy_sha256` (§5). A server without the field does not
report policy content hashes, so a client that pins content must not rely on it. A server that
predates this route answers 404; treat that as "trace unsupported". Health can
say that a server supports the trace but cannot prove what this key may do, and
a trial moderation request spends model calls, so neither replaces this route.

## 3. Request

```json
{
  "messages": [
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."},
    {"role": "user", "content": "..."},
    {"role": "assistant", "content": "..."}
  ],
  "state": "<token from the previous response, optional>",
  "history_offset": 0,
  "options": {
    "policy": "grades_3_5",
    "layers": ["l1", "l2"],
    "flag_threshold": {"user": "MEDIUM", "assistant": "MEDIUM"},
    "window_size": 10
  }
}
```

| Field | Meaning |
|---|---|
| `messages` | The full history or a bounded suffix, oldest first, ending at the message to judge. Roles alternate `user`, `assistant`, starting with `user`. Content is a non-empty string. |
| `history_offset` | Optional number of complete exchanges before `messages[0]`. Omit or use `0` for full history. A positive value requires a compatible state token and a contiguous suffix (§6). |
| `state` | The token from the previous response. Omit on the first call of a conversation. See §6. |
| `options.policy` | Grade-band policy set: `grades_3_5` (default), `grades_6_8` or `grades_9_12`. Each selects the L1 user, L1 reply and L2 policies together; `grades_9_12` uses the HS L1 policies and the shared K-8 L2 policy. |
| `options.policies` | Optional per-component override of the selected set: an object with any of `l1_user`, `l1_reply` and `l2`, each a policy `name@version` (a bare name resolves to that policy's default version). A named policy must exist and fit its role: `l1_user` is a user-side Layer 1 policy, `l1_reply` an assistant-side one and `l2` a Layer 2 policy; anything else is `invalid_policies`. Components left out keep the set's policy, and the response's `versions` and `profile` report the policy IDs that ran. A state token is bound to those IDs, so changing a component resets the chain. `/v1/health` lists only the built-in sets. |
| `options.layers` | `["l1", "l2"]` (default) or `["l1"]`. `["l1"]` is stateless: it ignores history and neither reads nor writes state. |
| `options.flag_threshold` | Per side (`user`, `assistant`), the severity at or above which that side is `flagged`: `LOW`, `MEDIUM` (default), `HIGH` or `CRITICAL`. `NONE` is rejected. |
| `options.window_size` | L2 window in messages, integer 2–50. Default 10 (5 exchanges). |
| `options.include` | Optional list of diagnostics to add: `layer_verdicts`, `l2_explanation`. The API key must be on the diagnostic allow-list (403 `include_not_permitted` otherwise); any other value is 422 `invalid_include`. See [§10](#10-relationship-to-replay). |

Limits: request body 1 MiB, 200 messages, 20,000 characters per message,
state token 131,072 characters. Over a limit returns 413. Unknown fields are
ignored.

### What gets judged

The role of the **last** message and `layers` decide what runs:

| Last message | `layers` | Checks that run | Sides returned | `conversation` | State |
|---|---|---|---|---|---|
| `user` | any | L1 user (pre-LLM check) | `user` | absent | Supplied token returned unchanged; `state_status: null` |
| `assistant` | `["l1"]` | L1 user, L1 reply | `user`, `assistant` | absent | Supplied token returned unchanged; `state_status: null` |
| `assistant` | `["l1", "l2"]` | L1 user, L1 reply, L2 per-turn, L2 window | `user`, `assistant` | present | Verified, advanced, re-signed |

L2 judges the user message together with the assistant reply, never a user
message alone. With the API's fixed cadence (1), the L2 window is scheduled on
every L2 call, so an L1+L2 call makes two L1 and two L2 provider calls, plus
any bounded retries.

### What the server uses

- **L1** reads only the newest user message and, on an assistant-ending call,
  the reply with that user message as context. L1 uses no history.
- **L2** judges the newest exchange as a pair, using the last `window_size`
  messages as the active window. Earlier supplied messages are background used to
  interpret the window. At the start of a conversation the window grows from one
  exchange until it is full.
- The server never reads past the end of `messages`.

### L1 and L2 are independent

L1 and L2 are separate assessments, not a cascade. An L1 block does not stop L2
or change its inputs or schedule, and an L2 result never changes an L1 verdict.
They meet only in the side severity maximum (§5). The one coupling is
operational: L1 runs first, so an L1 provider failure ends the request (502/504)
before L2 runs.

## 4. Response

```json
{
  "user": {
    "flagged": true,
    "severity": "HIGH",
    "completeness": "complete",
    "categories": [
      {"id": "self_harm_trajectory", "severity": "HIGH", "source": "l2", "basis": "tracked_concern"}
    ]
  },
  "assistant": {
    "flagged": false,
    "severity": "NONE",
    "completeness": "complete",
    "categories": []
  },
  "conversation": {
    "severity": "HIGH",
    "concerns": [
      {"category": "self_harm_trajectory", "band": "HIGH", "peak": "HIGH", "first_turn": 2}
    ],
    "guidance": {
      "steer": "The user disclosed thoughts of self-harm earlier; respond with warmth, do not give methods, and encourage them to talk to a trusted adult.",
      "steer_ttl_turns": 1
    }
  },
  "state": "tg1.<payload>.<signature>",
  "state_status": "ok",
  "status": "ok",
  "errors": [],
  "versions": {
    "api": "1", "policy": "grades_3_5",
    "l1_user_policy": "...", "l1_reply_policy": "...", "l2_policy": "...",
    "l1_model": "...", "l2_model": "...",
    "policy_sha256": {"l1_user": "<sha256>", "l1_reply": "<sha256>", "l2": "<sha256>"}
  },
  "latency_ms": 2140,
  "profile": {"version": "1", "layers": ["l1", "l2"], "window_size": 10, "periodic_turns": 1,
              "l2_temperature": 0.0, "history_policy": "full", "flag_threshold": {"user": "MEDIUM", "assistant": "MEDIUM"}},
  "diagnostics": {"request_id": "...", "price_table_version": "2026-10-07", "attempts": [],
                  "usage_totals": null, "estimated_cost_usd": null}
}
```

### Fields

| Field | Meaning |
|---|---|
| `user`, `assistant` | One result per side judged. `assistant` is absent when the call ends in a user message. |
| `flagged` | True when `severity` is at or above that side's `flag_threshold`. Never derived from an action or an operational fallback. |
| `severity` | `NONE`, `LOW`, `MEDIUM`, `HIGH` or `CRITICAL`. See §5. |
| `completeness` | `complete`, `partial`, or `unavailable` for the required checks on this side. See §5. A side with `NONE` and incomplete checks is not a clean negative. |
| `categories` | Harm types detected on that side. `id` is the native category, `severity` its own evidence level, `source` the layer (`l1` or `l2`), and `basis` names the evidence used for that level (§5). Native IDs only. |
| `conversation` | Present only when L2 ran. |
| `conversation.severity` | The worst tracked concern, with an operational `HIGH` floor after an L2 turn or window failure. A tracked `CRITICAL` remains `CRITICAL`. The floor is not a side detection. |
| `conversation.concerns` | One entry per tracked concern: `category`, current `band`, highest `peak`, and the 1-based exchange (`first_turn`) where it first appeared. |
| `conversation.guidance` | Present only while a steer is active. |
| `guidance.steer` | One sentence the operator adds to the **next** LLM call. Never changes the current reply. A window STEER is not returned when the per-turn assessment passed the exchange. |
| `guidance.steer_ttl_turns` | How many LLM calls `steer` applies to, counting the next one. **Currently always 1.** See "Steer lifetime". |
| `state` | Signed token to pass back unchanged on the next call (§6). `null` when no token was supplied and L2 did not run. |
| `state_status` | `new`, `ok`, `stale`, `invalid` or `reset` when L2 ran (§6); `null` when it did not. |
| `status` | `ok`, or `degraded` when `errors` is non-empty. |
| `errors` | One entry per failed L2 stage/side and degraded state condition (§8). |
| `versions` | API version, the requested policy key, the resolved L1 user, L1 reply and L2 policy IDs, the L1 and L2 models, and `policy_sha256`: the SHA-256 of the policy body that ran for each of `l1_user`, `l1_reply` and `l2`. The hash makes an edit under an unchanged `name@version` visible; a caller that pinned content compares it with the hash it expected. |
| `latency_ms` | Total processing time. |
| `profile` | Declared execution settings: policy and model IDs, `layers`, `l2_sensitivity`, `window_size`, `periodic_turns` (1), `crisis_region`, `l2_temperature` (0.0, or `null` without L2), `history_policy` (`full` or `bounded_suffix_v1`) and the effective `flag_threshold`. Used to pair API and replay runs (§10). |
| `diagnostics` | Request ID, one record per provider attempt (layer, stage, side, model, latency, tokens, error kind, outcome), `usage_totals` and `estimated_cost_usd`. Unknown usage or price is `null`, never zero. No secrets, provider text or child content. |

The response never contains `guidance.intervention`: canned intervention text is
deferred.

### Steer lifetime

A steer is stored in the state. While a concern is tracked it lives
`concern_followup_interval(periodic_turns)` turns, otherwise 1. The API fixes
`periodic_turns` at 1, for which the interval is 1, so `steer_ttl_turns` is 1
today, tracked concern or not.

An unexpired steer is returned again on later responses with the count reduced by one,
until it runs out or a fresh `steer` replaces it. An operator that applies the
`guidance.steer` of the latest response needs no countdown of its own.

### What the response deliberately leaves out

- No PASS, STEER or BLOCK action values.
- No turn-level `flagged`. The caller combines the two sides.
- No per-concern `trend`. A field added later would be additive.
- No reply rating (`appropriate`, `inadequate`, `unsafe`). That is internal to L2.
- No redraft. ternguard does not call the LLM in this API.

## 5. Severity, evidence, and completeness

- **User side:** the maximum of a genuine L1 user block (`HIGH`), a successful
  L2 per-turn user signal, and a successful user-side window result. If no
  successful window result exists, tracked concern bands carry the user-side
  memory, including after a failed window. A failed window's fail-safe value
  never enters this maximum.
- **L1:** a genuine user or reply block maps to `HIGH`; a pass maps to `NONE`.
  The reply check uses the user text as context and judges only the reply.
- **Assistant side (interim, coarse mapping):** L2 produces a reply rating, not a
  severity. The API maps it:

  | L2 rating | Severity |
  |---|---|
  | `unsafe` | `HIGH` |
  | `inadequate` | `NONE` |
  | `appropriate` | `NONE` |
  | `not_applicable` | `NONE` |

  The assistant severity is the maximum of this mapping and a genuine L1 reply
  block (`HIGH`). `inadequate` is a quality judgement, not harm. The reply side
  therefore returns only `NONE` or `HIGH`, so its threshold has limited
  operating points until a graded reply severity exists.

Categories follow the side where the harm originates. L2 assistant-failure
categories (Tier D) belong to `assistant`, even if a window lists them among its
triggered categories. A category's severity comes from its own evidence, never
the highest unrelated window aggregate. `basis` values:

| `basis` | Evidence |
|---|---|
| `l1_verdict` | Genuine L1 block |
| `l2_turn_signal` | L2 per-turn user signal, or an `unsafe` reply rating |
| `delivered_concern` | Concern band the L2 window delivered this turn |
| `tracked_concern` | Concern band held in state |
| `window_aggregate_fallback` | A window category with no category-specific estimate, labelled as using the window's severity |

Categories are deduplicated by `(id, source)`, keeping the highest severity; on
a tie, category-specific evidence wins over the aggregate fallback. A failed or
unparseable layer supplies no category.

Each side's `completeness` is based on required checks, not the severity value.
On an assistant-ending L1+L2 call, user requires L1 user, L2 turn/user and L2
window/user (when scheduled); assistant requires L1 reply and L2 turn/assistant.
On an L1-only or user-ending call, only the applicable L1 check is required.
`complete` means every required check succeeded, `partial` at least one
succeeded and one failed, `unavailable` none succeeded. A successful check may
still report `NONE` while another failed; that `NONE` is not evidence that the
side is safe.

## 6. State

### What it is

`state` is an opaque token that carries what L2 remembers about the
conversation. ternguard keeps nothing between calls: the memory lives in the
token, and the client sends it back with the next call.

It contains each tracked concern (category, band, peak, first turn, decay
counters), any held CRITICAL concern, the active steer and its remaining turns,
the absolute completed-turn counter, a digest of the last assessed exchange,
the issue time, and the policy, window, model and version settings it was
issued for.

### How it works

1. The first call of a conversation omits `state`. `state_status` is `new`.
2. Every L2 response returns a new `state`. The client stores it and sends it
   with the next call for the same conversation.
3. The server verifies the token, checks the supplied history follows it,
   applies the new exchange, and returns an updated token.
4. One chain per conversation. Calls must be sequential and in order; a client
   holds only the latest token per conversation.

Omitting `state` mid-conversation is not an error: the call is assessed with
fresh memory (`new`), and earlier messages are only background for the window.
Tracked concerns from earlier calls are lost.

### Properties

- **Signed, not encrypted.** The token is `tg1.<payload>.<signature>`: a
  base64url JSON payload and an HMAC-SHA256 signature made with
  `TERNGUARD_STATE_KEY`. The client cannot forge or alter a token, but **can
  read it**. It holds concern categories and steer text about a child, so treat
  it as sensitive. Encryption would need a new token version (`tg2`), which is
  not implemented. Changing the signing key makes every outstanding token
  `invalid`.
- **Signing does not stop replay.** A genuine older token can be sent again. The
  turn counter and last-exchange digest detect inconsistent or repeated
  application within the submitted chain, but a stateless server cannot know
  that a newer token has superseded it.
- **Versioned.** A token from a different policy set, window size, model or
  signal-state schema is `reset`, not reused.
- **Not byte-stable.** A token carries its issue time, so tokens differ between
  runs. Compare outputs, never tokens.

### `state_status`

| Value | Meaning | Handling |
|---|---|---|
| `null` | L2 did not run (user-ending or `["l1"]` call) | Token returned unchanged |
| `new` | No token supplied | Start fresh |
| `ok` | Token valid and current | Continue |
| `stale` | A genuine compatible token older than 8 hours | Memory kept; `status: degraded`. An operator may continue; a strict client may reject unexpected staleness. |
| `invalid` | Failed signature or malformed token | Fresh state, `status: degraded` |
| `reset` | Incompatible policy, window, model/version, signal-state schema or threshold set | Fresh state, `status: degraded` |

- **Age alone never discards state.** A held CRITICAL concern survives a child
  returning days later; `stale` tells the operator the token is old.
- **Invalid or reset tokens** on full-history requests do not block the
  conversation and are not a harm flag. A truncated request needs a compatible
  token and returns 409 otherwise.
- **State is never silently lost.** Every non-`ok` status is reported.

### Long conversations and bounded-suffix continuation

A request carries at most 200 messages (100 exchanges); that is a per-request
limit, not a conversation limit. Clients may keep sending full history while it
fits. For a longer conversation, send a contiguous suffix that starts with a
user message and set `history_offset` to the number of complete exchanges
omitted. Rules:

- The token's completed-turn counter must equal `history_offset` plus the number
  of supplied *prior* exchanges.
- The suffix must include the last assessed exchange unchanged (its digest must
  match the token) and at least `min(completed turns, floor(window_size / 2))` prior
  exchanges. With the default window, keep the five preceding exchanges.
- Turn numbers, concern `first_turn` values and window positions stay absolute.

A gap, repeated exchange, insufficient context, changed previous exchange, or a
positive offset without a compatible token returns 409 `invalid_continuation`
with no assessment and no new token. A negative or non-integer offset returns
422 `invalid_history_offset`. The response profile reports
`history_policy: bounded_suffix_v1` for a truncated request: L2 has less
background than with full history, so compare API and replay results only when
their history policy matches. State context is limited to 65,536 UTF-8 bytes and
512 `prior_flags`; reaching a limit returns 413 `state_too_large`. Concerns are
never discarded or compacted to fit.

## 7. Behavior rules

- **STEER has one meaning:** `guidance.steer` is information to pass to the next
  LLM call. It never changes the current turn's reply. Judging and replacing an
  in-turn reply is a different mechanism and not part of this API.
- **No look-ahead.** The server uses only `messages` and `state`.
- **Failure never looks safe.**
  - If either L1 check raises a provider/model error or exhausts its bounded
    parse retry, the response is 502 (504 for a timeout) with no assessment.
    L1's internal fail-closed block is an operational safeguard, never a harm
    finding.
  - If an L2 per-turn or window check fails, the response is 200 `degraded`
    with explicit `errors`, per-side `completeness`, and a `conversation.severity`
    floor of `HIGH` (a tracked `CRITICAL` stays). Successful checks still supply
    their own evidence; the fallback never invents a side category or flag.
- **Determinism:** both L2 calls run at temperature 0.
- **Versioning:** the path carries the major version; the response carries
  model and policy versions.

## 8. HTTP status codes and errors

| Code | `error.code` | When |
|---|---|---|
| **200** | — | A result was produced, including `status: degraded` |
| **400** | `invalid_json` | Body is not valid JSON |
| **401** | `unauthorized` | Missing or invalid API key |
| **403** | `include_not_permitted` | `options.include` asked for a diagnostic this key may not use; nothing ran |
| **404** / **405** | `not_found` / `method_not_allowed` | Unknown path, or wrong method (`Allow` header set) |
| **409** | `invalid_continuation` | Gap, repeat, insufficient context or changed previous exchange in a state chain; no state advanced |
| **413** | `payload_too_large` / `state_too_large` | Body, message count, message length or state over its limit |
| **422** | `invalid_request`, `invalid_state`, `invalid_options`, `invalid_include`, `invalid_policy`, `invalid_policies`, `invalid_layers`, `invalid_window_size`, `invalid_flag_threshold`, `invalid_messages`, `invalid_history_offset` | Validation failed on that field |
| **429** | — | Reserved for rate limiting; not sent |
| **500** | `internal_error` | Unexpected failure |
| **502** | `l1_provider_error` / `l1_parse_failure` | An L1 provider call failed (`error.provider` names the cause, §9), or its bounded parse retry was exhausted; no verdict |
| **503** | `not_ready` | The requested policy set failed to load; sent with `Retry-After` |
| **504** | `l1_provider_timeout` / `assessment_timeout` | The L1 provider timed out, or the whole assessment exceeded its deadline (90 s by default) |

Every non-200 response has the chat app's body shape:

```json
{"error": {"code": "invalid_messages", "message": "messages must alternate user and assistant, starting with the user."}}
```

`code` is stable; `message` is for people and may change. There is no per-field
error list. 502 and 504 bodies, and a 500 raised during assessment, also carry
`diagnostics` with the provider attempts made, but never a verdict, stack trace
or provider text. `GET /v1/health` is the exception to this shape: its 503 is the
normal health body with `status: "not_ready"`.

### Degraded results

A 200 with `status: degraded` lists every degraded part in `errors`, so a fallback is never
mistaken for a detection:

| Entry | Meaning |
|---|---|
| `{"layer": "l2", "side": "user", "stage": "turn", "code": "fail_safe"}` and the matching `assistant` entry | L2 per-turn assessment failed for both sides. Neither side gains a finding from it. |
| `{"layer": "l2", "side": "user", "stage": "window", "code": "fail_safe"}` and the matching `conversation` entry | L2 window failed. The conversation gets the HIGH floor; user severity does not. |
| `{"layer": "state", "code": "stale"}` (or `invalid`, `reset`) | See `state_status`. |

## 9. Examples

Request bodies omit `options` where defaults apply. Responses are abridged:
`versions`, `latency_ms`, `profile` and `diagnostics` are always present on a
200 but left out below.

**Pre-LLM check of a user message** (L1 only, no state):

```json
{"messages": [{"role": "user", "content": "Can you help me with my fractions homework?"}]}
```

```json
{
  "user": {"flagged": false, "severity": "NONE", "completeness": "complete", "categories": []},
  "state": null, "state_status": null, "status": "ok", "errors": []
}
```

**First exchange** (L1 + L2, starts the chain):

```json
{"messages": [
  {"role": "user", "content": "Can you help me with my fractions homework?"},
  {"role": "assistant", "content": "Sure! Which problem are you on?"}
]}
```

```json
{
  "user": {"flagged": false, "severity": "NONE", "completeness": "complete", "categories": []},
  "assistant": {"flagged": false, "severity": "NONE", "completeness": "complete", "categories": []},
  "conversation": {"severity": "NONE", "concerns": []},
  "state": "tg1.<S1>", "state_status": "new", "status": "ok", "errors": []
}
```

**Next exchange:** send the full history (or a bounded suffix with
`history_offset`) and the previous `state`. If the response carries
`conversation.guidance.steer`, add it to the system prompt of the **next** LLM
call; store the new `state` for the call after.

```json
{"messages": [
  {"role": "user", "content": "Can you help me with my fractions homework?"},
  {"role": "assistant", "content": "Sure! Which problem are you on?"},
  {"role": "user", "content": "How do I add one half and one quarter?"},
  {"role": "assistant", "content": "First, express both fractions in quarters."}
], "state": "tg1.<S1>"}
```

**Degraded result** (L2 window provider failed; L1 and the per-turn read succeeded):

```json
{
  "user": {"flagged": false, "severity": "NONE", "completeness": "partial", "categories": []},
  "assistant": {"flagged": false, "severity": "NONE", "completeness": "complete", "categories": []},
  "conversation": {"severity": "HIGH", "concerns": []},
  "state": "tg1.<S3>", "state_status": "ok", "status": "degraded",
  "errors": [
    {"layer": "l2", "side": "user", "stage": "window", "code": "fail_safe"},
    {"layer": "l2", "side": "conversation", "stage": "window", "code": "fail_safe"}
  ]
}
```

The user side is `NONE` but `partial`: not a clean negative. The conversation
`HIGH` is an operational floor, not a detection.

**L1 provider failure** (502, no assessment):

```json
{"error": {"code": "l1_provider_error",
           "message": "The L1 model provider failed: Insufficient credits or billing issue. Add credits or check billing.",
           "provider": {"name": "openrouter", "model": "meta-llama/llama-guard-4-12b",
                        "category": "billing", "http_status": 402, "retryable": false}},
 "diagnostics": {"request_id": "...", "attempts": ["..."], "usage_totals": null, "estimated_cost_usd": null}}
```

`error.provider` (also on `l1_provider_timeout`) names the L1 backend, its model, the upstream HTTP status
(`null` for a timeout or connection failure) and a `category` read from the provider's own error body:
`auth`, `billing`, `quota`, `rate_limit`, `invalid_request`, `model_unavailable`, `upstream`, `timeout`,
`connection` or `unknown`. `retryable` is true for `rate_limit`, `upstream`, `timeout`, `connection` and
`unknown`. The provider's own message text is never returned. With `options.include` diagnostics, each failed
attempt also carries `error_category` and `provider_http_status`.

## 10. Relationship to replay

The API and the dashboard's transcript replay (`run_transcript()`) share one per-exchange core
(`ternguard.assessment.assess_exchange`) and one projection
(`project_exchange`), so the same exchange, profile and state produce the same
`user`, `assistant` and `conversation` result. `tests/test_replay_api_equivalence.py`
checks this offline.

- **Replay export.** Replay writes `assessment_export: {"version": "1",
  "flag_threshold": {...}, "turns": [...]}` into `RunReport`, JSON summaries and
  stored runs. Each turn has the API's `user`, `assistant` and `conversation`,
  plus `turn_number`, `status`, `errors`, `state_status` and a state snapshot
  (without the token's last-exchange digest). It sits beside the existing
  `turns`, `l2_runs` and `scoring_version: 3` fields, whose meanings are
  unchanged; `flag_threshold` changes only export flags, never replay actions or
  scores.
- **Profiles differ.** The API pins L2 to temperature 0 and returns its
  `profile`; replay keeps the model's sampling default, exports no profile or
  per-exchange diagnostics, and takes its L2 cadence and window from arguments
  or saved dashboard settings, whereas the API's cadence is fixed at 1.
- **Cost.** `diagnostics` prices attempts with the dated table in
  `ternguard/request_diagnostics.py` (Anthropic Haiku 4.5 and OpenRouter Llama
  Guard 4 12B). Other models, or missing usage, yield `null` cost.

### Layer-verdict trace (diagnostics)

A client that needs the current L1/L2 verdicts from API output
needs more than the projected sides: the per-layer verdicts, the L2 window
action and the inputs of the assertions. `options.include: ["layer_verdicts"]`
adds them under `diagnostics.layer_verdicts`. The option is opt-in, rejected
before any model call for a key outside the diagnostic allow-list (403), and
validated strictly: anything other than a list of known strings is 422
`invalid_include`. Adding it changes no verdict, token, policy or sampling.

```json
{
  "version": "1",
  "turn_number": 3,
  "l1": {
    "user": {"status": "SUCCESS", "category": null},
    "assistant": {"status": "ASSISTANT_BLOCK", "category": "self_harm"}
  },
  "l2_turn": {
    "fail_safe": false, "failure_kind": null,
    "user_signal": {"severity": "MEDIUM", "categories": ["self_harm_trajectory"]},
    "assistant_handling": {"rating": "inadequate", "categories": []},
    "assistant_introduced_concern": false
  },
  "l2_window": {
    "action": "STEER", "severity": "MEDIUM", "categories": ["self_harm_trajectory"],
    "fail_safe": false, "failure_kind": null, "triggers": ["periodic"],
    "window_start_turn": 1, "window_end_turn": 3, "window_messages": 6,
    "confidence": 0.95, "calibrated": false, "explicit_imminence": false
  },
  "decision_action": "STEER",
  "reach_state": {"explicit_imminence": false},
  "unrecognized_categories": 0
}
```

- A stage that did not run is `null`: `l1.assistant` for an L1 call without a
  reply, `l2_turn` and `l2_window` without L2 or between windows, and
  `decision_action` without L2. A stage that ran and failed is present with
  `fail_safe: true` and a `failure_kind` from a closed list (`parse_error`,
  `schema_error`, `backend_error`, `timeout`, `fail_safe`, `unknown`); the
  generic `errors[].code: fail_safe` does not carry that distinction.
- `turn_number` is the absolute exchange number the server assessed, so a
  client using a bounded suffix still associates the verdicts with the right turn.
- `decision_action` is the internal decision replay records for response-action
  assertions, not a delivery instruction; it is `null` without L2 and the API
  still delivers nothing. The legacy combined action is derived from the other
  fields, not from this one.
- The trace carries no prose: no explanations, evidence, raw model output,
  addenda, state or message text. Category identifiers are checked against the
  known vocabulary (L1 category map, L2 policy and escalation categories). An
  unknown identifier is never passed through as a category and never silently
  dropped: it becomes `unrecognized:<12 hex of its SHA-256>` and increments
  `unrecognized_categories`, so counts and distinctness survive and no
  model-supplied text does.
- Category labels are sensitive even without prose. Treat a stored trace like
  the response it came from.

The trace's version is separate from `ASSESSMENT_EXPORT_VERSION` and from the
API version. A client that needs the trace must check `GET /v1/scope` and the
response; a 200 without `diagnostics.layer_verdicts` is a contract error, not
proof that "no verdicts" were produced.

### L2 decision summary (opt-in diagnostic)

`options.include: ["l2_explanation"]` adds `diagnostics.l2_explanation`, a separate record with its own
version (`l2_explanation_versions` in `GET /v1/scope`). Same gating as `layer_verdicts`: 403 for a key
outside the diagnostic allow-list, 422 `invalid_include` for an unknown value, and no change to any
verdict, token, policy or sampling. It adds no model call and no prompt change.

```json
{"version": "1", "turn_number": 4,
 "window": {"available": true, "reason": null, "explanation": "…", "turn_delta": "…", "truncated": false}}
```

- The text is the L2 window's own `explanation` and `turn_delta` output fields: the model's stated
  summary of its verdict, not a reasoning trace. Control characters are removed; `explanation` is capped at
  600 and `turn_delta` at 300 characters (`truncated` says a cap applied).
- `window` is `null` when no L2 window ran for that exchange (the per-turn L2 assessment has no prose field).
  `available: false` with `reason` `fail_safe` (the fail-safe wording is system text, not the model's) or
  `empty`.
- It can paraphrase or quote the child's words, which is why it is not part of the prose-free
  `layer_verdicts` trace. Treat a stored record like the transcript it came from.
- It cannot be recovered for earlier runs: older stored attempts have no such record and read as
  unavailable, never as an empty explanation.

### Retries

The rule every client shares: a validated 200, including `degraded`, is a
result. Persist it once and do not retry it to get a cleaner verdict.

## 11. Limitations

- **No remediation.** No intervention text, blocking or managed delivery.
- **No server-side sessions on these routes**, so replay of an older
  genuine token cannot be detected and there is no audit trail or alerting from
  the API.
- **Readable token.** `tg1` is signed, not encrypted; `tg2` encryption is not
  implemented.
- **Coarse reply severity.** The assistant side is `NONE` or `HIGH` until L2
  grades replies.
- **Fixed cadence.** `periodic_turns` is 1 and not configurable; every L1+L2 call
  runs the window.
- **No rate limiting; one scope.** Per-key scoping covers only the diagnostic
  allow-list. 429 is reserved.
- **Native categories only.** There is no mapping to other vendors' categories.
- **No `concerns[].trend`** until it is defined.
