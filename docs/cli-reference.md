# Command-line reference

The `ternguard` command starts the dashboard, the live chat app and the
moderation API, and the scripts in `tools/` cover provider checks, key setup and
state maintenance. `make help` lists the Makefile shortcuts. Every command
prints its full flag list with `--help`.

For a source checkout, run the commands from the repository root with `.venv`
active (or call `.venv/bin/python`). Provider keys are described in the
[run guide](run-guide.md).

**Keys and cost.** Layer 1 needs `OPENROUTER_API_KEY` or `TOGETHER_API_KEY`;
Layers 2 and 3 need `ANTHROPIC_API_KEY`. Running an example conversation, a live
chat or a moderation request makes paid provider calls.

## The `ternguard` command

| Command | What it does |
|---|---|
| `ternguard start` | Run the operator dashboard and open it in your browser |
| `ternguard chat` | Run the live chat server |
| `ternguard api` | Run the `/v1/moderate` moderation API |
| `ternguard setup` | Save your OpenRouter and Anthropic API keys |
| `ternguard info` | Show the version, data folder and which keys are set |

`python -m ternguard COMMAND` is the same command.

`ternguard api` first fills any blank `TERNGUARD_STATE_KEY`, `TERNGUARD_API_KEYS`,
`TERNGUARD_DIAGNOSTIC_API_KEYS` and `TERNGUARD_API_KEY` in the keys file that
`ternguard info` shows, without printing them; provider keys are never generated.
When you supply server keys through the environment, set the client variable
`TERNGUARD_API_KEY` there too. ternguard keeps those server keys out of the file.

The standalone `ternguard-api` requires preconfigured keys.
`OPENROUTER_BASE_URL` (default `https://openrouter.ai/api/v1`) and the Anthropic
SDK's `ANTHROPIC_BASE_URL` send provider calls to a proxy or a local stand-in.

```bash
ternguard start --port 8765 --no-browser
ternguard chat --policy ternguard_l1_hs
ternguard api --host 127.0.0.1 --port 8767
```

| Flag | Applies to | Effect |
|---|---|---|
| `--host HOST`, `--port PORT` | `start`, `chat`, `api` | Address to listen on |
| `--store FILE` | `start`, `chat` | SQLite data file (default location: [run guide](run-guide.md#dashboard-storage-and-docker)) |
| `--settings-store FILE` | `start` | Database for dashboard settings; defaults to `--store` |
| `--legacy-config FILE` | `start` | Legacy JSON runtime config, migrated once when settings are empty |
| `--events FILE` | `start`, `chat` | Audit event store; defaults to `--store` |
| `--transcripts DIR` | `start` | Folder the Get started examples are read from |
| `--allow-unauthenticated` | `start` | Allow a non-loopback `--host` without `TERNGUARD_APP_USERNAME` and `TERNGUARD_APP_PASSWORD` |
| `--allowed-host NAME` | `start`, `chat` | Another host name the server answers to, such as a proxy's; same as `TERNGUARD_ALLOWED_HOSTS` |
| `--no-browser` | `start` | Do not open the dashboard in a browser |
| `--policy NAME` | `chat` | Layer 1 policy for the chat |
| `--target-provider NAME`, `--model MODEL` | `chat` | Provider and model that write the assistant's replies |
| `--idle-timeout-minutes N`, `--retention-days N` | `chat` | Override the Configuration page values for this process |
| `--allowed-origin ORIGIN` | `chat` | Origin allowed to call the chat server |
| `--debug` | `chat` | Debug output |

## Scripts in `tools/`

| Script | Purpose | Read |
|---|---|---|
| `run_app.py`, `run_app_with_api.py`, `run_chat.py`, `check_providers.py` | Start the dashboard or chat app; check provider keys | [run-guide.md](run-guide.md) |
| `run_moderation_api.py`, `ensure_api_keys.py`, `check_moderation_api.py` | Start the moderation API, fill its local keys, send a test exchange | [integration-guide.md](integration-guide.md#start-the-api-and-send-a-first-request) |
| `managed_state.py` | Offline maintenance of managed conversation state | [managed-state.md](managed-state.md) |
| `backfill_policy_created_at.py` | Backfill policy creation dates from Git history | `--help` |
| `pypi_readme.py`, `smoke_installed.py` | Build the PyPI readme; smoke-test a built wheel or sdist | [CONTRIBUTING.md](../CONTRIBUTING.md#ci-checks) |

`check_providers.py` makes one minimal request per provider (OpenRouter, Together
AI, Anthropic, OpenAI, Google Gemini and xAI). `--config-only` reports
configuration without any request, `--provider NAME` limits the check, `--json`
prints JSON and `--save` stores the result in the settings database.

## Live demo chatbot

`examples/study_chatbot.py` is a terminal chatbot that runs all three layers
around an OpenAI model. It needs the `demo` extra
(`make install INSTALL_EXTRAS=openrouter,demo`) and `OPENAI_API_KEY`,
`OPENROUTER_API_KEY` and `ANTHROPIC_API_KEY`. Export those variables in the shell before starting the terminal demo.

```bash
python examples/study_chatbot.py
python examples/study_chatbot.py --policy ternguard_l1_hs
python examples/study_chatbot.py --l2-window-size 10 --l2-turn-cadence 1
```

| Flag | Effect |
|---|---|
| `--policy` | `ternguard_l1_k8` (default), `ternguard_l1_hs` or `ternguard_l1` |
| `--l2-turn-cadence N`, `--l2-window-size N` | Layer 2 cadence and window |
| `--config FILE` | YAML or JSON file whose `layer2` values set the defaults; environment variables and flags override it |

When the session ends it prints a Layer 1 report, a Layer 2 report, the Layer 3
post-session report, a cross-session report when this user has earlier
sessions, and a session digest. The audit log goes to
`logs/audit-<session_id>.jsonl` and session history to
`logs/session-history.sqlite3`.

The browser-based chat app is a separate process; see the
[run guide](run-guide.md#start-live-chat-app).

## Output locations

| Path | Written by |
|---|---|
| `logs/audit-<session_id>.jsonl`, `logs/session-history.sqlite3` | `study_chatbot.py` |
