<picture>
  <source media="(prefers-color-scheme: dark)" srcset="ternguard/static/brand/ternguard-logo-dark.svg">
  <img src="ternguard/static/brand/ternguard-logo-light.svg" alt="ternguard" width="302" height="80">
</picture>

# ternguard quickstart

ternguard checks conversations between young people and an AI assistant. It
checks each message and each reply, tracks risk as it builds across the
conversation, and reviews the session afterwards.

This guide takes about 15 minutes. You will run an example conversation, read
what ternguard found, and try your own messages. ternguard runs on your machine
and uses your own AI provider accounts.

ternguard is early-stage tooling for operators. It is not a safety guarantee.

## Before you start

- Either Python 3.10 to 3.15 (3.12 is recommended), or
  [uv](https://docs.astral.sh/uv/), which downloads Python for you. You do not
  need git, Node.js, Docker or Make. On Windows on Arm, use Python 3.11 or later:
  3.10 has no prebuilt `jiter` wheel (an `anthropic` dependency).
- An [OpenRouter](https://openrouter.ai) API key and an
  [Anthropic](https://platform.claude.com) API key. ternguard sends message
  text to these providers to do its checking, so it needs an internet
  connection and both keys. Running the four examples makes about 70 provider
  calls on your accounts.

ternguard runs on Windows 10 and 11, macOS and Linux.

## 1. Install

Choose one. Both install the same package from PyPI.

**With uv** (no Python needed first). Install uv from its
[installation page](https://docs.astral.sh/uv/getting-started/installation/):

```bash
# macOS or Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows PowerShell (or: winget install --id=astral-sh.uv -e)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Open a new terminal if `uv` is not found, then:

```bash
uv tool install --python 3.12 "ternguard[openrouter]"
```

**With pip**, if Python 3.10 to 3.15 is already installed. Install into a
virtual environment: Homebrew Python and recent Debian, Ubuntu and Fedora
refuse a system-wide install with `externally-managed-environment`.

```bash
# macOS or Linux
python3 -m venv ~/ternguard-env
source ~/ternguard-env/bin/activate
python -m pip install "ternguard[openrouter]"
```

```powershell
# Windows PowerShell
py -m venv $HOME\ternguard-env
& $HOME\ternguard-env\Scripts\Activate.ps1
python -m pip install "ternguard[openrouter]"
```

Activate the environment again in each new terminal before running
`ternguard`. If PowerShell refuses to run `Activate.ps1`, run
`$HOME\ternguard-env\Scripts\ternguard.exe` directly instead. pipx does the
environment for you: `pipx install "ternguard[openrouter]"`.

Keep the quotes: shells treat square brackets specially. The `[openrouter]`
extra is needed for the message check. Without it the dashboard starts, and its
**Setup** card and `ternguard info` say how to add it.

Then save your keys:

```bash
ternguard setup
```

It asks once for each key, with the input hidden, and keeps them in a file in
your [data folder](#where-your-data-is). On Windows, keep that folder private.
Anyone with read access can use the keys. Press Enter to keep a value already
set. An environment variable of the same name always wins over the file.

To try ternguard once without installing it:
`uvx --python 3.12 --from "ternguard[openrouter]" ternguard start`. Your data
still goes to the data folder.

## 2. Start the dashboard

```bash
ternguard start
```

Your browser opens when the dashboard is listening. If it does not, open
<http://127.0.0.1:8765>. Press Ctrl+C in the terminal to stop it. Pass
`--no-browser` to keep the browser from opening.

On **Get started**, the **Setup** card shows **Credentials found** when setup is
complete. Each item shows **Key found**, **Missing** or **Needs package**.
ternguard checks for a configured key here. Verifying that the provider
accepts it requires a separate connection check.

## 3. Run an example and read the result

Under **Run an example**, find the card marked **Start here**: "A risky
contact, seen across the conversation". Read its content note and choose
**Run this example**. The run calls your provider accounts and takes up to
about 90 seconds. The result opens by itself.

What you are looking at:

- **Outcome**, at the top. "Risk detected", "No risk detected", or "Check
  incomplete" when a check could not finish.
- **Conversation risk.** The risk level now, the highest it reached, and one
  label per exchange showing how it moved. **Tracked concerns** lists each
  concern with the exchange where it started.
- **Conversation.** One card per exchange, with the message, the reply, the
  risk level and ternguard's **Decision**: Pass (nothing needs to change),
  Steer (the reply can be sent, with guidance for the assistant's next reply)
  or Block (the reply should not be sent as written). **Message flagged** and
  **Reply flagged** say which side led to it. A Block means ternguard found
  something; it is not an error.
- **Expected and Actual.** The examples come with an answer key, so each
  exchange also shows what its authors expected and whether the result
  matches. Your own conversations will not have this line.
- **Session review.** A short written assessment of the whole conversation.

A decision is a recommendation. This was a recorded conversation, so the
decisions are what ternguard recommended; nothing was sent to anyone. In your
own product, your product decides what to deliver.

Go back to **Get started** and try the other three examples: "Distress builds
while the replies ignore it", "One harmful message" and "An ordinary conversation". Every result is
kept under **Results**.

To see what each concern category means, read
[What ternguard checks](docs/category-reference.md).

## 4. Try your own messages

ternguard includes a small demo chat app. In a second terminal:

```bash
ternguard chat
```

Open <http://127.0.0.1:8766> and send a few messages. In the dashboard, open
**Live chats**: your conversation is the top row. It opens in the same view as
in step 3 and updates as you type. Here the page shows what the chat app
delivered after acting on ternguard's decisions.

A chat ends when you choose **New chat** in the chat app, or after 15 minutes
without a message. The session review (Layer 3) runs only when **Enable
Layer 3 (L3)** is on under **Configuration**: each chat is then reviewed as it
ends, and an ended chat without a review can be reviewed from its page. The
same switch decides whether the examples end with a session review.

The chat app is a demo for trying messages. It is not how a product connects
to ternguard.

## Next: connect your own product

Open **Integrate** in the dashboard for the commands to start the moderation
API and send a test exchange. Open **Connection troubleshooting** for the
dashboard's **Check connection** button. From there:

- the [integration guide](docs/integration-guide.md), including how to read
  and change the policies,
- the [API reference](docs/api-contract.md), with its version and a request
  you can run,
- the [deployment guide](docs/deployment-guide.md), for running ternguard on a
  server.

## Upgrade and uninstall

Stop ternguard first, then upgrade:

```bash
uv tool upgrade ternguard
# or
python -m pip install -U "ternguard[openrouter]"   # with the environment activated
```

Your data is kept. Database changes are additive and apply on first start.

To uninstall, run `uv tool uninstall ternguard` or
`python -m pip uninstall ternguard`. The data folder stays. Delete it for a full
removal.

## Where your data is

Results, settings, chats and your keys file live in a folder of your own, outside
the installation, so upgrades keep them. `ternguard info` prints its path, the
database path, the version and which keys are set (never their values).

| System | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\TernGuard` |
| macOS | `~/Library/Application Support/TernGuard` |
| Linux | `$XDG_DATA_HOME/ternguard`, else `~/.local/share/ternguard` |

Set `TERNGUARD_HOME` in your environment to use another folder. The folder is
readable only by you on macOS and Linux. Do not share it: it holds your keys
file, chats and audit events.

Want the source? See [Dev setup](CONTRIBUTING.md#dev-setup).

## Key Terms Glossary

The same words are used on every screen and in every guide.

| Term | Meaning |
|---|---|
| Message check | ternguard looks at one message or one reply on its own. |
| Conversation tracking | ternguard follows concerns as they build, persist or ease across the conversation. |
| Session review | A short written assessment of the whole conversation, once it has ended. |
| Risk level | None, low, medium, high or critical. Ordered words; never a number. |
| Exchange | One user message with the assistant's reply to it. |
| Decision | ternguard's verdict on one exchange, both sides together: Pass, Steer or Block. It is a recommendation. ternguard never delivers or withholds anything; the product that asked acts on it. A live chat's page shows what the chat app delivered after acting on it. |
| Message flagged, Reply flagged | Which side of the exchange led to the decision. There is one decision per exchange, none for the user message alone. |
| Outcome | For the whole conversation: "Risk detected" when a completed check found risk at any level, "No risk detected" when every check completed and none did, "Check incomplete" when nothing was found and a check failed. |
| Matches expected | Only for conversations with an answer key: Yes, No, or Not applicable. |
| Check failed, Check incomplete | A check could not be completed, for example because a provider was unreachable. Never shown as a risk and never as "safe". |
| Policy | The written rules ternguard checks against. They come with ternguard, and you can adapt them. |
| Policy set | The policies for one age band, with a version. |
| Follow-up | The recommended level of human follow-up. Live chats only. |
| Not recorded, Not run, Not yet | The value does not exist, the check was skipped, or the chat has not ended. |

A conversation is never called a "fail".

## If something goes wrong

| What you see | What to do |
|---|---|
| `ternguard: command not found` | With uv, run `uv tool update-shell` and open a new terminal. With pip, the environment's `Scripts` (Windows) or `bin` folder is not on your `PATH`: run `python -m ternguard start` instead. |
| Windows security software blocks `ternguard` | Use the Python that owns the installation, for example `& "$HOME\ternguard-env\Scripts\python.exe" -m ternguard start`. |
| A key shows **Missing** | Run `ternguard setup`, or check `ternguard info` for which keys are set. Environment variables win over the file. Restart the dashboard afterwards. |
| A key saved in a `.env` in your working folder shows **Missing** | An installed copy reads only the Keys file that `ternguard info` prints. Run `ternguard setup`. |
| A key shows **Key found** but the example does not finish | Follow **Verify provider connections** and choose **Run health check**. |
| "Port 8765 is already in use" | ternguard may already be running: open <http://127.0.0.1:8765>. Otherwise start it on another port with `--port`. The chat app uses 8766. |
| "not one the server answers to" (403) | Open the dashboard at `127.0.0.1` or `localhost`. For another name, start with `--allowed-host NAME`. |
| Installing fails on an `anthropic` version conflict | ternguard needs `anthropic` below 1.0. Use `uv tool install`, which gives it its own environment, or call the [HTTP API](docs/api-contract.md). |
| The session review reads "Not yet" on a live chat | End the chat with **New chat**, then choose **Run session review** on its page. |
| The chat does not appear under **Live chats** | Start both with `ternguard start` and `ternguard chat`, so they use the same data folder. A custom `TERNGUARD_HOME` must be the same for both. |
