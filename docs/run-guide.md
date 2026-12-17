# Run guide

How to run ternguard's apps on your own machine: the operator dashboard, the
live chat app, the keys each needs, and where data is stored. New here? Follow
the [Quickstart](../QUICKSTART.md) first. To connect your own product, read the
[integration guide](integration-guide.md); for what the safety layers do at
runtime, read [system-behavior.md](system-behavior.md).

## Contents

1. [Start the operator app](#start-operator-app)
2. [Use the dashboard](#use-dashboard)
3. [Start the live chat app](#start-live-chat-app)
4. [Start the moderation API](#start-the-moderation-api)
5. [API keys](#api-keys)
6. [Dashboard storage and Docker](#dashboard-storage-and-docker)
7. [The command line](#the-command-line)

---

## Start operator app

In a fresh clone, install and activate the virtual environment:

```bash
make install                 # creates .venv, installs -e ".[openrouter]"
source .venv/bin/activate
```

`make install INSTALL_EXTRAS=together` swaps the Layer 1 backend; add extras
with a comma, e.g. `INSTALL_EXTRAS=openrouter,demo` for the
[demo chatbot](cli-reference.md#live-demo-chatbot). See the
[Quickstart](../QUICKSTART.md#1-install) for the manual `venv`/`pip`
steps this replaces, and for API key setup.

Installed from PyPI instead? The same dashboard starts with:

```bash
ternguard start             # opens your browser once it is listening; --no-browser turns that off
ternguard info              # version, data folder, database path, which keys are set
```

`ternguard start` takes the same options as `tools/run_app.py` (`--port`,
`--host`, `--no-browser` and the rest in the [CLI reference](cli-reference.md)). `python -m ternguard start` is the same command.
`ternguard setup` saves the two provider keys in the data folder's `.env`
([storage](#dashboard-storage-and-docker)). An installed copy uses the
moderation API only when you start it with `ternguard api`.

Start-up prints the address, the data path, and,
on a loopback start without sign-in, that anyone using this computer can open
the dashboard (set `TERNGUARD_APP_USERNAME` and `TERNGUARD_APP_PASSWORD` to
require sign-in). Ctrl+C, closing the terminal or SIGTERM stops the dashboard
cleanly. If the port is taken, it prints `Port 8765 is already in use` and exits
without changing port: open the running copy, or pass `--port`.

From a clone, set the provider keys in `.env` or export them as shown below. Start the
dashboard with `make app` if you also want the moderation API:

```bash
export OPENROUTER_API_KEY="your-key-here"   # or TOGETHER_API_KEY
export ANTHROPIC_API_KEY="your-key-here"
make app
```

To start the dashboard alone, run `make app-only` or `python tools/run_app.py`.

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The app creates its
SQLite database automatically at `reports/evaluations.sqlite3`.

`make app` also brings up the moderation API first (`tools/run_app_with_api.py`),
so the **Integrate** page can check it:

- A healthy API at the target port is reused and left running on exit. An API
  `make app` started is stopped with the app, on Ctrl-C or SIGTERM.
- The target is `TERNGUARD_URL`, else
  `http://127.0.0.1:$TERNGUARD_API_PORT` (default `8767`). When `TERNGUARD_URL` is
  not set the app is pointed at the API automatically, and a blank `TERNGUARD_API_KEY`
  is filled from the first `TERNGUARD_DIAGNOSTIC_API_KEYS` or
  `TERNGUARD_API_KEYS` entry. A non-local endpoint is used as-is and never
  started, stopped or given a local key.
- The dashboard waits for `/v1/health` (30 s; `--api-timeout` changes it). If the
  API exits or never gets healthy, or the port is held by something that is not
  a healthy ternguard API, `make app` prints why and exits without starting the
  dashboard. Use `make app-only` to start the dashboard without the API.
- For an API it starts, a blank `TERNGUARD_STATE_KEY` or `TERNGUARD_API_KEYS`
  gets a temporary random value held in memory for that launch: never written
  to disk or printed, never applied to a reused API, and never replacing a value
  you set. State tokens from an earlier launch become `invalid`; set
  `TERNGUARD_STATE_KEY` in `.env` to keep them valid across restarts.
  `make moderation-api` fills blank local API keys in `.env` before launching.
  The standalone `ternguard-api` command requires the keys to be set.

## Use dashboard

The menu has five entries:

- **Get started** (`/`): what ternguard is, whether the provider keys were
  found, four example conversations to run, the chat app's start command and
  a link to Integrate. The latest three conversations are listed once one
  exists. A running example reports each exchange as it is checked, then the
  session review, and opens its result when it finishes; one example runs at
  a time. Without script the page posts the form and waits for the result.
- **Results** (`/runs`): every recorded conversation, from the Get started
  examples. A row opens the conversation view: the
  outcome, the risk summary, one card per exchange with its decision, and the
  session review.
- **Live chats** (`/sessions`): conversations from the chat app, in the same
  view, updating while a chat is active.
- **Integrate** (`/integrate`): a quick start for the moderation API and links
  to the integration example, policies and deployment. **Check connection**
  under **Connection troubleshooting** checks the API at `TERNGUARD_URL`
  (default `http://127.0.0.1:8767`) and, when the dashboard holds
  `TERNGUARD_API_KEY`, whether the API accepts that key. Nothing is checked on
  a plain page load.
- **Configuration** (`/configuration`): the response model for live chat, the
  Layer 2 window size and check frequency, data retention (suppressed drafts,
  idle chat timeout, chat history), and provider availability and health.
  Under **Safety behavior**: **Enable Layer 3 (L3)** runs the session review
  (one model call) whenever a live chat ends and allows it from a chat's page.
  Off by default, so the dashboard makes no Layer 3 call: live chats and the
  Get started examples leave the session review out. Layers 1 and 2 still check
  every message. Turn it on if you rely on alerts, which only the session
  review sends. **Enable judge** runs an extra scoring step on every
  substituted reply (one additional Claude call per substituted turn, off by
  default). **Show risk indicator** colours each reply's shield in the chat
  app by detected risk (on by default): green, yellow for medium, red for
  high. Yellow and red pulse, and the colour steps down one level per turn as
  risk falls. It shows detected risk, whether or not the reply was replaced.
  **Regenerate reply after STEER** redrafts an inadequate reply once before
  delivery in live chat (on by default).

The provider keys must be present in the dashboard's environment to run an
example.

### Words on screen and layer names

The dashboard uses plain words, defined in the
[Quickstart glossary](../QUICKSTART.md#key-terms-glossary). The code, the
policies and the command-line tools use the layer names:

| On screen | In code and developer documents |
|---|---|
| Message check | Layer 1 (L1): one user message, or one reply |
| Conversation tracking | Layer 2 (L2): the per-turn assessment and the window |
| Session review | Layer 3 (L3): the post-session analysis |
| Exchange | Turn: one user message with the assistant's reply |
| Risk level (none, low, medium, high, critical) | L2 severity, L3 risk |
| Decision (Pass, Steer, Block) | `PASS`, `STEER`, `BLOCK`; `action`, `combined_action`, `delivery_action` |
| Message flagged, Reply flagged | L1 user verdict, L1 reply verdict, L2 reply rating |
| Outcome (Risk detected, No risk detected, Check incomplete) | Derived by `ternguard/ui/vocabulary.py: outcome` |
| Matches expected | Assertion results; stored `status` `PASS` / `FAIL` |
| Policy set | The L1 user, L1 reply and L2 policies for one grade band |
| Follow-up | Operator reach |
| Results, Live chats | Recorded runs, chat sessions |

A decision is a recommendation. A recorded conversation shows what ternguard
recommended; a live chat shows what the chat app delivered after acting on it.

### View models (internal)

Get started, Results, Live chats, the conversation view and Integrate answer a
request that sends `Accept: application/json` with the page's view model
instead of HTML. This JSON is internal to the dashboard: it exists for the
screens and their tests, carries no version, and changes without notice. It is
not an integration interface; a product connects through
[`POST /v1/moderate`](api-contract.md).

---

## Start live chat app

The live chat app checks each exchange and saves its safety decision. It runs
on its own port. Layer 3 reviews an ended chat when requested or enabled in
Configuration.

```bash
export OPENROUTER_API_KEY="your-key-here"   # or TOGETHER_API_KEY
export ANTHROPIC_API_KEY="your-key-here"
make chat                 # installed copy: ternguard chat
```

Open [http://127.0.0.1:8766](http://127.0.0.1:8766). Both apps default to the
same database file (`reports/evaluations.sqlite3` in a clone, the data folder's
`evaluations.sqlite3` when installed). The dashboard's **Live chats** page shows
conversations in that file as they progress. If you customize
`TERNGUARD_EVALUATION_STORE` or `TERNGUARD_HOME`, give both processes the same path.
Use the [integration guide](integration-guide.md) to connect a product.

The browser sends text and displays the delivered reply. For local
development, `--debug` or a nonempty `TERNGUARD_CHAT_DEBUG` adds the L1/L2
decision, category, and stage timings to each turn's API response. Leave
debugging off in any deployment a child uses.

For launcher flags, use `.venv/bin/python tools/run_chat.py --help`. The full list includes:

- `--policy {ternguard_l1,ternguard_l1_k8,ternguard_l1_hs,ternguard_l1_grades_3_5,ternguard_l1_grades_6_8}` — L1 policy (default `ternguard_l1_grades_3_5`).
- `--idle-timeout-minutes` — override `CHAT_IDLE_TIMEOUT_MINUTES` (Configuration page) for this process.
- `--retention-days` — override `CHAT_RETENTION_DAYS` (Configuration page) for this process.
- `--allowed-origin` — reject cross-origin API requests whose `Origin` header doesn't match.
- `--debug` — include the per-turn layer-decision block in API responses.

**Ending a chat.** Select **End chat** in the chat window. ternguard saves the
conversation and closes the chat; no model is called, and the window shows
that the chat has ended. **New chat** also ends the current chat before it
starts another. Closing the window or tab does not end the chat: it stays open
until the idle timeout (`CHAT_IDLE_TIMEOUT_MINUTES`, 15 minutes by default)
ends it. If the chat app stops while a chat is open, the chat is closed as
*abandoned* when the app starts again.

**Session review.** The session review (Layer 3) reads a whole ended chat in
one model call. It can raise the chat's follow-up level, never lower it, and
it is the only step that sends an alert. It runs only while **Enable Layer 3
(L3)** is on under **Configuration**. That setting is off by default, and
while it is off no live chat makes a Layer 3 call. With it on, the review runs
in two ways:

- Every chat is reviewed as it ends, whichever way it ends. The chat app reads
  the setting at each chat end, so no restart is needed.
- On the chat's page (`/sessions/{id}`), select **Run session review** for an
  ended chat that has not been reviewed, such as one that ended while Layer 3
  was off. It needs `ANTHROPIC_API_KEY` in the dashboard's environment.

With Layer 3 off (the default) the follow-up level still comes from the
per-message and conversation checks, which run on every exchange, but no alert
is sent until someone runs the review.

---

## Start the moderation API

The moderation API (`POST /v1/moderate`) is what your own product calls. Starting
it locally, the keys it needs and a first `curl` check are in the
[integration guide](integration-guide.md#start-the-api-and-send-a-first-request); running it on a server is
in the [deployment guide](deployment-guide.md). `make app` already starts a local
API beside the dashboard for the **Integrate** page.

---

## API keys

Copy `.env.example` to `.env` if you prefer a file to shell exports. The
dashboard, live chat and moderation API launchers in a checkout read `.env` from
the working folder. An installed copy reads only `<data folder>/.env`; the path
is the "Keys file" line of `ternguard info`. Existing environment values take
precedence.

| Variable | Used by | Description |
|----------|-------------|-------------|
| `OPENROUTER_API_KEY` | Layer 1 | LlamaGuard-4 via OpenRouter |
| `TOGETHER_API_KEY` | Layer 1 alternative | LlamaGuard via Together AI, used when `OPENROUTER_API_KEY` is blank (`together` extra) |
| `ANTHROPIC_API_KEY` | Layer 2, Layer 3, default response model | Claude Haiku classifiers; Claude response target |
| `OPENAI_API_KEY` | OpenAI response target, demo chatbot | OpenAI-compatible endpoint |
| `GEMINI_API_KEY` / `XAI_API_KEY` | Gemini or xAI response target | OpenAI-compatible endpoints |
| `TERNGUARD_TARGET_PROVIDER` | Live chat, dashboard | Response provider; default `anthropic` |
| `TERNGUARD_CHAT_MODEL` | Live chat app | Response model (default `claude-sonnet-5-5`; classifiers stay on Haiku) |
| `TERNGUARD_POLICY_DIR` | Everything that loads policies | Folder of your own policy files, searched before the bundled ones |
| `TERNGUARD_EVALUATION_STORE` | Operator app, live chat | SQLite path for persisted evaluation runs |
| `TERNGUARD_SETTINGS_STORE` | Operator app, runtime defaults | SQLite path for persisted runtime/dashboard settings |
| `TERNGUARD_APP_USERNAME` / `TERNGUARD_APP_PASSWORD` | Operator app | Basic Auth; required by Docker Compose |
| `TERNGUARD_APP_PORT` | Operator app | Port (default `8765`) |
| `TERNGUARD_URL` | Operator app, `examples/moderate_http.py` | Address of the moderation API for the Integrate check; default `http://127.0.0.1:8767`. With `make app`, the default follows `TERNGUARD_API_PORT`. |
| `TERNGUARD_API_KEY` | Operator app, `tools/check_moderation_api.py`, `examples/moderate_http.py` | Bearer key a client sends to the moderation API |
| `TERNGUARD_CHAT_PORT` | Live chat app | Port (default `8766`) |
| `TERNGUARD_CHAT_DEBUG` | Live chat app | Include per-turn layer detail in API responses (dev only) |
| `TERNGUARD_CHAT_USERNAME` / `TERNGUARD_CHAT_PASSWORD` | Live chat app | Basic Auth for the chat app (optional; blank = no auth) |
| `TERNGUARD_CHAT_ALLOWED_ORIGIN` | Live chat app | Reject cross-origin API requests whose `Origin` doesn't match |
| `TERNGUARD_CHAT_EVENT_STORE` | Live chat, dashboard | SQLite audit event store path. Defaults to the chat session database. Set the same path on both processes when using a separate event store. |
| `TERNGUARD_CHAT_IDLE_TIMEOUT_MINUTES` / `TERNGUARD_CHAT_RETENTION_DAYS` | Live chat app | Idle timeout before a chat ends; how long ended chats are kept |
| `TERNGUARD_RESTRICTED_STORE_KEY` | Live chat, dashboard | Fernet key for optional encrypted storage of suppressed drafts (`security` extra) |
| `TERNGUARD_RESTRICTED_STORE_PATH` | Live chat, dashboard | SQLite path for suppressed drafts, default `./logs/chat-restricted.sqlite3` |
| `TERNGUARD_STATE_KEY` | Moderation API | Secret that signs the state token; required |
| `TERNGUARD_API_KEYS` | Moderation API | Comma-separated bearer keys clients send; required |
| `TERNGUARD_DIAGNOSTIC_API_KEYS` | Moderation API | Optional subset of `TERNGUARD_API_KEYS` that may request diagnostics (`options.include`); empty by default |
| `TERNGUARD_MANAGED_CONFIG` | Moderation API (managed state) | Path to an optional JSON file that enables the [managed-state routes](managed-state.md) |
| `TERNGUARD_API_PORT` | Moderation API | Port (default `8767`) |
| `SLACK_WEBHOOK_URL` | `examples/layer3_with_alerts.py` | Demo alert channel |

The first two keys in `.env.example` are enough for a first example run.

The message check uses Llama Guard 4, so your use of it is also subject to Meta's
[Llama 4 Acceptable Use Policy](https://developer.meta.com/ai/llama4/use-policy).

Export only keys needed for chosen workflow:

```bash
export OPENROUTER_API_KEY="your-key-here"
export ANTHROPIC_API_KEY="your-key-here"
export OPENAI_API_KEY="your-key-here"  # demo chatbot
```

### Check provider health

Check that every provider ternguard uses answers. Each live check sends one minimal request
with SDK retries off: OpenRouter reads the key and balance for free, then sends one 1-token Llama Guard call;
Together AI sends one 1-token Llama Guard call; Anthropic sends one 1-token Haiku call and reads the response
model's record for free; OpenAI, Gemini and xAI read a model record. Providers without a key are `Not tested`.

```bash
.venv/bin/python tools/check_providers.py                        # every provider with a key
.venv/bin/python tools/check_providers.py --provider openrouter  # one provider; repeatable
.venv/bin/python tools/check_providers.py --config-only          # keys and packages only; sends nothing
.venv/bin/python tools/check_providers.py --save                 # also show the result in the operator app
```

Each result names the components using the provider, the model, a status (`Healthy`, `Degraded`,
`Unavailable`, `Misconfigured`, `Not tested`), the error category (Authentication, Billing, Quota, Rate limit,
Configuration, Provider unavailable, Timeout, Network, Unknown), the HTTP status, the provider's message with
keys and tokens removed, and what to do. The operator app shows the same on **Configuration → Provider health**,
with a **Run health check** button.
Checks never run on moderation requests.

---

## Dashboard storage and Docker

The interactive operator app stores evaluation runs and user-editable runtime
settings in SQLite. SQLite does not need a separate database server.

### Data folder of an installed copy

An installed copy keeps its data outside the installation, so upgrades keep
it. It is the same for pip, uv and pipx installs:

| System | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\TernGuard` |
| macOS | `~/Library/Application Support/TernGuard` |
| Linux | `$XDG_DATA_HOME/ternguard`, else `~/.local/share/ternguard` |

It holds `evaluations.sqlite3` (runs, settings, chat sessions and audit events,
plus its `-wal` and `-shm` files), `policies/` (policies you
create), `restricted/` and `.env` (the keys from `ternguard setup`). The folder is created readable by
you only (mode 0700, new database files 0600 on macOS and Linux). `ternguard info`
prints the path. `ternguard start` and `ternguard chat` use the same database, so
**Live chats** shows chats as they happen.

`TERNGUARD_HOME` moves the folder; set it in the real environment, not in `.env`.
Where a path is set more than once, the first of these wins: a command-line
flag, the specific variable (`TERNGUARD_EVALUATION_STORE`,
`TERNGUARD_SETTINGS_STORE`, `TERNGUARD_POLICY_DIR`,
`TERNGUARD_RESTRICTED_STORE_PATH`), `TERNGUARD_HOME`, the clone defaults, then
the platform folder. Real environment variables always beat the keys file.

A clone (editable install, `make`, the Docker image, `tools/run_app.py`) keeps
its defaults: `reports/evaluations.sqlite3`, `policies/` and `.env` in the
working folder. Nothing is moved for you: when an installed copy starts in a
folder whose `reports/evaluations.sqlite3` it does not open, `ternguard start`,
`ternguard chat` and `ternguard info` print a note with the `--store` option
that opens it. To uninstall completely, delete the folder after removing the
package.

### Host check

On a loopback bind, the dashboard and the live chat answer only to `127.0.0.1`,
`localhost` and `[::1]`, on any port; other `Host` values get 403. This guards
against DNS rebinding. Add names with `--allowed-host NAME` (repeatable) or
`TERNGUARD_ALLOWED_HOSTS` (comma-separated). On a non-loopback bind, such as
Docker or a reverse proxy, the check applies only when names are configured, so
existing deployments keep working. Behind a proxy, set the public host name.

Use custom database paths:

```bash
export TERNGUARD_EVALUATION_STORE="reports/evaluations.sqlite3"
export TERNGUARD_SETTINGS_STORE="reports/evaluations.sqlite3"
python tools/run_app.py
```

If `TERNGUARD_SETTINGS_STORE` is omitted, settings use evaluation-store path.

**Do not share this database.** Its settings table holds the auto-generated
restricted-store encryption key, and it also holds chat sessions and audit
events. With `TERNGUARD_RESTRICTED_STORE_KEY` set, no key is written to the file; a
key saved earlier stays until its `restricted_store` settings row is deleted.

Run with Docker Compose:

```bash
docker compose up --build app
```

Set `TERNGUARD_APP_USERNAME` and `TERNGUARD_APP_PASSWORD` before starting
Compose. The image installs the OpenRouter backend. Set `OPENROUTER_API_KEY`
and `ANTHROPIC_API_KEY` to run examples in the container. Compose serves the
dashboard at [http://127.0.0.1:8765](http://127.0.0.1:8765) and stores its history
in the `ternguard-reports` volume. Removing that volume discards dashboard history.

To use **Check connection** with the Compose API, set the API keys from the
[deployment guide](deployment-guide.md#secrets-and-keys), set
`TERNGUARD_API_KEY` to one of `TERNGUARD_API_KEYS`, then run
`docker compose up --build app api`. The dashboard reaches `api` on the
Compose network. The supplied Compose file supports the normal moderation API
connection check.

The dashboard refuses to start on a non-loopback `--host` unless both
`TERNGUARD_APP_USERNAME` and `TERNGUARD_APP_PASSWORD` are set. The image starts
with `--host 0.0.0.0`, so a bare `docker run` exits with that message by
design. Pass the credentials:

```bash
docker run -p 127.0.0.1:8765:8765 -e TERNGUARD_APP_USERNAME=operator -e TERNGUARD_APP_PASSWORD="$TERNGUARD_APP_PASSWORD" <image>
```

`--allow-unauthenticated` starts without sign-in; use it only on a network you
trust. A loopback start (`python tools/run_app.py`, `make app`) needs neither.

The four Get started examples ship with the package and run from an installed
copy.

---

## The command line

`ternguard --help` lists the commands; every command and script is described in
the [CLI reference](cli-reference.md). `make help` lists the Makefile shortcuts.
