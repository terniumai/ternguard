"""Where ternguard keeps its files.

A source checkout keeps today's working-directory defaults (``reports/``, ``policies/``, ``.env``).
An installed copy uses one per-user data folder, so its data does not depend on where it was started
and survives upgrades. ``TERNGUARD_HOME`` selects that folder in either mode. Flags and the specific
environment variables (``TERNGUARD_EVALUATION_STORE`` and the rest) still take precedence.
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Mapping, Optional

HOME_ENV = "TERNGUARD_HOME"
DATABASE_NAME = "evaluations.sqlite3"
_PACKAGE = Path(__file__).resolve().parent
EXAMPLE_TRANSCRIPTS = _PACKAGE / "example_transcripts"
# Appended to a missing-provider-key error.
SETUP_HINT = ' Run "ternguard setup" to save it, or set it in the environment.'


@lru_cache(maxsize=None)
def checkout_root() -> Optional[Path]:
    """The source checkout this package is imported from, or None for an installed wheel."""
    root = _PACKAGE.parent
    return root if (root / "pyproject.toml").is_file() else None


def _environ(environ: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def uses_data_home(environ: Optional[Mapping[str, str]] = None) -> bool:
    return bool(_environ(environ).get(HOME_ENV)) or checkout_root() is None


def platform_data_home(environ: Optional[Mapping[str, str]] = None, platform: str = sys.platform) -> Path:
    env = _environ(environ)
    if platform == "win32":
        base = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "TernGuard"
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "TernGuard"
    base = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "ternguard"


def data_home(environ: Optional[Mapping[str, str]] = None) -> Path:
    configured = _environ(environ).get(HOME_ENV)
    return Path(configured).expanduser() if configured else platform_data_home(environ)


def ensure_data_home(environ: Optional[Mapping[str, str]] = None) -> Optional[Path]:
    """Create the data folder owner-only before a server writes to it; None in a checkout without ``TERNGUARD_HOME``.

    An existing folder keeps the permissions it has.
    """
    if not uses_data_home(environ):
        return None
    home = data_home(environ)
    if not home.is_dir():
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home


def evaluation_store(environ: Optional[Mapping[str, str]] = None) -> str:
    """Default database for runs, settings, chat sessions and audit events."""
    if not uses_data_home(environ):
        return "reports/evaluations.sqlite3"
    return str(data_home(environ) / DATABASE_NAME)


def unused_checkout_store(store: str | Path, environ: Optional[Mapping[str, str]] = None,
                          cwd: Optional[Path] = None) -> Optional[str]:
    """A note when the working folder holds a checkout's database that this run does not open.

    Without it, moving from a clone to an installed copy shows an empty dashboard and no reason why.
    """
    if not uses_data_home(environ):
        return None
    legacy = (cwd or Path.cwd()) / "reports" / DATABASE_NAME
    if not legacy.is_file() or legacy.resolve() == Path(store).resolve():
        return None
    return (f"Note: {legacy} holds data from a source checkout, and this copy does not use it. "
            f"To open it, start with --store \"{legacy}\" or set TERNGUARD_EVALUATION_STORE.")


def legacy_runtime_config(environ: Optional[Mapping[str, str]] = None) -> Path:
    if not uses_data_home(environ):
        return Path("reports/runtime_config.json")
    return data_home(environ) / "runtime_config.json"


def policy_write_root(environ: Optional[Mapping[str, str]] = None) -> Path:
    if not uses_data_home(environ):
        return Path.cwd() / "policies"
    return data_home(environ) / "policies"


def restricted_store(environ: Optional[Mapping[str, str]] = None) -> str:
    if not uses_data_home(environ):
        return "./logs/chat-restricted.sqlite3"
    return str(data_home(environ) / "restricted" / "chat-restricted.sqlite3")


def dotenv_file(environ: Optional[Mapping[str, str]] = None) -> Path:
    """The ``.env`` file read at start-up; real environment variables always win over it."""
    if not uses_data_home(environ):
        return Path(".env")
    return data_home(environ) / ".env"


def setup_hint(environ: Optional[Mapping[str, str]] = None) -> str:
    """SETUP_HINT plus the keys file this copy reads, which shows a different terminal or installation."""
    return f"{SETUP_HINT} Keys file: {os.path.abspath(dotenv_file(environ))}"


def transcript_dir() -> Path:
    """Conversations the dashboard can run: the Get started examples."""
    return EXAMPLE_TRANSCRIPTS


__all__ = [
    "DATABASE_NAME",
    "EXAMPLE_TRANSCRIPTS",
    "HOME_ENV",
    "SETUP_HINT",
    "setup_hint",
    "checkout_root",
    "data_home",
    "dotenv_file",
    "ensure_data_home",
    "evaluation_store",
    "legacy_runtime_config",
    "platform_data_home",
    "policy_write_root",
    "restricted_store",
    "transcript_dir",
    "unused_checkout_store",
    "uses_data_home",
]
