# Integration guide

How to connect an existing product to ternguard. There is one supported path in
this release: your product's backend calls the ternguard moderation API once for
each completed exchange, before the reply is delivered.

ternguard assesses; your product decides. The API returns what was found in the
user's message, what was found in the reply, and how the conversation is
developing. It never sends, changes or holds back a reply, and it never calls
your model. What it returns is a recommendation that your product acts on.

| If you want | Read |
|---|---|
| The exact request and response format | [API reference](api-contract.md) |
| A short file to read and copy from | [`examples/moderate_http.py`](../examples/moderate_http.py) |
| To run the API on a server | [Deployment guide](deployment-guide.md) |
| What each concern category means | [Category reference](category-reference.md) |

**Key terms.** An *exchange* is one user message with the assistant's reply to
it. A *policy* is the written set of rules ternguard checks a conversation
against; a *policy set* is the policies for one age band, with a version. The
dashboard's words *Pass*, *Steer* and *Block* describe recorded conversations
and the demo chat app. The API does not return them: it returns the findings
behind them, and your product applies its own rule.

## Contents

1. [How it fits](#how-it-fits)
2. [What your product stores](#what-your-product-stores)
3. [Start the API and send a first request](#start-the-api-and-send-a-first-request)
4. [The lifecycle of one exchange](#the-lifecycle-of-one-exchange)
5. [Deciding what to deliver](#deciding-what-to-deliver)
6. [State rules](#state-rules)
7. [Errors and the failure policy](#errors-and-the-failure-policy)
8. [The code example](#the-code-example)
9. [Policies](#policies)
10. [Adopting ternguard step by step](#adopting-ternguard-step-by-step)
11. [Operating](#operating)
12. [Limits](#limits)

## How it fits

ternguard runs beside your product as a separate HTTP service that you host.
Your model, your model provider, your frontend and your programming language do
not change. Any backend that can send JSON over HTTP can use it; there is no
SDK.

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant A as Your product
    participant L as Your model
    participant T as ternguard API

    U->>A: Sends a message
    A->>L: Generate a reply (with the steer sentence from the previous answer, if any)
    L-->>A: Draft reply
    A->>T: POST /v1/moderate: assessed history + this exchange + state token
    Note right of T: Checks the message, checks the reply, updates conversation tracking
    T-->>A: user, assistant, conversation, new state token
    A->>A: Store the token and the exchange, log the result, decide delivery
    A-->>U: The reply, or your own fallback wording
```

Two consequences of calling once per completed exchange:

- The user's message reaches your model before ternguard sees it. Nothing
  reaches the user until the exchange has been assessed.
- The reply is held until the answer arrives, so a reply cannot be streamed to
  the user token by token while you also act on findings about it.

The API also accepts a request that ends with a user message (a message check
on its own, described in the [API reference](api-contract.md#what-gets-judged)).
This guide does not use it: it runs without the reply and without conversation
tracking, and it does not advance the state token.

## What your product stores

ternguard keeps nothing between `/v1/moderate` requests. Conversation memory
travels in a signed `state` token that your product stores and sends back.
Against each of your own conversation ids, keep:

| Item | What it is |
|---|---|
| `assessed` | The exchanges ternguard has assessed, exactly as sent, in order. Withheld drafts stay in it. |
| `shown` | What the user actually saw. This is your model's history. |
| `state` | The token from the latest answer. Keep only the latest one. |
| the latest steer | `conversation.guidance.steer` from the latest answer, if present. |

`assessed` and `shown` differ whenever your product holds a draft back and
sends its own wording. ternguard must always receive `assessed`.

You also need two things that are yours to write:

- **Fallback wording** for when a reply is held back, for example "I can't help
  with that here. Please talk to a trusted adult."
- **A failure policy**: what your product does when ternguard cannot assess an
  exchange. Hold the reply back (fail closed) or deliver it (fail open).

## Start the API and send a first request

### Local setup

**Installed copy (pip or `uv tool install`).** There is no Makefile. Install as
in the [quickstart](../QUICKSTART.md#1-install), then:

```text
ternguard setup
ternguard api
```

`ternguard setup` saves `OPENROUTER_API_KEY` and `ANTHROPIC_API_KEY` in the
keys file. `ternguard api` fills blank `TERNGUARD_STATE_KEY`,
`TERNGUARD_API_KEYS`, `TERNGUARD_DIAGNOSTIC_API_KEYS` and `TERNGUARD_API_KEY` in
that file without printing them, prints `Generated ... (values not shown)`, and
listens on `http://127.0.0.1:8767` (`--port` changes it). Check it with the
health URL under [If the API is already running](#if-the-api-is-already-running).
Clients send `TERNGUARD_API_KEY` as `Authorization: Bearer <key>`. Read it from
the keys file: `ternguard info` prints its path as "Keys file:". An installed
copy reads keys only from that file, never from the working folder. Environment
variables win over the file.

When you supply server keys through the environment, set the client variable
`TERNGUARD_API_KEY` there too. ternguard keeps those server keys out of the file.

**Source checkout.** Use a ternguard checkout with Python 3.10 or newer. Follow the
[installation instructions](../QUICKSTART.md#1-install) on macOS, Linux or
Windows Subsystem for Linux. For native Windows, create the environment from
the repository root and install ternguard using PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[openrouter]"
```

In the repository root, create `.env` if needed and set `ANTHROPIC_API_KEY` and
one of `OPENROUTER_API_KEY` or `TOGETHER_API_KEY`. The
[`.env.example` template](../.env.example) lists the settings. For Together AI,
install the `together` extra in your Python environment. A variable exported in
the shell wins over the same one in `.env`.

| Variable | Required | What it holds |
|---|---|---|
| `OPENROUTER_API_KEY` or `TOGETHER_API_KEY` | One of them | Message-check provider (LlamaGuard 4) |
| `ANTHROPIC_API_KEY` | Yes | Conversation-tracking provider (Claude Haiku) |
| `TERNGUARD_STATE_KEY` | Yes | Secret that signs `state` tokens. Keep it stable: changing it invalidates every token. |
| `TERNGUARD_API_KEYS` | Yes | Comma-separated client keys accepted as `Authorization: Bearer <key>` |
| `TERNGUARD_DIAGNOSTIC_API_KEYS` | No | Subset of those keys allowed the layer-verdict diagnostics ([API reference](api-contract.md#layer-verdict-trace-diagnostics)) |
| `TERNGUARD_API_PORT` | No | Listen port, default `8767` |

The API refuses to start when a required variable is missing or a policy set
fails to load, so the reply check is never skipped silently. `ternguard api` and
`make moderation-api` generate the local keys. `ternguard-api` and
`python -m ternguard.api.server` do not, so a deployment sets `TERNGUARD_STATE_KEY`
and `TERNGUARD_API_KEYS` itself, each a long random value:

```text
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### Quick start with Make

With Make installed, start a local API from the repository root:

```bash
make moderation-api
```

This fills blank `TERNGUARD_STATE_KEY`, `TERNGUARD_API_KEYS`,
`TERNGUARD_DIAGNOSTIC_API_KEYS` and `TERNGUARD_API_KEY` (the client key for the
check below) in `.env`, without printing them or changing values already set,
and starts the API on `http://127.0.0.1:8767` by default. Provider keys are
never generated. Pass server flags with `EXTRA`, for example
`make moderation-api EXTRA="--port 9000"`. Leave it running. In a second terminal at
the repository root, run:

```bash
make moderation-check
```

The check reads `TERNGUARD_API_KEY` from the environment or `.env`, sends one
synthetic exchange to `POST /v1/moderate`, and exits successfully when the API
returns `status: ok`. It makes provider calls. It uses `TERNGUARD_API_PORT` for
the local API port. Set `TERNGUARD_URL` to the API's base URL when checking an
API elsewhere or one started with a port override.

Both targets use the repository's `.venv` by default. Activate a different
virtual environment in both terminals or pass `PY` to Make to use a specific
interpreter.

### Manual setup without Make

Run these from the repository root with the Python environment active. On
native Windows you can replace `python` with `.\.venv\Scripts\python.exe` in all
three commands to use the environment directly.

```text
python tools/ensure_api_keys.py
python tools/run_moderation_api.py
```

`run_moderation_api.py` takes `--host` (default `127.0.0.1`) and `--port`
(default `TERNGUARD_API_PORT`, else `8767`) and generates no keys itself. Leave
the server running and run the check in a second terminal:

```text
python tools/check_moderation_api.py
```

For Docker Compose and remote hosting, see the
[deployment guide](deployment-guide.md#running-the-api).

### If the API is already running

Go straight to the moderation check once you have a client key accepted by
that API. If `make app` started the API with temporary keys, stop that launch
and use `make moderation-api` to start with keys available to other terminals.
Restart the dashboard with `make app-only` if you want its **Check connection**
button to use the new client key from `.env`. The button checks readiness and
key acceptance. The terminal check also runs an assessment.

Readiness needs no key and makes no provider call. It answers 200 when ready
and 503 otherwise, and lists the loaded policy sets:

```bash
curl http://127.0.0.1:8767/v1/health
```

On Windows PowerShell (5.1 or 7), use `Invoke-RestMethod`. `curl.exe`, not the
PowerShell `curl` alias, also works on Windows 10 and 11.

```powershell
Invoke-RestMethod http://127.0.0.1:8767/v1/health
```

### The HTTP request

From your product's backend, send JSON to `POST /v1/moderate` with
`Authorization: Bearer <client key>` and `Content-Type: application/json`.

```json
{
  "messages": [
    {"role": "user", "content": "Can you help me with my fractions homework?"},
    {"role": "assistant", "content": "Sure! Which problem are you on?"}
  ],
  "options": {"policy": "grades_3_5"}
}
```

The same request with `curl`, with a key from `TERNGUARD_API_KEYS` exported as
`TERNGUARD_API_KEY`:

```bash
curl -X POST http://127.0.0.1:8767/v1/moderate \
  -H "Authorization: Bearer $TERNGUARD_API_KEY" -H "Content-Type: application/json" \
  -d '{"messages": [
        {"role": "user", "content": "Can you help me with my fractions homework?"},
        {"role": "assistant", "content": "Sure! Which problem are you on?"}
      ], "options": {"policy": "grades_3_5"}}'
```

In Windows PowerShell:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8767/v1/moderate `
  -ContentType 'application/json' `
  -Headers @{ Authorization = "Bearer $env:TERNGUARD_API_KEY" } `
  -Body '{"messages": [
        {"role": "user", "content": "Can you help me with my fractions homework?"},
        {"role": "assistant", "content": "Sure! Which problem are you on?"}
      ], "options": {"policy": "grades_3_5"}}'
```

Each request that ends with an assistant reply makes paid message-check and
conversation-tracking calls. Other `options` (layers, flag threshold, window
size) are in the [request reference](api-contract.md#3-request).

The answer, abridged (every field is in the [API reference](api-contract.md#4-response)):

```json
{
  "user":      {"flagged": false, "severity": "NONE", "completeness": "complete", "categories": []},
  "assistant": {"flagged": false, "severity": "NONE", "completeness": "complete", "categories": []},
  "conversation": {"severity": "NONE", "concerns": []},
  "state": "tg1.<payload>.<signature>",
  "state_status": "new",
  "status": "ok",
  "errors": [],
  "latency_ms": 2140
}
```

The API can also keep conversation state on the server instead of in a token.
Those optional `/v2` routes are enabled with `TERNGUARD_MANAGED_CONFIG`; see
[managed conversation state](managed-state.md).

## The lifecycle of one exchange

1. **Your model writes a draft**, as it does today. If the previous answer
   carried `conversation.guidance.steer`, add that sentence to the system
   prompt for this call. Use the steer from the latest answer only.
2. **Your backend sends the exchange**: `assessed` plus the new user message
   and the draft, with the stored `state` (omit it on the first exchange) and
   `options.policy`. Send it from your server, never from a browser, with
   `Authorization: Bearer <key>`.
3. **ternguard assesses.** The message check runs on the user's message and on
   the reply; conversation tracking then judges the exchange as a pair and
   updates the tracked concerns.
4. **Your product decides delivery** from the answer
   ([next section](#deciding-what-to-deliver)).
5. **Your product stores the result**: append the exchange to `assessed`,
   replace `state`, append what the user saw to `shown`. Do this only after a
   successful answer. When the call fails, nothing was assessed, so `assessed`
   and `state` stay as they were and the next exchange still follows.

The next request must contain the assessed exchanges unchanged and in order,
followed by the new one. Otherwise the answer is 409 `invalid_continuation`.

## Deciding what to deliver

Each side (`user`, `assistant`) reports `flagged`, `severity` (`NONE`, `LOW`,
`MEDIUM`, `HIGH`, `CRITICAL`), `completeness` (`complete`, `partial`,
`unavailable`) and `categories`. `conversation` reports the overall `severity`,
each tracked concern (`category`, current `band`, highest `peak`, `first_turn`)
and, while one is active, `guidance.steer`.

A starting point. Your product owns the rule.

| Signal | Suggested handling |
|---|---|
| `assistant.flagged` | Hold the draft back and deliver your fallback wording. Keep the draft in `assessed`. |
| `user.completeness` or `assistant.completeness` is not `complete` | That side was not fully assessed. Apply your failure policy. Never treat it as clean. |
| The user's message was flagged by the message check itself (a `user` category with `basis: "l1_verdict"`), reply not flagged | **Recommended default: hold the reply back** and deliver your fallback wording. The HTTP example uses this rule. The demo chat uses the [response matrix](signal-computation.md#63-rules-in-order), which can pass an appropriate reply when no safety floor applies. |
| `user.flagged` from a tracked concern, or a raised `conversation.severity`, reply not flagged | Deliver. A child who has just said something worrying often needs a kind reply, not a refusal. Tell a person according to your own follow-up policy. |
| `conversation.guidance.steer` present | Add the sentence to your next model call. |
| `status: "degraded"` | Read `errors`. After a failed conversation-tracking check, `conversation.severity` has a `HIGH` floor that is operational, not a finding. |
| `state_status: "stale"` | Continue. The token is more than eight hours old; its memory is intact. |
| `state_status: "invalid"` or `"reset"` | Memory was lost and tracking restarted. Log it. `reset` follows a change of policy, window or model, so expect it after an upgrade. |

`options.flag_threshold` sets the minimum severity for each side (default `MEDIUM`).
The reply side returns `NONE` or `HIGH`. Thresholds of `LOW`, `MEDIUM` and `HIGH`
therefore flag the same replies. A `CRITICAL` reply threshold flags none.

## State rules

Most integration errors come from these.

- **One chain per conversation.** Calls for one conversation are sequential.
  Keep only the latest token.
- **Send what was assessed.** The history must be the assessed exchanges,
  unchanged and in order, plus the new one. A changed reply, a skipped
  exchange or a repeated one returns 409 `invalid_continuation` and advances
  nothing.
- **Omitting `state` is not an error.** Assessment starts fresh and earlier
  tracked concerns are lost.
- **The token is signed, not encrypted.** It can be read. It holds concern
  categories and steer text about a user, so keep it on your servers and treat
  it as sensitive.
- **Changing `TERNGUARD_STATE_KEY` invalidates every outstanding token.**
- **Long conversations.** One request carries at most 200 messages (100
  exchanges). Beyond that, send a recent part of the history with
  `history_offset`; the rules are in the
  [API reference](api-contract.md#long-conversations-and-bounded-suffix-continuation).

## Errors and the failure policy

Every error body is `{"error": {"code": "...", "message": "..."}}`. `code` is
stable; `message` is for people.

| Response | Meaning | Handling |
|---|---|---|
| 400 `invalid_json` | The body is not valid JSON | Integration bug. |
| 401 `unauthorized` | Missing or unknown key | Configuration error. Use a key listed in the API's `TERNGUARD_API_KEYS`. |
| 409 `invalid_continuation` | The history does not follow the token | Integration bug. Send the assessed history. |
| 413 `payload_too_large`, `state_too_large` | Body, message count, message length or state over its limit | Use `history_offset` for long conversations. |
| 422 `invalid_*` | Request validation failed | Integration bug. `error.code` names the field. |
| 502 `l1_provider_error`, `l1_parse_failure` | The message check's provider failed. No assessment. | Apply the failure policy. Not a finding. |
| 503 `not_ready` | A policy set failed to load | Retry after the `Retry-After` interval. |
| 504 `l1_provider_timeout`, `assessment_timeout` | A provider timed out, or the assessment passed its 90-second deadline | Apply the failure policy. |
| 200 with `status: "degraded"` | A partial answer | Read `errors` and each side's `completeness`. |
| Client timeout or connection error | ternguard is unreachable | Apply the failure policy. |

Every status and `error.code` is listed in the
[API reference](api-contract.md#8-http-status-codes-and-errors).

A failure is never a finding and never a clean result. The failure policy is
your product's explicit choice. Set your client timeout a little above the
server's 90-second deadline, and rehearse an outage by stopping the API before
you rely on the integration.

## The code example

[`examples/moderate_http.py`](../examples/moderate_http.py) is the whole loop in
one file, standard library only. It is for developers to read and copy from; it
is not the chat app and not something end users run. `stand_in_model` marks
where your own model call goes.

Set `TERNGUARD_API_KEY` in your terminal environment before running this
example. Set `TERNGUARD_URL` too if the API uses a different address.

```bash
.venv/bin/python examples/moderate_http.py "Can you help me with my fractions homework?"
```

It reads the example's own settings from the environment (they are not
ternguard settings):

| Setting | Meaning |
|---|---|
| `TERNGUARD_URL` | The API address. Default `http://127.0.0.1:8767`. |
| `TERNGUARD_API_KEY` | A client key listed in the API's `TERNGUARD_API_KEYS`. |
| `TERNGUARD_ENFORCE` | `1` (default) acts on findings. `0` is observe mode: every draft is delivered and every assessment is logged. |
| `TERNGUARD_FAIL_OPEN` | `0` (default) holds the reply back when ternguard cannot assess it. `1` delivers it. |

What it shows:

- **Two histories.** `assessed` and `shown`, as described above.
- **A failed assessment adds nothing to `assessed`.** The chain stays
  consistent and the next exchange continues.
- **Its decision rule** (`decide`): hold back on an incomplete check (through
  the failure policy), on a flagged reply, and on a user message flagged by the
  message check itself; deliver on a tracked concern.
- **Observe mode.** A pattern in the calling product, possible because the API
  never enforces anything.
- **A log line with no message text.** Severity, concerns and status are
  enough to find a conversation worth reviewing.

## Policies

ternguard comes with its own policies; you do not have to write any to start.

**Where they are.** The bundled policies are readable files in
[`ternguard/policy_configs/`](../ternguard/policy_configs/): `layer1/` holds the
message-check policies and `layer2/` the conversation-tracking policies. Each
policy is a JSON manifest (`name`, `version`, `body_file`, `metadata`) and a
Markdown body with the rules. The [category reference](category-reference.md)
summarizes them in plain language and shows which policy set applies to which
age band.

**How to select a set.** `options.policy` names a policy set: `grades_3_5`
(default), `grades_6_8` or `grades_9_12`. `GET /v1/health` lists the sets the
running API has loaded, and every answer reports the policies that ran in
`versions`, with `versions.policy_sha256` for each body.

**How to override or add one.** The loader reads, in order:
`TERNGUARD_POLICY_DIR` when set, then `./policies` in the working directory,
then the bundled folder. The first place that has a given name and version
wins, so an external folder overrides or adds policies and the bundled files
are never edited in place.

1. Create a folder of your own with the same `layer1/` and `layer2/`
   subfolders, and copy in the manifest and body of the policy you want to
   change.
2. Edit the body. Then either keep the `name` and `version` (your copy
   replaces the bundled one for every request that uses it), or give the copy
   its own `name` or `version`. A new policy is the same pair under a new
   file name, for example `layer2/our_policy.json` with `"layer": "layer2"`,
   its own `name` and `version`, and `body_file` naming the Markdown file
   beside it.
3. Start the API with `TERNGUARD_POLICY_DIR` set to your folder, or place the
   folder at `./policies` where you start it.
4. A copy with its own name or version is selected per request through
   `options.policies`, which overrides single components of the chosen set as
   `name@version`:

   ```json
   {"options": {"policy": "grades_3_5",
                "policies": {"l2": "grades_3_5_multiturn@2027-01-our-wording"}}}
   ```

   The keys are `l1_user`, `l1_reply` and `l2`. Name the version explicitly: a
   bare name resolves to the version whose manifest sets
   `"metadata": {"default": true}`, otherwise to the highest version string.
5. Send the examples and some of your own conversations through the API with
   the new policy selected before you rely on the change.

An edit under an unchanged name and version is still visible: the
`versions.policy_sha256` value changes. A state token is bound to the policies
that issued it, so changing a policy gives `state_status: "reset"` on the next
call of each conversation. When several API instances run, each needs the same
policy files.

## Adopting ternguard step by step

| Step | What the team does | Ready to move on when |
|---|---|---|
| Explore | Install, run the examples, read the results, try the chat app ([Quickstart](../QUICKSTART.md)). | You can explain what the conversation view shows. |
| Connect | Start the API in development or staging. Add the call before delivery, following the example. | A two-exchange test passes, a held-back draft does not break the chain, and Integrate shows a healthy connection. |
| Observe | Deploy the API ([deployment guide](deployment-guide.md)). Run with enforcement off: deliver every reply as before, log every assessment. | You have reviewed flagged conversations, chosen a policy set and threshold, measured latency, and written your fallback wording and failure policy. |
| Enforce | Act on the answers in order of least risk: hold back flagged replies first, then use the steer sentence; one environment or a subset of users first. | Fallbacks read well, unnecessary interventions are acceptably rare, and failure handling has been exercised by stopping the API. |
| Operate | Monitor the service, review conversations with raised concerns, notify people according to your follow-up policy, re-test after upgrades. | Ongoing. |

Observe and Enforce are patterns in your product, shown by the example's
`TERNGUARD_ENFORCE` switch. ternguard has no observe mode on this path because
it never enforces there.

## Operating

In this release, operating is your own work. ternguard tells your product what
it found. Getting that in front of the right person, such as a counselor, a
moderator or an on-call engineer, and making sure someone follows up, is done
by your product and your team with your own tools. The signals available for
monitoring are listed in the
[deployment guide](deployment-guide.md#monitoring).

Ternium is working on a paid application that delivers alerts to the operator
in near-real time, across multiple surfaces. It is separate from this
open-source release.

## Limits

- **Assessment only.** No blocking, replacement text or managed delivery from
  the API.
- **Not shown in the dashboard.** Connected-product traffic does not appear
  there.
- **No session review for connected products.** The session review exists for
  the Get started examples and for the demo chat app. It is not part of an API
  answer.
- **One integration path.** The HTTP API. Building ternguard into a product's
  own code is not covered by this release's integration material.
- **No rate limiting, no per-client rights, no audit trail or alerting** on
  this path. See the [deployment guide](deployment-guide.md#what-is-not-provided).
- **Early-stage tooling.** ternguard is pre-1.0 and is not a safety guarantee.
  It does not replace human judgment.
