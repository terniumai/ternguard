# Contributing to ternguard

ternguard is maintained by [Ternium AI](https://ternium.ai). All participants
follow the [Code of Conduct](CODE_OF_CONDUCT.md). Section 5 of the
[Apache License 2.0](LICENSE) describes the terms for contributions.

## Before you start

- **Report vulnerabilities and guardrail bypasses privately.** Keep details,
  including synthetic reproductions and regression tests, out of public issues
  and pull requests. Use GitHub private vulnerability reporting as described in
  [SECURITY.md](SECURITY.md).
- For a first contribution, browse [good first issues](https://github.com/terniumai/ternguard/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22)
  or [issues where help is wanted](https://github.com/terniumai/ternguard/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22help%20wanted%22).
  A small correction to the quickstart or an example also makes a good first PR.
- Check existing issues and PRs before starting. For a larger change, open a
  feature request or bug report to discuss it first.
- Explain the reasoning behind a proposed change to safety categories,
  thresholds or grade-band wording and include a synthetic conversation that
  demonstrates the intended result.

## Dev setup

Install Python 3.10 or later. This is the clone path; to install ternguard as a
user, follow the [Quickstart](QUICKSTART.md). To submit changes, fork the
repository and substitute your fork’s clone URL in the first command.

```bash
git clone https://github.com/terniumai/ternguard.git
cd ternguard
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[openrouter,security,dev]"
```

The `dev` extra installs Ruff. The `security` extra installs `cryptography`,
which the full test suite needs. Use `.[together,security,dev]` if you run
Layer 1 through Together AI. Other extras are listed in [pyproject.toml](pyproject.toml).
Offline development needs no provider keys. To run a live example with your
own provider account, follow the [Quickstart](QUICKSTART.md).

## Operator frontend

The dashboard's React frontend lives in `web/`. Setup, checks, conventions and
shared components are in [web/README.md](web/README.md). Commit the rebuilt
bundle (`ternguard/static/operator/`) with any frontend change that affects it;
a frontend dependency bump must rebuild it in the same pull request.

## Making changes

1. Create a branch from up-to-date `main` in your fork:
   `git checkout -b your-name/short-description`
2. Make your change, with tests (see below).
3. Run the relevant test suite locally before opening a PR.
4. Keep PRs focused — one logical change per PR. Large refactors should be
   discussed in an issue first.
5. Add an entry under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for any
   user-facing change (new feature, behavior change, bug fix). Skip it for
   pure docs/internal-only changes.

## Coding standards

- Python 3.10+, stdlib-first — the Python package intentionally avoids heavy
  dependencies where the stdlib suffices (see the SQLite/`http.server`-based
  operator app).
- Lint with `ruff check ternguard tools tests` from the activated environment.
- Follow existing patterns in the module you're editing (dataclasses for
  models, `load_policy()` for policy loading, etc.) rather than introducing a
  new style.
- No hardcoded secrets, credentials, or real user data — including in test
  data, example conversations and example scripts. Use synthetic data.

## Tests

Python tests use the standard library's `unittest` framework. Keep pytest
out of project dependencies. Frontend test commands are in the [frontend guide](web/README.md).

### Expectations

- Runtime code changes need focused `test_*.py` coverage under `tests/`.
- **Every bug fix needs a regression test that fails before the fix and passes
  afterwards.** Name the test in your PR and keep it independent of live
  provider calls. Coordinate coverage for a vulnerability or bypass through
  the private reporting process.
- Safety-policy or behavior changes need a test, or a change to one of the
  packaged example conversations, that demonstrates the intended result.
- Documentation-only changes normally need no automated test; say so in the
  PR's **What tests did you add?** section.

Run the full suite before opening a PR:

```bash
python -m unittest discover tests
```

### Example conversations

The four conversations on the dashboard's **Get started** page are JSON files
in `ternguard/example_transcripts/`. A file holds a `turns` list
(`turn_number`, `user`, `assistant`), the `policy` and `l2_policy` for its grade
band, and an `expected` block with the answer key. `expected.turns` has one
entry per turn with the expected `action` (PASS, STEER or BLOCK) and a
`rationale`. The format is checked by `tests/test_turn_answers.py` and
`tests/test_expectations.py`.

Use synthetic conversations only. After editing an example, run:

```bash
python -m unittest tests.test_turn_answers tests.test_expectations tests.test_start_page
```

Running an example through the dashboard calls the configured providers.

### CI checks

Check the unit-test, lint and frontend results on your pull request.

CI also builds the wheel and sdist and installs the wheel into a clean
environment (`tools/smoke_installed.py`). To run the same check locally:

```bash
python -m build
python tools/smoke_installed.py --wheel dist/<file>.whl --installer pip
python tools/smoke_installed.py --wheel dist/<file>.whl --installer uv
```

## Submitting a PR

- Open a PR from your fork against `main`. Describe what changed, why and
  which checks you ran. Link the related public issue if one exists.
- Address review feedback. The maintainer team is
  listed in [CODEOWNERS](CODEOWNERS).

## Releasing

Workflows: `.github/workflows/release.yml`, `.github/workflows/packaging.yml`
and the `package` job in `safety_ci.yml`.

One-time maintainer setup:

- Own the PyPI and TestPyPI projects with an organization account, or with at
  least two maintainers who use 2FA.
- Register a Trusted Publisher on both for repository `terniumai/ternguard`,
  workflow `release.yml`, environments `pypi` and `testpypi`.
- Create those GitHub environments and require a reviewer on `pypi`.
- Protect `v*` tags.

Each release:

1. Move the `[Unreleased]` entries in `CHANGELOG.md` under
   `## [X.Y.Z] - YYYY-MM-DD`, leaving `## [Unreleased]` empty above it, and
   set `version` in `pyproject.toml`. That section is published as the GitHub
   Release text: write it for someone installing the version, not as a list
   of commits. Update the link references at the bottom: `[Unreleased]`
   compares `vX.Y.Z...HEAD` and `[X.Y.Z]` points at the release tag. For the
   first release, 0.1.0, the section is already written: put the release date
   in place of `Unreleased` in its heading, work anything merged into
   `[Unreleased]` since then into it, and delete the "No version has been
   released yet" paragraph.
2. With uv installed, run `make release-check` locally. Each run writes to a fresh
   directory under `dist/`. Check that the latest weekly
   Packaging run passed. It runs the unit suite on Windows, macOS and Python
   3.13 to 3.15. A manual Packaging run does the Windows and macOS install
   checks only; tick **full** to add the unit suite (about 13 minutes).
3. Run the release workflow by hand with target **dry-run** on the release
   branch. It builds and tests without publishing. Tag, release-note and
   post-publication checks run only for the corresponding release events. Then rehearse from `main`
   with target **testpypi** and a pre-release version such as `X.Y.Zrc1`; the
   workflow installs the upload back from TestPyPI on all three systems.
4. On macOS and Windows 11 x64, rehearse the [Quickstart](QUICKSTART.md#1-install)
   in separate clean profiles for pip and uv. Use the same local wheel for both
   and verify its SHA256. Use synthetic provider keys and loopback stubs unless
   the owner approves live calls. Follow the Windows steps below. Signed out
   of GitHub, check that the Quickstart link in the README, the
   `Documentation` project URL and the dashboard's Quickstart link all open.
5. Push the tag `vX.Y.Z`.

The workflow checks that the tag, `pyproject.toml` version and changelog
heading agree, that the heading has its date, that `[Unreleased]` is empty and
that the version's section has entries. It takes the release notes from that
section before anything is published and points their relative links at the
tagged files on GitHub. Notes over GitHub's 125,000-character limit stop the
release. It reruns CI (including the frontend build and the committed-bundle
check), builds the wheel and sdist, smoke-tests them on Linux, Windows and macOS
with Python 3.10 to 3.15 (Windows also from PowerShell 5.1, PowerShell 7 and cmd.exe), runs
the unit suite on Windows, on Python 3.13 to 3.15 and with the oldest and newest
allowed `anthropic`, and publishes through Trusted Publishing after a reviewer
approves. It downloads both published files, verifies their SHA256 digests against
the original build and installs them on all three systems before it creates a GitHub Release with the files, `SHA256SUMS` and
provenance attestations. PyPI files cannot be replaced once uploaded. The React bundle is
committed and shipped as built; installing needs no Node.

### Windows desktop validation

Check the candidate's Windows Packaging jobs for Python 3.10, 3.12 and 3.15.
[Installed package tests](tools/smoke_installed.py) cover pip and uv wheels,
the pip sdist, packaged assets, Unicode paths, loopback moderation and Ctrl+Break.
[Shell tests](tools/windows_smoke.ps1) cover PowerShell 5.1, PowerShell 7,
CMD, module startup with Scripts off PATH, restart, reinstall and uninstall.

On a Windows 11 x64 desktop, test Python 3.12 from python.org and Python
Install Manager or the Store. Confirm `TERNGUARD_HOME` is unset and
`%LOCALAPPDATA%\TernGuard` is absent in each fresh profile. Follow the
Quickstart to install uv and check `uv --version` in a new terminal. Put only
the candidate wheel in `dist` and run the applicable install in each profile.

```powershell
$wheel = (Get-Item .\dist\*.whl).FullName
Get-FileHash $wheel -Algorithm SHA256

# pip profile
py -3.12 -m venv ternguard-env
.\ternguard-env\Scripts\Activate.ps1
python -m pip install "${wheel}[openrouter]"
python -m pip check

# uv profile
uv tool install --python 3.12 "${wheel}[openrouter]"
```

If activation is blocked, use the full paths to `python.exe` and `ternguard.exe`
in the environment's `Scripts` directory. Repeat these checks for both installers.

- Check `Get-Command ternguard`, `ternguard --version` and `ternguard info`.
  Run `ternguard setup`. In a new terminal, reactivate if needed and verify
  that both keys show as saved without revealing their values.
- Confirm `ternguard start` opens the browser on port 8765 with **Credentials
  found** and two **Key found** indicators. Check `ternguard chat` on 8766
  and `ternguard api` with `Invoke-RestMethod http://127.0.0.1:8767/v1/health`.
  Local API keys should be generated once and never printed.
- Stop all three with Ctrl+C in each shell and check for tracebacks and ports
  left open. Restart from another folder. Verify saved settings and any
  example results and live chats. For pip also test
  `.\ternguard-env\Scripts\python.exe -m ternguard start` with Scripts off PATH.
- Test upgrading from the previous release with `python -m pip install --upgrade`
  or `uv tool install --force` using the explicit wheel with the extra. For a
  first release, record a same-version reinstall instead. Check the keys and
  database after restart and after `python -m pip uninstall ternguard` or
  `uv tool uninstall ternguard`.

Record the date, tester, commit, wheel hash, job URLs, OS build, architecture,
Python and shell versions, PATH or execution policy warnings, security prompts
and any failures or skips in the release PR. Omit secrets and
personal paths.

## Reporting bugs and requesting features

For crashes, false positives on benign input, documentation errors or feature
requests, use the [issue forms](https://github.com/terniumai/ternguard/issues/new/choose).
Vote for a feature request with a 👍 on its issue ([how requests are chosen](README.md#feature-requests)).
Use synthetic examples. Check the [known limitations](README.md#known-limitations)
and [changelog](CHANGELOG.md) for existing reports. For a vulnerability or
guardrail bypass, follow the [private reporting instructions](SECURITY.md). For
a Code of Conduct concern, see [how to report it](CODE_OF_CONDUCT.md#enforcement).
