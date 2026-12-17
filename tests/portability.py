"""Helpers that keep tests honest on Windows as well as POSIX."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

# Windows maps chmod onto the read-only flag, so owner-only modes cannot be observed there.
POSIX_PERMISSIONS = os.name != "nt"


@contextmanager
def open_sqlite(database: Any, **kwargs: Any) -> Iterator[sqlite3.Connection]:
    """Like ``with sqlite3.connect(...)``, but also closes the connection.

    ``sqlite3.Connection`` as a context manager only commits; the open handle then
    outlives the test and Windows refuses to delete its temporary folder.
    """
    conn = sqlite3.connect(database, **kwargs)
    try:
        with conn:
            yield conn
    finally:
        conn.close()
