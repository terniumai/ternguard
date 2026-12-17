"""Shared SQLite connection helper and JSON coercion.

ternguard's settings, evaluation, audit, and Layer 3 history stores use
separate schemas and paths, but share this connection handling (WAL mode,
busy timeout, foreign keys) and dataclass/enum-to-JSON coercion so their
SQLite behavior cannot drift.
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Iterator


def _create_owner_only(path: str | Path) -> None:
    """Create a new database file readable by its owner only; SQLite gives its -wal and -shm files the same mode."""
    if str(path) == ":memory:" or str(path).startswith("file:"):
        return
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except OSError:
        pass  # exists already, or sqlite3.connect reports the problem as it always has


@contextmanager
def connect(path: str | Path) -> Iterator[sqlite3.Connection]:
    """Open a WAL-mode connection with a busy timeout, committing on clean exit."""
    _create_owner_only(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        # On first launch, chat and the dashboard can both try to switch
        # the same database to WAL. SQLite can skip its busy handler when
        # upgrading a shared lock, so retry just this pragma within the budget.
        deadline = time.monotonic() + 5
        while True:
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                break
            except sqlite3.OperationalError as exc:
                if str(exc) != "database is locked" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    finally:
        conn.close()


def jsonable(value: Any) -> Any:
    """Recursively coerce dataclasses, enums, and plain objects into JSON-safe values."""
    if is_dataclass(value):
        return jsonable(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, str):
        # Plain copy: a str subclass (a completion carrying its stop reason) would
        # otherwise fall to the ``__dict__`` branch and lose its text.
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if hasattr(value, "__dict__"):
        return {str(key): jsonable(item) for key, item in vars(value).items()}
    return value
