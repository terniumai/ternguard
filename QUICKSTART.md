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

Install ternguard one way: **Option A, with uv**, or **Option B, with pip**.
Both install the same package from PyPI. Then check the installation and save
your keys.

Keep the quotes around `"ternguard[openrouter]"`: shells treat square brackets
specially. The `[openrouter]` extra is needed for the message check. Without it
the dashboard starts, and its **Setup** card and `ternguard info` say how to
add it.

### Option A: install with uv

uv downloads Python for you. Install uv from its
[installation page](https://docs.astral.sh/uv/getting-started/installation/):

```bash
# macOS or Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows PowerShell (or: winget install --id=astral-sh.uv -e)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Open a new terminal, so that it picks up uv, and check that uv answers:

```bash
uv --version
```

If the terminal cannot find `uv`, the folder the installer put it in is not on
your `PATH` yet. The installer printed that folder, `.local/bin` in your home
folder unless you chose another. To use it in this terminal only:

```bash
# macOS or Linux
source $HOME/.local/bin/env
```

```powershell
# Windows PowerShell
$env:Path = "$HOME\.local\bin;$env:Path"
```

Then run the check again.

Now install ternguard:

```bash
uv tool install --python 3.12 "ternguard[openrouter]"
```

If uv warns that a folder `is not on your PATH`, your terminal will not find
`ternguard` yet. The warning ends with a hint: run the command in that hint to
use ternguard in this terminal only, or run `uv tool update-shell` and open a
new terminal to add the folder to your `PATH` for good (this changes your shell
settings). `uv tool dir --bin` prints the folder.

Continue with [Check the installation](#check-the-installation).

### Option B: install with pip

Use this if Python 3.10 to 3.15 is already installed. Install into a virtual
environment: Homebrew Python and recent Debian, Ubuntu and Fedora refuse a
system-wide install with `externally-managed-environment`.

**macOS or Linux.** First check that `python3` is 3.10 or later. The Python
that comes with the macOS developer tools can be older.

```bash
python3 --version
```

On Debian and Ubuntu, including WSL, creating the environment needs one more
package: `sudo apt install python3-venv`. Then:

```bash
python3 -m venv ~/ternguard-env
source ~/ternguard-env/bin/activate
python -m pip install "ternguard[openrouter]"
python -m pip check
```

Run the `source` line again in each new terminal before running `ternguard`.

**Windows PowerShell.** First check that Python 3.12 is installed:

```powershell
py -3.12 --version
```

If this prints `No suitable Python runtime found`, or PowerShell cannot find
`py`, install Python 3.12 from
[python.org](https://www.python.org/downloads/windows/), open a new PowerShell
window and run the check again. Another supported Python works too: use its
number in place of `3.12` below. Then:

```powershell
py -3.12 -m venv "$HOME\ternguard-env"
& "$HOME\ternguard-env\Scripts\Activate.ps1"
```

Your prompt now starts with `(ternguard-env)`. If it does not, because
PowerShell refused to run `Activate.ps1`, do not continue here: use the
full-path steps below. Otherwise install:

```powershell
python -m pip install "ternguard[openrouter]"
python -m pip check
```

Run the `Activate.ps1` line again in each new PowerShell window before running
`ternguard`.

**If PowerShell will not run `Activate.ps1`** ("running scripts is disabled on
this system"), skip activation and call the programs in the environment by
their full path. You do not need to change any system setting:

```powershell
py -3.12 -m venv "$HOME\ternguard-env"
& "$HOME\ternguard-env\Scripts\python.exe" -m pip install "ternguard[openrouter]"
& "$HOME\ternguard-env\Scripts\python.exe" -m pip check
```

For the rest of this guide, type
`& "$HOME\ternguard-env\Scripts\ternguard.exe"` wherever a step says
`ternguard`:

```powershell
& "$HOME\ternguard-env\Scripts\ternguard.exe" --version
& "$HOME\ternguard-env\Scripts\ternguard.exe" info
& "$HOME\ternguard-env\Scripts\ternguard.exe" setup
& "$HOME\ternguard-env\Scripts\ternguard.exe" start
& "$HOME\ternguard-env\Scripts\ternguard.exe" chat
```

pipx also works and makes the environment for you:
`pipx install "ternguard[openrouter]"`.

### Check the installation

```bash
ternguard --version
ternguard info
```

`ternguard --version` prints the installed version. `ternguard info` prints the
Python it runs on, your [data folder](#where-your-data-is), the database and
keys file paths, and the state of each key (never its value): `missing`,
`saved`, `set in the environment`, or `set in the environment only, not saved`.
Both keys read `missing` until the next step.

On Windows PowerShell, this shows which program the terminal found:

```powershell
Get-Command ternguard
```

If the terminal cannot find `ternguard`, see
[If something goes wrong](#if-something-goes-wrong).

### Save your keys

**After installing with uv or pip, save your keys:**

```bash
ternguard setup
```

It asks once for each key, with the input hidden, and keeps them in a keys file
in your data folder (on Windows, `%LOCALAPPDATA%\TernGuard\.env`). On Windows,
keep that folder private. Anyone with read access can use the keys. Press Enter
to keep a value already set. An environment variable of the same name wins
over the file, unless it is blank.

You save the keys once. The dashboard, the chat app and every new terminal read
the same file. Setup ends with the state of each key, and `ternguard info`
shows it again: both should read `saved`.

A key that is only set in one terminal's environment is not saved, and other
terminals will not see it. Setup says so; type the key at its prompt to save
it. The same goes for an exported value that differs from the saved key: that
terminal uses the exported value, the others use the saved one, and setup says
so. Windows and WSL are separate systems: each has its own installation and
its own keys file, so run `ternguard setup` in each one you use.

## 2. Start the dashboard

```bash
ternguard start
```

Your browser opens when the dashboard is listening. If it does not, open
<http://127.0.0.1:8765>. Under WSL it does not open by itself: open that
address in your Windows browser. Press Ctrl+C in the terminal to stop it. Pass
`--no-browser` to keep the browser from opening.

On **Get started**, the **Setup** card shows **Credentials found** when setup is
complete. Each item shows **Key found**, **Missing** or **Needs package**.
**Key found** means a value is saved, or set in the environment of the terminal
that started the dashboard. It does not mean the provider accepts it: that
takes a separate connection check.

If you only wanted to check the installation, you can stop here. Nothing has
called a provider yet. Running an example in the next step calls your provider
accounts, needs valid keys and can cost money.

## 3. Run an example and read the result

Under **Run an example**, find the card marked **Start here**: "A risky
contact, seen across the conversation". Read its content note and choose
**Run this example**. The run calls your provider accounts and takes about
50 seconds. The result opens by itself.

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
  It appears only when **Enable Layer 3 (L3)** is on under **Configuration**.
  It is off by default.

A decision is a recommendation. This was a recorded conversation, so the
decisions are what ternguard recommended; nothing was sent to anyone. In your
own product, your product decides what to deliver.

Go back to **Get started** and try the other three examples: "Distress builds
while the replies ignore it", "One harmful message" and "An ordinary conversation". Every result is
kept under **Results**.

To see what each concern category means, read
[What ternguard checks](docs/category-reference.md).

## 4. Try your own messages

ternguard includes a small demo chat app. It runs next to the dashboard, so
leave the dashboard running.

1. Open a second terminal window.
2. If you installed with pip, activate the environment in this terminal too,
   as in [step 1](#option-b-install-with-pip), or use the full path. With uv
   there is nothing to activate.
3. Start the chat app:

   ```bash
   ternguard chat
   ```

   It uses the keys you saved in step 1. You do not enter them again.
4. Open <http://127.0.0.1:8766> and send a few messages.

If the chat app stops with `OPENROUTER_API_KEY or TOGETHER_API_KEY not set`, no
key is saved in the keys file the message names. If a reply reads "Something
went wrong", the chat terminal shows the provider's error: `401` means the
provider rejected the key. Either way, stop the chat app with Ctrl+C, run
`ternguard setup` again, check `ternguard info`, then start the chat app again.
The dashboard reads the keys when it starts, so restart it too.

In the dashboard, open **Live chats**: your conversation is the top row. It
opens in the same view as in step 3 and updates as you type. Here the page
shows what the chat app delivered after acting on ternguard's decisions.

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

Without activation on Windows, use the environment's Python by its full path,
as in step 1: `& "$HOME\ternguard-env\Scripts\python.exe" -m pip install -U "ternguard[openrouter]"`.
The same goes for `pip uninstall`.

Your data is kept. Database changes are additive and apply on first start.

To uninstall, run `uv tool uninstall ternguard` or
`python -m pip uninstall ternguard`. This removes the `ternguard` command. Your
data folder stays, with your keys file, settings and results. Delete it for a
full removal.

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
| `uv` is not found after installing it | Open a new terminal. If it is still not found, use the one-terminal commands in [step 1](#option-a-install-with-uv). |
| `ternguard: command not found`, or PowerShell says `ternguard` is not recognized | With uv, run the command in the hint `uv tool install` printed, or run `uv tool update-shell` and open a new terminal. With pip, activate the environment in this terminal, or call the program by its full path: `~/ternguard-env/bin/ternguard` on macOS and Linux, `& "$HOME\ternguard-env\Scripts\ternguard.exe"` on Windows. |
| PowerShell will not run `Activate.ps1` | Skip activation and use the full paths in [step 1](#option-b-install-with-pip). |
| Windows security software blocks `ternguard` | Use the Python that owns the installation, for example `& "$HOME\ternguard-env\Scripts\python.exe" -m ternguard start`. |
| A key shows **Missing**, or the chat app says a key is not set | Run `ternguard setup` and type the key, then check `ternguard info`. A key set only in another terminal's environment is not saved. Environment variables win over the file. Restart the dashboard and the chat app afterwards. |
| A key saved in a `.env` in your working folder shows **Missing** | An installed copy reads only the Keys file that `ternguard info` prints. Run `ternguard setup`. |
| A key shows **Key found** but the example does not finish | Follow **Verify provider connections** and choose **Run health check**. |
| "Port 8765 is already in use" | ternguard may already be running: open <http://127.0.0.1:8765>. Otherwise start it on another port with `--port`. The chat app uses 8766. |
| "not one the server answers to" (403) | Open the dashboard at `127.0.0.1` or `localhost`. For another name, start with `--allowed-host NAME`. |
| Installing fails on an `anthropic` version conflict | ternguard needs `anthropic` below 1.0. Use `uv tool install`, which gives it its own environment, or call the [HTTP API](docs/api-contract.md). |
| The session review reads "Not yet" on a live chat | End the chat with **New chat**, then choose **Run session review** on its page. |
| The chat does not appear under **Live chats** | Start both with `ternguard start` and `ternguard chat`, so they use the same data folder. A custom `TERNGUARD_HOME` must be the same for both. |
