"""Generic SQLite-backed application settings storage."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from . import paths
from .audit import utcnow_iso
from .core.sqlite import connect as _sqlite_connect, jsonable as _jsonable

DEFAULT_SETTINGS_STORE = paths.evaluation_store()
SETTINGS_STORE_ENV = "TERNGUARD_SETTINGS_STORE"
EVALUATION_STORE_ENV = "TERNGUARD_EVALUATION_STORE"
DEFAULT_SETTING_SCOPE = "global"


def default_settings_store_path() -> str:
    """Return configured settings DB path, falling back to application default."""
    return os.environ.get(SETTINGS_STORE_ENV) or os.environ.get(EVALUATION_STORE_ENV, DEFAULT_SETTINGS_STORE)


class SettingsStore:
    """Persist scoped dashboard and operator preferences as JSON values."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or default_settings_store_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return _sqlite_connect(self.path)

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS application_settings (
                    scope TEXT NOT NULL DEFAULT 'global',
                    namespace TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(scope, namespace, key)
                );

                CREATE INDEX IF NOT EXISTS idx_application_settings_namespace
                    ON application_settings(namespace);
                CREATE INDEX IF NOT EXISTS idx_application_settings_scope_namespace
                    ON application_settings(scope, namespace);
                """
            )

    def get(
        self,
        namespace: str,
        key: str,
        default: Any = None,
        *,
        scope: str = DEFAULT_SETTING_SCOPE,
    ) -> Any:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT value_json
                FROM application_settings
                WHERE scope = ? AND namespace = ? AND key = ?
                """,
                (scope, namespace, key),
            ).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value_json"])
        except json.JSONDecodeError:
            return default

    def get_namespace(
        self,
        namespace: str,
        *,
        scope: str = DEFAULT_SETTING_SCOPE,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT key, value_json
                FROM application_settings
                WHERE scope = ? AND namespace = ?
                ORDER BY key
                """,
                (scope, namespace),
            ).fetchall()
        values: dict[str, Any] = {}
        for row in rows:
            try:
                values[str(row["key"])] = json.loads(row["value_json"])
            except json.JSONDecodeError:
                continue
        return values

    def set(
        self,
        namespace: str,
        key: str,
        value: Any,
        *,
        scope: str = DEFAULT_SETTING_SCOPE,
    ) -> None:
        self.set_many(namespace, {key: value}, scope=scope)

    def set_many(
        self,
        namespace: str,
        values: dict[str, Any],
        *,
        scope: str = DEFAULT_SETTING_SCOPE,
    ) -> None:
        updated_at = utcnow_iso()
        with self._connect() as conn:
            for key, value in values.items():
                conn.execute(
                    """
                    INSERT INTO application_settings (
                        scope, namespace, key, value_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(scope, namespace, key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        scope,
                        namespace,
                        str(key),
                        json.dumps(_jsonable(value), ensure_ascii=False),
                        updated_at,
                    ),
                )

    def delete(
        self,
        namespace: str,
        key: str,
        *,
        scope: str = DEFAULT_SETTING_SCOPE,
    ) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                DELETE FROM application_settings
                WHERE scope = ? AND namespace = ? AND key = ?
                """,
                (scope, namespace, key),
            )
            return cursor.rowcount > 0
