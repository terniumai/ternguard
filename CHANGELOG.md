# Changelog

All notable changes to ternguard will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

No version has been released yet. 0.1.0 will be the first public release. Its notes are below and get their
date when the release is tagged.

When cutting a release, use its entry here as the release notes. End it with
**Known issues** and list outstanding bugs for that version, linking public
issues where available, or write “None known” if none were identified.
Put security fixes under **Security** after coordinated
disclosure. Report vulnerabilities and guardrail bypasses privately through
[SECURITY.md](SECURITY.md). For design limits see the README's
[Known limitations](README.md#known-limitations).

## [Unreleased]

- On Windows, failed updates to a read-only keys file leave no temporary copy. The CLI reports inaccessible data paths without a traceback.
- Chat and the dashboard retry a temporary SQLite lock when starting together on a fresh database.
- The API and chat return early HTTP errors more reliably on Windows when a request body is still arriving.

- Use lowercase ternguard in the CLI, dashboard, chat and documentation. Existing data directories stay the same.
- Identify the bundled Llama Guard prompt wording and its license in the package metadata and notices.
- Record the approver as unknown for the three eating-disorder reply templates.
- The K–8, Grades 3–5 and Grades 6–8 policy files no longer name or link the papers that informed them;
  [docs/citations.md](docs/citations.md) lists the sources. Rules, categories and thresholds are unchanged,
  but the content hashes of these five policies change, so runs before and after this change show
  `policy_content_differs` when compared.
- `ternguard api` fills blank local keys and uses them on the first start. Both the CLI and `make moderation-api` keep server credentials supplied through the environment out of the keys file.
- The Setup help now uses the dashboard’s **Key found** label.
- The dashboard's Integrate page gives an installed copy `ternguard api` and a health check instead of `make` targets.
- Missing-key and missing-extra errors from `ternguard chat` and `ternguard api` name `ternguard setup` and the install command.
- A `.env` saved by Notepad or PowerShell (byte-order mark, UTF-16, CRLF) is read correctly.
- A data folder ternguard cannot write stops the servers with one line instead of a traceback.
- Managed-state mode starts on Windows: its owner-only file check applies only where file modes exist.
- Guide links from a pre-release point at `main` instead of a tag that does not exist.
- In-page links in the README on PyPI open the matching section on GitHub.
- `OPENROUTER_BASE_URL` points the message check at a proxy or a local stand-in.
- Python 3.13, 3.14 and 3.15 are tested and listed as supported.

## [0.1.0] - Unreleased

First public release. ternguard is open-source, layered content moderation for LLM applications used by
children and teenagers. It runs on your own machine or server and uses your own AI provider accounts. The
[Quickstart](QUICKSTART.md) takes about 15 minutes.

ternguard is pre-1.0. It can miss harmful content and flag benign exchanges, and your product decides which
replies to deliver. Read the [known limitations](README.md#known-limitations) before relying on it.

### Moderation

- **Message check (Layer 1).** Llama Guard 4, through OpenRouter or Together AI, checks each user message
  and, separately, each assistant reply against categories S1 to S14.
- **Conversation tracking (Layer 2).** Claude Haiku reads the newest exchange with a window of the
  conversation and tracks concerns across turns in 16 categories, among them self-harm, eating disorders,
  bullying, contact with strangers, privacy and threats of violence. It also rates how well the reply
  handled them.
- **Session review (Layer 3).** After a session ends, Claude Haiku reviews the whole session, or several
  sessions of one user, for slow-building patterns and can raise alerts. It never blocks a reply, and the
  dashboard leaves it off until you switch it on.
- **A recommendation for every turn.** The checks recommend PASS, STEER (deliver, and guide the next reply)
  or BLOCK (use reviewed replacement wording). See [how a decision is made](docs/signal-computation.md).
- **Age-band policies** for grades 3–5, 6–8 and 9–12, kept as plain, versioned text that you can read and
  override. See the [category reference](docs/category-reference.md).

### Moderation API

- **`POST /v1/moderate` and `GET /v1/health`**, contract version 1, started with `ternguard api`. Your
  backend sends each completed exchange with a client key and gets back what was found in the user's
  message, what was found in the reply and how the conversation is developing. A signed state token
  carries tracked concerns from one exchange to the next.
- **Guides for connecting a product:** the [integration guide](docs/integration-guide.md),
  [API reference](docs/api-contract.md) and [deployment guide](docs/deployment-guide.md), with
  [`examples/moderate_http.py`](examples/moderate_http.py) as a file to copy from.
- **Optional managed conversation state** (`/v2` routes) keeps that memory on the server instead of in a
  token. See [managed conversation state](docs/managed-state.md).

### Dashboard and live chat

- **Operator dashboard** (`ternguard start`). Get started runs four example conversations on your own
  provider keys. Results and Live chats show each conversation with its outcome, a risk summary and one
  card per exchange with the decision. Integrate has a quick start and a connection check for the API.
- **Live chat app** (`ternguard chat`). A chat that checks each exchange and shows detected risk as a green,
  yellow or red shield on each reply. Its conversations appear in the dashboard while they run.

### Install and run

- **From PyPI with pip or uv, with no git clone:** `uv tool install --python 3.12 "ternguard[openrouter]"`,
  or `pip install "ternguard[openrouter]"` in a virtual environment. Python 3.10 to 3.12 on Windows 10 and
  11, macOS and Linux.
- **One command:** `ternguard start`, `chat`, `api`, `setup` (saves your provider keys from a hidden prompt)
  and `info`.
- **Your data stays in a per-user folder** outside the installation, so upgrades keep it. `TERNGUARD_HOME`
  moves it.
- **Docker and a source checkout** also work. A checkout adds the tests and the `make` targets.
- **Few moving parts:** SQLite, Python's standard HTTP server and a prebuilt dashboard that needs no
  Node.js. The only core dependency is the `anthropic` SDK; the Layer 1 provider's SDK is an extra.

### Benchmarks and README

- **Benchmark results.** The README compares ternguard with Llama Guard 4 and OpenAI moderation on an
  in-house set of 474 multi-turn transcripts, with a [results table](docs/Benchmark-table_2026-12-08.pdf)
  and [per-category charts](docs/Benchmark-charts_2026-12-08.pdf). The source distribution includes both PDFs
  and the comparison image. The underlying transcripts and research tools remain private.
- **Safety limitations and responsible use.** A README section says what ternguard cannot guarantee and
  what stays the responsibility of the application that deploys it.
- **Trademarks.** The README states that the name and logo are trademarks of Ternium AI LLC.

### Security

- The dashboard and live chat listen on `127.0.0.1` by default and check the `Host` header, against DNS
  rebinding.
- On macOS and Linux, database files and the saved keys file are readable by their owner only.
- The live chat app deletes finished chats after 30 days by default, with their audit records, and suppressed
  drafts after their own limit. Both limits are on the Configuration page.
- `POST /v1/moderate` requires a bearer client key. When you host the API you provide TLS, rate limits and
  monitoring.
- Releases are built in CI and published through PyPI Trusted Publishing, with `SHA256SUMS` and build
  provenance attestations.
- Report vulnerabilities and guardrail bypasses privately, as described in [SECURITY.md](SECURITY.md).

### Known issues

- `tools/check_moderation_api.py` ignores command-line arguments, including
  `--help`. With a configured client key and a running API, invoking it sends a
  moderation request and can incur provider charges. For usage, read the
  [integration guide](docs/integration-guide.md).

[Unreleased]: https://github.com/terniumai/ternguard/commits/main/
