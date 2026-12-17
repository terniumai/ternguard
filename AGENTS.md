# AGENTS.md — ternguard

Repository instructions for Codex and Claude Code. CLAUDE.md imports this file.

## Find the owner

- Runtime and package map: [architecture](docs/architecture.md), [behavior contracts](docs/system-behavior.md), [decision rules](docs/signal-computation.md).
- Operator apps and commands: [run guide](docs/run-guide.md), [CLI reference](docs/cli-reference.md), `make help`.
- Product integration: [integration guide](docs/integration-guide.md) for policy overrides and [API contract](docs/api-contract.md) for `/v1/moderate`, state and errors.
- Contributions: [setup and contribution rules](CONTRIBUTING.md), [frontend setup and conventions](web/README.md).

If a guide answers the question, cite it and stop.

## Code and verify

- Python 3.10+, stdlib-first. Keep the SQLite and `http.server` architecture. The only core runtime dependency is `anthropic`.
- Follow module conventions. Use dataclasses for models and `unittest` for tests. Load policies in `ternguard/policy_configs/` through `policy_config.load_policy()`.
- Use synthetic data in tests, fixtures, transcripts and examples. Keep secrets and real user data out.
- Explain policy changes to categories, thresholds or age-band wording.
- Node.js is needed only for frontend development. The dashboard serves the committed bundle in `ternguard/static/operator/`. Rebuild and commit it with changes that affect it, including frontend dependency bumps. Create ternguard frontend files and assets from scratch; do not copy them from other projects.
- User-facing changes need an entry under `[Unreleased]` in `CHANGELOG.md`.

Use the local virtual environment. For setup see [CONTRIBUTING.md](CONTRIBUTING.md#dev-setup).

```bash
.venv/bin/python -m unittest tests.test_responder -v  # replace with the relevant module
.venv/bin/ruff check ternguard tools tests             # or make lint
```

Run the narrowest relevant tests and report counts. Run `.venv/bin/python -m unittest discover tests` before committing or for cross-cutting changes. `make test` needs pytest. Keep pytest out of project dependencies. Ruff settings live in `pyproject.toml`. Run commands that call providers, such as `make moderation-check`, only when asked.

## Limit scope and context

- Scope work to the request. Search with `rg` and read the matching ranges. Read a whole file only when it is under about 200 lines or being rewritten.
- Outline files over about 60 KB and docs over 30 KB with `rg -n '^(class |def |#)' FILE` before reading ranges. Read only `[Unreleased]` in the changelog.
- Avoid bulk reads of `uv.lock`, generated `reports/` and `tests/fixtures/`. Skip `.venv/`, caches, `dist/` and `build/` when exploring.
- Work inline when files are known. Use one search subagent for sweeps whose details will be disposable and request at most 30 lines of `file:line`. Parallel agents are for independent workstreams.

## Git and agent configuration

- Use Conventional Commits. Omit AI co-author trailers and bylines from commits and PRs. Push, tag or open a PR only when asked.
- `CLAUDE.md` and `.claude/settings.json` apply to Claude Code. The settings file controls permissions and disables commit/PR attribution. Personal `CLAUDE.local.md` and `.claude/settings.local.json` are ignored by Git.
