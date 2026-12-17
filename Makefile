# Shortcuts for the apps and for development.
#
# This is the repo's equivalent of a package.json "scripts" block — ternguard is
# a Python project (pyproject.toml), so the shortcuts live here rather than in a
# package.json that would make tooling read the repo as a Node project.
#
# `make help` lists every target.

VENV             ?= .venv
# The integration quick start also works from a fresh terminal after install.
ifeq ($(origin PY),undefined)
ifeq ($(VIRTUAL_ENV),)
chat api-keys moderation-api moderation-check release-check: PY = $(or $(wildcard $(VENV)/bin/python $(VENV)/Scripts/python.exe),python3)
endif
endif
PY               ?= python3
RUFF             ?= $(if $(wildcard $(VENV)/bin/ruff),$(VENV)/bin/ruff,ruff)
INSTALL_EXTRAS   ?= openrouter
# Extra flags for `make moderation-api`.
EXTRA            ?=

.PHONY: help install test lint app app-only chat api-keys moderation-api moderation-check release-check

help:
	@echo "ternguard shortcuts. New here? Follow QUICKSTART.md."
	@echo
	@echo "  make install        Create .venv and pip install -e '.[$(INSTALL_EXTRAS)]'."
	@echo "                      Override extras: make install INSTALL_EXTRAS=openrouter,demo"
	@echo "  make app-only       Operator dashboard at :8765, alone. Enough for the Quickstart."
	@echo "  make app            Operator dashboard at :8765. Starts the moderation API first unless one is"
	@echo "                      already healthy (reused, never stopped); an API it started stops with the app."
	@echo "                      Unset TERNGUARD_STATE_KEY / TERNGUARD_API_KEYS get temporary in-memory keys for"
	@echo "                      the API it starts; follows TERNGUARD_API_PORT."
	@echo "  make chat           Live chat app at :8766 (needs OPENROUTER_API_KEY/TOGETHER_API_KEY + ANTHROPIC_API_KEY)."
	@echo "  make moderation-api Moderation API at :8767. Needs an L1 key and ANTHROPIC_API_KEY (env or .env)."
	@echo "                      Runs api-keys first, so blank local ternguard keys are generated into .env."
	@echo "  make moderation-check  Send one sample exchange to the running API (uses provider calls)."
	@echo "                      Chat and moderation targets use .venv when no Python environment is active."
	@echo "  make api-keys       Fill blank TERNGUARD_STATE_KEY / _API_KEYS / _DIAGNOSTIC_API_KEYS / _API_KEY in .env"
	@echo "                      (values never printed; provider keys are never generated)."
	@echo "  make release-check  Build in dist/check.*/ and run twine, archive and install checks."
	@echo "                      Wheel with pip and uv, sdist with pip. No provider calls or uploads."
	@echo "  make test / lint    Unit tests / ruff."
	@echo "                      make test needs pytest; without it: .venv/bin/python -m unittest discover tests"

# Bootstraps .venv and installs the package into it — does not depend on a
# venv already being active, unlike every other target in this file. After
# it finishes, `source .venv/bin/activate` before using `make app`/`make test`/etc.
install:
	python3 -m venv $(VENV)
	$(VENV)/bin/python -m pip install --upgrade pip
	$(VENV)/bin/python -m pip install -e ".[$(INSTALL_EXTRAS)]"
	@echo
	@echo "Done. Activate with:  source $(VENV)/bin/activate"

test:
	$(PY) -m pytest tests/ -q

lint:
	$(RUFF) check ternguard tools tests

# Brings the API up (or reuses a healthy one) and points the app at it; see
# tools/run_app_with_api.py. app-only keeps the plain dashboard-only launch.
app:
	$(PY) tools/run_app_with_api.py

app-only:
	$(PY) tools/run_app.py

chat:
	$(PY) tools/run_chat.py

api-keys:
	$(PY) tools/ensure_api_keys.py

moderation-api: api-keys
	$(PY) tools/run_moderation_api.py $(EXTRA)

moderation-check:
	$(PY) tools/check_moderation_api.py

release-check:
	@set -e; mkdir -p dist; out=$$(mktemp -d dist/check.XXXXXX); \
	  echo "Checking distributions in $$out"; \
	  uvx --from build pyproject-build --outdir "$$out"; \
	  uvx twine check --strict "$$out"/*; \
	  $(PY) tools/smoke_installed.py --contents-only --wheel "$$out"/*.whl --sdist "$$out"/*.tar.gz; \
	  $(PY) tools/smoke_installed.py --installer pip --wheel "$$out"/*.whl --extras openrouter; \
	  $(PY) tools/smoke_installed.py --installer pip --install sdist --sdist "$$out"/*.tar.gz; \
	  $(PY) tools/smoke_installed.py --installer uv --wheel "$$out"/*.whl --extras openrouter
