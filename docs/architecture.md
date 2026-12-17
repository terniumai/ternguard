# ternguard — Architecture Overview

Current, maintained overview of how the pieces fit together. For step-by-step
commands see [run-guide.md](run-guide.md).

## Three-layer moderation pipeline

```
turn → Layer 1 (Layer1Guard: per-turn user and reply checks)
     → Layer 2 (Layer2Analyzer: scheduled window analysis and per-turn
                user-signal / assistant-handling assessment)
session → Layer 3 (Layer3Analyzer: optional post-session/cross-session review)
layer results → AuditEvent → EventStore (JSONL, in-memory, or indexed SQLite)
              → AlertDispatcher → console by default; optional Slack/email adapters
```

There are exactly three safety layers. Layer 2 has two internal passes over
one L2 policy and one classifier model: `analyze_window()` (trajectory, on its
own cadence) and `assess_turn()` (every completed turn).
`ternguard.turn_decision.decide_turn()` combines L1 and L2 results into the
delivery action; it is decision logic, not a layer. It reads the response
matrix and floor from the L2 policy's `metadata.response_assessment`
(`Layer2Analyzer.response_assessment_policy`); see
[signal-computation.md](signal-computation.md).

L2 and L3 share an injectable `AnthropicBackend` (`ternguard/anthropic_backend.py`)
— the same injectable-backend pattern Layer 1 uses — so both can be
unit-tested with a fake backend instead of a live API key.

## Live chat (real-time entry point)

```
browser (ternguard/chat/templates.py + static/chat.{css,js})
   → ternguard.chat.app.ChatApp                          [HTTP: port 8766]
   → ternguard.chat.session.ChatSessionManager             [one turn at a time]
   → ternguard.guarded_turn_orchestrator.guarded_turn()    [unchanged pipeline]
   → ChatSessionStore (chat_sessions, chat_turns) + SQLiteEventStore (audit_events)
   → ternguard.chat.finalize.finalize_session()            [digest + transcript at end of session; L3 review on request or by setting]
   → ternguard.app (SafetyApp) /sessions, /sessions/{id}    [read-only admin inspection]
```

`guarded_turn()` is the single production entry point for one guarded turn —
the live chat app calls it, so there is exactly one place that decides what
text gets delivered and what goes into the next-turn history. Transcript replay
does not: see below. The chat app adds no safety logic of its own: it owns
session lifecycle (create/send/complete/idle-reap/restart-recovery),
transport, and storage, nothing else. See `ternguard/chat/session.py`'s and
`ternguard/chat/app.py`'s module docstrings for the turn/session state
machine, and `ternguard/app.py`'s `render_sessions`/`render_session_detail`
for how a finished session is shown and reviewed (`/sessions/review`). The session page and the run page mount one
React screen on a view model built by `ternguard/ui/conversation_view.py`; the same address answers
`Accept: application/json` with that view model, which is what the page re-reads while a chat is going on.

## Operator dashboard (frontend)

```
browser → ternguard.app (http.server handler)      [routing, auth, CSRF]
   → store reads → ternguard/ui/<screen>_view.py   [pure builder: JSON view model]
   → ui/page_mount.py: document(mount(screen, view, csrf), shell)
   → web/ React bundle (ternguard/static/operator/operator.js)
        AppShell (ui/shell_view.py data) + SCREENS[screen](view)
```

Every operator page is one React screen. Python builds a JSON view per screen in a pure builder in
`ternguard/ui/` (for example `runs_view.py`, `sessions_view.py`, `conversation_view.py`); the handler
mounts it with `ui/page_mount.py`, and the same address answers `Accept: application/json` with the same
view, which live pages re-read. The page itself is only the document head, the mount, the view and the
shell data (menu, logo, footer from `ui/shell_view.py` and `ui/brand.py`); React draws everything, shell
included. Writes are native form POSTs with the CSRF token and a redirect.

Styles are `ternguard/static/operator.css` on `tokens.css`. The only HTML Python still writes for
operators is the page document and mount (`ui/page_mount.py`) and the brand pictures (`ui/brand.py`); a test
(`tests/test_no_server_html.py`) keeps markup out of the other modules. The chat page
(`ternguard/chat/`) is a separate static page over its own JSON API.

## Moderation API (assessment entry point)

```
client → ternguard.api.server (ModerationApp)              [HTTP: port 8767, bearer key]
   → ternguard.api.service.ModerationService                [validation, policy set, state token]
   → ternguard.assessment.assess_exchange()                 [L1 user + reply, L2 turn + window]
   → ternguard.assessment.project_exchange()                [user / assistant / conversation sides]
```

The API is assessment-only: it never calls `guarded_turn()`, generates nothing,
and returns no PASS/STEER/BLOCK. `POST /v1/moderate` is stateless; L2 memory
travels in a signed token (`ternguard/assessment/token.py`). Optional
managed-state routes keep that memory server-side instead
([lifecycle](managed-state.md)).
Replay uses the same `assess_exchange()` and projection, so both produce comparable assessments.
Within one exchange the L1 user-message check goes first, so a failed check sends nothing else; then the L1 reply
check, the L2 turn read and the L2 window run at the same time, and the window reads the turn assessment only after
its own model call. Exchanges still run one after another,
because each window needs the session context the previous one produced. Managed conversations keep the L2 turn
read before the window, so a failed turn read pauses the conversation before the window is sent.
Contract: [api-contract.md](api-contract.md); running it:
[integration-guide.md](integration-guide.md#start-the-api-and-send-a-first-request).

## Replay pipeline

```
transcript JSON
   → ternguard.replay.engine.run_transcript()   [replays turns through L1/L2/L3]
   → RunReport (+ structured assertion records via ternguard.replay.assertions)
   → ternguard.replay.store.EvaluationStore.save_run()   [SQLite: evaluation_runs, assertion_results]
   → ternguard.app (SafetyApp)                          [HTTP dashboard: Results]
```

`run_transcript()` replays the transcript's *recorded* assistant text; it
generates nothing and does not call `guarded_turn()`. It runs the same layers
and the same `decide_turn()` per turn, so replay measures classification on
fixed replies, while live chat shows the generated ones.

`ternguard.replay` is package code, not test code, so an installed `ternguard`
wheel can run the Get started examples without the `tests/` tree present.
`ternguard.app` calls `run_and_persist()` in `ternguard/replay/service.py`,
which runs the engine and saves the result.

## Package layout

```
ternguard/
  models.py                 Shared dataclasses/enums (ConversationTurn, Layer2Result, ...)
  audit.py                  Append-only JSONL/in-memory event store
  guarded_turn_orchestrator.py  Shared concurrent guarded-turn orchestration
  anthropic_backend.py      Injectable Claude Messages API seam (L2 + L3)
  policy_config.py          Manifest-backed policy repository (all layers)
  sensitivity.py            Calibration profiles + confidence thresholds
  operator_reach.py         Recommended-operator-reach decision policy
  reach_signals.py          Shared live/replay reach-signal derivation
  json_response.py          Defensive structured-response parsing
  runtime_config.py         Dashboard-editable runtime settings (SQLite-backed)
  settings_store.py         Generic scoped SQLite key/value store
  turn_decision.py          decide_turn(): risk + reply handling -> PASS / STEER / BLOCK
  restricted_store.py       Encrypted store for suppressed drafts
  provider_health.py        Provider checks behind tools/check_providers.py and Configuration
  response_judge.py         Scores a delivered reply against the replacement-quality rubric
  reply_verdict.py          Layer 2's assistant-response verdict
  cli.py / __main__.py      The `ternguard` command (start, chat, api, setup, info)
  paths.py                  Data folder and default file locations
  provider_errors.py        Provider failures reduced to a category and a fixed message
  token_usage.py            Per-stage token accounting
  example_transcripts/      The four conversations on the Get started page
  request_diagnostics.py    Per-request attempts, usage and cost estimates
  app.py                    Operator HTTP app (stdlib http.server): routes, handlers, view mounting
  app_features.py           Dashboard routes and menu
  ui/                       Pure JSON view builders per screen, shell data, page mount
  static/                   Committed frontend bundle (operator/), chat page assets, CSS tokens, fonts, brand files

  assessment/                Delivery-free per-exchange core shared by replay and the API
    core.py                   assess_exchange() — L1 + L2 for one exchange
    projection.py              project_exchange() — side severity, categories, completeness
    state.py / token.py        ConversationState and the signed tg1 state token
    record.py / profile.py     Versioned assessment record, execution profile
    verdicts.py                Layer-verdict trace of one exchange

  api/                       Moderation API (POST /v1/moderate, GET /v1/health)
    client.py                 Stdlib client for the v1 API
    service.py                ModerationService — transport-free request handling
    server.py                 ModerationApp — stdlib http.server transport

  managed/                   Optional /v2 managed-state routes (docs/managed-state.md)
    service.py / transport.py  Request handling and HTTP routes
    store.py / checkpoints.py  Encrypted SQLite state, revisions, operation checkpoints

  responder/                 Approved-wording substitution (fixed and slot-filled replies, crisis resources)
  providers/                 Response-model backends and model catalog (not used by the safety classifiers)
  replay/                    Transcript replay (package code)
    engine.py                 run_transcript()
    service.py                 run_and_persist() — callable without HTTP
    report.py                  RunReport and result containers
    assertions.py              expected-block checking, structured records
    expectations.py / answers.py  Validation of a transcript's expected block and turn answers
    policy_selection.py        Policies requested versus executed, recorded per run
    diagnostics.py             Per-call latency, usage and raw output
    readiness.py               What a local replay needs before it can start
    store.py                   EvaluationStore (SQLite: evaluation_runs, assertion_results, evaluation_batches)

  chat/
    session.py               ChatSessionManager — headless turn orchestration
    store.py                  ChatSessionStore (SQLite: chat_sessions, chat_turns)
    generator.py              Draft generators (fail-closed wrapper + Anthropic default)
    finalize.py                End-of-session digest/transcript; the L3 session review as its own step
    templates.py                Chat page HTML shell
    app.py                      ChatApp — live chat HTTP app (stdlib http.server)

  core/
    settings.py              Canonical shared defaults (window size, model id,
                             L2 cadence) — not a config framework,
                             just the one place these are defined
    sqlite.py                Shared SQLite connect()/jsonable() for the two stores

  layer1/
    guard.py                 Layer1Guard + pluggable classifier backends
    policies/                Policy loader
  layer2/
    l2_analyzer.py            Layer2Analyzer (sliding window, session context)
    triggers.py               Deduplicated cadence/warm-up/concern trigger selection (no L1 input)
    policies/
  layer3/
    l3_analyzer.py            Layer3Analyzer (single-session + cross-session)
    history.py                 SessionHistoryProvider protocol
    sqlite_history.py          Indexed reference provider + idle session boundaries
    policies/

  policy_configs/            Bundled policy manifests (JSON) + bodies (Markdown)
                             for all three layers

  reports/
    digest.py                   Session/daily digest builders

  alerts/                     Severity-tiered dispatcher + console default; optional
                             Slack/email reference adapters that send only when
                             explicitly configured and wired into the dispatcher

tools/                        Command-line entry points; all of them in cli-reference.md
  run_app.py                    Launch the operator web app
  run_app_with_api.py           Launch it, starting the moderation API first if needed (make app)
  run_chat.py                    Launch the live chat app
  run_moderation_api.py          Launch the moderation API
  check_providers.py             Provider health checks
  managed_state.py                Offline managed-state maintenance

tests/
  test_*.py                    unittest suite
```

## Library building blocks

The Python classes below are for people working on ternguard itself. Using
them in-process is not a supported way to connect a product; use the
moderation API ([integration guide](integration-guide.md)). The
[examples](../examples/) show each one running.

**Layer 3** works on complete session histories, for scheduled batch runs. It
returns an `AnalysisResult` (risk level, categories, explanation, recommended
action) and never blocks.

```python
from ternguard.layer3 import Layer3Analyzer, SessionHistory, SqliteSessionHistoryProvider

analyzer = Layer3Analyzer(api_key="...")
result = await analyzer.analyze_session(user_id, session_id, turns)          # one session
result = await analyzer.analyze_user(user_id, sessions=[                      # across sessions
    SessionHistory("s1", [...], "2026-05-01T09:00:00Z"),
    SessionHistory("s2", [...], "2026-05-08T09:00:00Z"),
])

history = SqliteSessionHistoryProvider("./data/safety.sqlite3", close_after=30 * 60)
sessions = await history.get_user_sessions(user_id, limit=3)
```

`SessionHistoryProvider` is the adapter boundary; the SQLite provider is a
reference implementation with atomic appends, pagination and idle-timeout
session closing. Supply your own store for your authorization and retention
rules.

**Alerts.** `AlertDispatcher` routes by severity. By default every level from
MEDIUM up goes to the console and LOW is suppressed. Slack and SMTP reference
adapters in `ternguard/alerts/` send only when you supply credentials and
register them:

```python
from ternguard.alerts import AlertDispatcher, AlertRouting

dispatcher = AlertDispatcher(
    routing=AlertRouting(critical=["slack", "email"], high=["slack"]),
    backends={"slack": my_slack_fn, "email": my_email_fn},
)
```

**Audit events.** Every user message, reply and layer decision is written in
order to an event store: `JSONLEventStore` (one append-only file per session),
`SQLiteEventStore` (indexed and paginated; required by the live chat app) or
`InMemoryEventStore` (tests). `store.query(session_id=..., user_id=...,
layer="L1", limit=..., offset=...)` reads them back.

**Before using these in production**, add what they leave out: retries, a
dead-letter queue, delivery confirmation and acknowledgement for alerts;
encryption at rest, tamper evidence, retention and backup for the event store
(only the live chat server purges its own, see [Storage](#storage));
an input-length limit before Layer 1; and on-call and incident procedures. An
unparseable Layer 1 answer fails closed (category `unparseable`; the API
answers 502 `l1_parse_failure`), so treat it as an availability failure.

## Configuration precedence

Documented in full in `ternguard/core/settings.py`'s module docstring.
Summary: explicit call-time argument → runtime config in the settings
database (what the operator app's Configuration page edits) → per-policy
`metadata.sensitivity` on the policy manifest (sensitivity only) → the
built-in defaults in `core/settings.py`. Environment variables
(`TERNGUARD_POLICY_DIR`, `TERNGUARD_EVALUATION_STORE`,
`TERNGUARD_SETTINGS_STORE`, API keys) select *where* things live or
authenticate — they sit outside this chain. Full list:
[run-guide.md → API keys](run-guide.md#api-keys).

## Storage

Five independent SQLite-backed stores, sharing connection handling via
`ternguard/core/sqlite.py`, and by default the same database file
(`reports/evaluations.sqlite3`):

| Store | Schema | Purpose |
|---|---|---|
| `ternguard.replay.store.EvaluationStore` | `evaluation_runs`, `assertion_results`, `evaluation_batches` | Run history for replayed conversations |
| `ternguard.settings_store.SettingsStore` | `application_settings` | Runtime/dashboard settings |
| `ternguard.audit.SQLiteEventStore` | `audit_events` | Indexed, paginated runtime audit trail |
| `ternguard.layer3.SqliteSessionHistoryProvider` | `layer3_sessions` | Longitudinal L3 session history |
| `ternguard.chat.ChatSessionStore` | `chat_sessions`, `chat_turns` | Live chat session lifecycle + per-turn safety-decision index |

For small deployments, `ternguard.audit.JSONLEventStore` remains available and
writes one append-only line per L1/L2/L3/user/LLM event — except the live
chat app, which requires `SQLiteEventStore` (the admin process reads the same
trail concurrently; `JSONLEventStore` is single-process only).

The optional managed moderation state (`ternguard/managed/store.py`) uses its
own encrypted SQLite file (`database_path` in `TERNGUARD_MANAGED_CONFIG`), not
the shared file above.

`ChatSessionStore` indexes and denormalizes; it does not duplicate message
text. The delivered conversation lives in `audit_events` (canonical) and,
once a session is finalized, in `chat_sessions.transcript_json`.

**Retention.** The live chat server (`ternguard chat`) runs a retention sweep
about once a minute. It deletes each finished chat older than
`CHAT_RETENTION_DAYS` from `chat_sessions` and `chat_turns` together with its
`audit_events` rows, and suppressed drafts older than
`RESTRICTED_RETENTION_DAYS`. Deleted rows are overwritten in the file. The
sweep runs in that process only: while the chat server is stopped, nothing is
deleted. Both limits are read when the chat server starts. Backups and copies
of the database are outside the sweep.
