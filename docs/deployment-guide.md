# Deployment guide

How to run the ternguard moderation API on a server of your own, next to the
product that calls it. ternguard is software you host; there is no hosted
service. This guide covers the stateless route a connected product uses,
`POST /v1/moderate`, with `GET /v1/health` and `GET /v1/scope`.

How a product calls the API is in the [integration guide](integration-guide.md).
The request and response format is in the [API reference](api-contract.md).

**Outside this guide.** The repository also contains optional managed-state
routes under `/v2`, switched on with `TERNGUARD_MANAGED_CONFIG`. They keep
conversation state on the server with tenant-scoped persistence, so the
statements below about statelessness, retention and key scope do not apply to
them. They are under development and are described in
[managed conversation state](managed-state.md).
Leave `TERNGUARD_MANAGED_CONFIG` unset for the deployment described here.

## What to deploy

| Piece | On a server |
|---|---|
| Moderation API (`ternguard-api`) | Required. This is what your product calls. |
| Dashboard (`ternguard-app`) | Optional. Useful for running the Get started examples and viewing demo chats. It does not show API traffic. |
| Chat app (`ternguard-chat`) | A demo. Do not expose it. |

## Running the API

It is a long-running process built on Python's standard-library HTTP server.
Run it under a process supervisor or as a container, inside a private network
or behind a reverse proxy.

```bash
ternguard-api --host 0.0.0.0 --port 8767
```

- The default address is `127.0.0.1:8767`. `--host` and `--port` change it;
  `TERNGUARD_API_PORT` sets the default port.
- A source checkout reads `.env` from the working folder when one is there. An
  installed copy reads `<data folder>/.env` instead (`ternguard info` prints the
  path). A value already in the environment wins.
- It refuses to start, and says why, when `TERNGUARD_STATE_KEY`,
  `TERNGUARD_API_KEYS`, a key for the message check's provider (`OPENROUTER_API_KEY` or
  `TOGETHER_API_KEY`) or `ANTHROPIC_API_KEY` is missing, or when a policy set
  fails to load.

**Container.** The repository's `Dockerfile` builds one image for the dashboard
and the API, and `compose.yaml` has a service for each:

```bash
docker compose up api
```

The `api` service runs `ternguard-api --host 0.0.0.0 --port 8767`, takes its
keys from the environment, has a health check on `/v1/health`, and publishes
the port on the host's loopback address only (`127.0.0.1:8767`). Other
containers in the same Compose project reach it at `http://api:8767`. Compose
needs `TERNGUARD_APP_USERNAME` and `TERNGUARD_APP_PASSWORD` set even when you
start only `api`, because the file also describes the dashboard.

## Network

- Your product's backend calls the API. Never expose it to browsers.
- The API speaks plain HTTP. Terminate TLS at your proxy or keep the traffic
  inside a private network.
- The dashboard and live chat check the `Host` header. On a non-loopback bind
  the check is off until you name hosts, so behind a reverse proxy set
  `TERNGUARD_ALLOWED_HOSTS` (comma-separated) or `--allowed-host NAME` to your
  public host name. Other names then get 403.
- Outbound access to the message check's provider (OpenRouter or Together AI) and to
  Anthropic is required.

## Scaling

`/v1/moderate` keeps nothing between requests: conversation memory travels in
the signed `state` token. Any instance can serve any request, so several
instances can run behind a load balancer. Use the same signing key, policies and model configuration across instances. A different signing key invalidates the token. Policy IDs are bound to the token, but editing policy text under an existing ID can change results without resetting the chain.

## Secrets and keys

| Setting | Purpose |
|---|---|
| `OPENROUTER_API_KEY` or `TOGETHER_API_KEY` | The message check's provider. |
| `ANTHROPIC_API_KEY` | Conversation tracking. |
| `TERNGUARD_STATE_KEY` | Signs the state token. Rotating it invalidates every outstanding token, so every conversation's tracking restarts. |
| `TERNGUARD_API_KEYS` | Comma-separated bearer keys your callers send. |
| `TERNGUARD_DIAGNOSTIC_API_KEYS` | Optional subset of those keys that may request layer-verdict diagnostics. Leave empty in a deployment. |
| `TERNGUARD_POLICY_DIR` | Optional folder of your own policies ([integration guide](integration-guide.md#policies)). |

Supply them from the environment or a secret store. On `/v1/moderate` every
key in `TERNGUARD_API_KEYS` has the same rights; the diagnostics allow-list is
the only per-key difference. There are no per-client rights or quotas.

Generate a state key once and keep it stable:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

## Health

`GET /v1/health` needs no key and carries no secrets. It answers 200 when the
API is ready and 503 with `Retry-After` when a policy set did not load. Use it
for readiness probes. Its body lists the API version, the models and the loaded
policy sets.

```bash
curl http://127.0.0.1:8767/v1/health
```

On Windows PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8767/v1/health
```

`GET /v1/scope` verifies a client key without a model call.

## Data

For `/v1/moderate`:

- **The API stores nothing.** No conversation text, no result and no token is
  written to disk, so there is nothing to retain or purge on this route.
- **Message text leaves your network.** It is sent to the message check's provider and to
  Anthropic for checking. Your agreements with those providers apply.
- **The state token is readable.** It is signed, not encrypted, and holds
  concern categories and steer text about a user. Your product stores it; keep
  it on your servers.
- **The request log has no message text.** Each request is logged as one line
  with the client address, time, request line and status.

Elsewhere in ternguard:

- The Get started examples store their transcripts and results in the
  dashboard's local SQLite file.
- The demo chat app stores its conversations there too; its retention defaults
  to 30 days. While it runs, it deletes older chats with their audit records,
  and older suppressed drafts.

## The dashboard on a server

Optional. Run one instance with its SQLite file on a persistent volume. It
refuses to start on a non-loopback `--host` unless `TERNGUARD_APP_USERNAME` and
`TERNGUARD_APP_PASSWORD` are both set. Details are in the
[run guide](run-guide.md#dashboard-storage-and-docker). To let its Integrate
page check your API, set `TERNGUARD_URL` to the API's address
and `TERNGUARD_API_KEY` to a client key.

`compose.yaml` publishes the dashboard on the host's loopback address only
(`127.0.0.1:8765`), like the API. To reach it from other machines, put a TLS
proxy in front of it, or change the port line to `"8765:8765"`; it is then
reachable from the network and protected only by its username and password,
over plain HTTP.

## Latency

With the default layers and window cadence, a completed exchange makes four provider calls before retries. The message
check on the user's message goes first; if it fails, nothing else is sent. Then
the message check on the reply and conversation tracking for the exchange and
for the conversation run at the same time. A failed call may be retried a
bounded number of times.

- Every answer reports its total processing time in `latency_ms`, and
  `diagnostics.attempts` lists each provider call with its own latency.
- The whole assessment has a 90-second deadline. Past it the answer is 504
  `assessment_timeout`.
- The reply has to be held until the answer arrives, so streaming a reply to
  the user token by token is not compatible with acting on findings about that
  reply.

To measure the concurrent implementation, send the
[integration guide's first request](integration-guide.md#the-http-request)
several times against your deployment without a state token. Record median,
minimum and maximum `latency_ms` for successful assessments. For a client
timeout, also measure elapsed time from your backend with representative
conversation histories. The three concurrent calls overlap, so their
individual timings in `diagnostics.attempts` should be read alongside the
request's total time.

### Measured latency

On 2026-12-04, a development machine sent seven requests over loopback to
ternguard, which called the providers over the internet. Each request ran the
user message check first and the other three calls concurrently. All seven
assessments succeeded with four provider calls each.

| | Observed with concurrent calls |
|---|---|
| Request | One completed exchange, no state token, policy set `grades_3_5` |
| `latency_ms` | Median 3.31 s (3.28 to 4.45 s) |
| Message check, user (`meta-llama/llama-guard-4-12b`, OpenRouter) | Median 0.38 s (0.34 to 1.24 s) |
| Message check, reply (same model) | Median 0.38 s (0.35 to 0.52 s) |
| Conversation tracking, exchange (`claude-haiku-4-5-20251001`, Anthropic) | Median 1.22 s (1.15 to 1.47 s) |
| Conversation tracking, conversation (same model) | Median 2.94 s (2.92 to 3.21 s) |
| `diagnostics.estimated_cost_usd` | Median $0.0063 ($0.0063 to $0.0432) |

The 2026-12-01 sample used the earlier sequential implementation. Its seven
requests had a median `latency_ms` of 5.3 s (5.0 to 6.4 s).

## Upgrades

- Pin a release or a commit.
- Without Docker, stop ternguard, then run `python -m pip install -U "ternguard[openrouter]"`
  in its virtual environment (or `uv tool upgrade ternguard`). Data in the data folder is kept and
  database changes apply on first start.
- Expect `state_status: "reset"` on continuation after a change to a bound setting such as a policy ID, window size or L2 model. Tracking restarts for that conversation; it is not
  an error.
- Compare `versions` in the answers when results change. `versions.policy_sha256`
  shows a policy edit even under an unchanged name and version.
- Changes within `/v1` are additive ([API reference](api-contract.md#version-and-compatibility)).
- Send the examples and some of your own conversations through the API after an upgrade.

## Monitoring

ternguard has no metrics endpoint. These signals exist today:

| Signal | Use |
|---|---|
| `GET /v1/health` | Uptime and readiness checks. |
| `latency_ms`, `status`, `errors`, `state_status` in every answer | Your product logs them per call; your own monitoring charts latency, the degraded rate and resets. |
| `diagnostics` in every answer (request id, provider attempts, usage and a cost estimate when known; no secrets and no user text) | Tracing one call; cost tracking. |
| HTTP status codes | 502 and 504 rates show provider trouble. 401 shows a key problem. 409 shows an integration bug. |
| The request log on stderr | One line per request. Collect it with your host's log pipeline. Startup problems are written to stderr too. |

Alerting a person about a finding is your product's work in this release; see
[Operating](integration-guide.md#operating) in the integration guide.

## What is not provided

- No hosted service.
- No rate limiting. Status 429 is reserved and never sent.
- No per-client rights or quotas.
- No encrypted state token.
- No audit trail and no alerting on the API path.
- No metrics endpoint and no direct connection to monitoring tools.
- No high-availability reference setup and no Kubernetes manifests.
- No TLS in the server itself.
- No session review in API answers.
- One provider for conversation tracking (Anthropic).

These are yours to add around the service. ternguard is early-stage tooling for
operators. It is not a safety guarantee.
