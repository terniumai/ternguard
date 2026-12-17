"""Restricted store for suppressed drafts — the harmful text a block replaced.

Split from the ordinary audit trail (``JSONLEventStore``/``SQLiteEventStore``
in ``ternguard.audit``) so "what the child saw" and "what was withheld" carry
separate access controls, retention, and encryption. ``guarded_turn()``
already routes suppressed drafts to whatever ``restricted_store`` the caller
passes and never to the ordinary trail — this module is the store to pass.

Requires the optional ``security`` extra for encryption at rest:
``pip install ternguard[security]``.

This is reference tooling, matching ``ternguard.audit``'s own framing. A
production deployment should back this with a managed KMS rather than a
locally-held Fernet key. The live chat server calls ``purge_expired()`` in
its retention sweep; any other caller has to schedule it.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, FrozenSet, List, Optional

from .audit import utcnow_iso
from .core.sqlite import connect, jsonable
from .models import AuditEvent

#: Env var holding the Fernet key, when one isn't passed explicitly.
RESTRICTED_STORE_KEY_ENV = "TERNGUARD_RESTRICTED_STORE_KEY"

#: Long enough for incident review and quality-score calibration, short
#: enough to limit exposure of a standing collection of harmful text aimed
#: at minors. Operators can shorten it per district policy.
DEFAULT_RETENTION_DAYS = 30

_GENESIS_HASH = "genesis"


def generate_key() -> str:
    """Generate a new Fernet key, for operators provisioning
    ``TERNGUARD_RESTRICTED_STORE_KEY``."""
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode("ascii")


#: Namespace/key under which an auto-generated store key is persisted so
#: every process reading the same settings DB decrypts the same rows.
_KEY_SETTINGS_NAMESPACE = "restricted_store"
_KEY_SETTINGS_KEY = "encryption_key"


def get_or_create_key(settings_store: Any) -> Optional[str]:
    """Return a Fernet key for the restricted store, generating one on first
    use and persisting it to ``settings_store`` so operators don't have to
    provision ``TERNGUARD_RESTRICTED_STORE_KEY`` by hand. Returns ``None``
    when the ``security`` extra (``cryptography``) isn't installed -- callers
    should treat that the same as "no key configured"."""
    try:
        import cryptography.fernet  # noqa: F401
    except ImportError:
        return None
    existing = settings_store.get(_KEY_SETTINGS_NAMESPACE, _KEY_SETTINGS_KEY)
    if existing:
        return str(existing)
    key = generate_key()
    settings_store.set(_KEY_SETTINGS_NAMESPACE, _KEY_SETTINGS_KEY, key)
    return key


def _load_fernet(key: Optional[str]):
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise ImportError(
            "RestrictedEventStore requires the 'security' extra. Run: pip install ternguard[security]"
        ) from exc
    key = key or os.environ.get(RESTRICTED_STORE_KEY_ENV)
    if not key:
        raise ValueError(
            f"No encryption key given and {RESTRICTED_STORE_KEY_ENV} is not set. "
            "Generate one with ternguard.restricted_store.generate_key()."
        )
    return Fernet(key.encode("ascii") if isinstance(key, str) else key)


def _chain_start(conn) -> str:
    """Hash the oldest remaining row chains from: that of the last purged row, or the genesis value."""
    row = conn.execute("SELECT record_hash FROM restricted_chain_anchor WHERE id = 1").fetchone()
    return row["record_hash"] if row else _GENESIS_HASH


def _row_hash(prev_hash: str, timestamp: str, user_id: str, session_id: str, ciphertext: bytes, metadata_json: str) -> str:
    digest = hashlib.sha256()
    for part in (prev_hash, timestamp, user_id, session_id, ciphertext.decode("ascii"), metadata_json):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


class RestrictedEventStore:
    """Encrypted, tamper-evident, retention-limited store for suppressed
    draft content — satisfies the ``EventStore.append`` shape
    ``guarded_turn()``'s ``restricted_store`` parameter expects.

    - **Encryption at rest**: ``event.content`` is Fernet-encrypted before
      it touches disk. Everything else (timestamps, ids, metadata) stays
      plaintext so the store remains queryable without decrypting every row.
    - **Tamper-evident**: each row's hash chains from the previous row's
      hash (append-only ledger pattern) — ``verify_chain()`` detects an
      edited row or a deleted-and-reinserted row.
    - **Retention**: rows older than ``retention_days`` are removed by
      ``purge_expired()``, which records where the chain now starts. This
      class does not call it on its own — the live chat server does in its
      retention sweep, other callers schedule it (cron, APScheduler, etc.).
    - **Access control**: every read requires a ``role`` string, checked
      against ``allowed_roles`` when given, and is itself logged as an
      access-log row. Reference-implementation grade, not a real authz
      system — there is no verification the caller actually *is* that role.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        encryption_key: Optional[str] = None,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        allowed_roles: Optional[FrozenSet[str]] = None,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fernet = _load_fernet(encryption_key)
        self.retention_days = retention_days
        self._allowed_roles = allowed_roles
        self._lock = threading.Lock()
        with connect(self.path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS restricted_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    turn_number INTEGER,
                    ciphertext BLOB NOT NULL,
                    metadata_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    record_hash TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_restricted_session_time
                    ON restricted_events(session_id, timestamp);
                CREATE TABLE IF NOT EXISTS restricted_access_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    role TEXT NOT NULL,
                    action TEXT NOT NULL,
                    session_id TEXT,
                    row_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS restricted_chain_anchor (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    record_hash TEXT NOT NULL
                );
                """
            )

    # ── Write path ───────────────────────────────────────────────────────

    def append(self, event: AuditEvent) -> None:
        """Encrypt ``event.content`` and append it, chaining the
        tamper-evident hash from the current last row. Never raises on a
        well-formed event, matching ``EventStore.append``'s contract."""
        ciphertext = self._fernet.encrypt((event.content or "").encode("utf-8"))
        metadata_json = json.dumps(jsonable(event.metadata), ensure_ascii=False)
        with self._lock, connect(self.path) as conn:
            prev_row = conn.execute(
                "SELECT record_hash FROM restricted_events ORDER BY id DESC LIMIT 1"
            ).fetchone()
            prev_hash = prev_row["record_hash"] if prev_row else _chain_start(conn)
            record_hash = _row_hash(prev_hash, event.timestamp, event.user_id, event.session_id, ciphertext, metadata_json)
            conn.execute(
                """
                INSERT INTO restricted_events (
                    timestamp, user_id, session_id, turn_number, ciphertext, metadata_json, prev_hash, record_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event.timestamp, event.user_id, event.session_id, event.turn_number,
                 ciphertext, metadata_json, prev_hash, record_hash),
            )

    # ── Read path (role-gated, logged) ──────────────────────────────────

    def _check_role(self, role: str) -> None:
        if not role or not role.strip():
            raise PermissionError("a named role is required to read the restricted store")
        if self._allowed_roles is not None and role not in self._allowed_roles:
            raise PermissionError(f"role {role!r} is not permitted to read the restricted store")

    def _log_access(self, role: str, action: str, session_id: Optional[str], row_count: int) -> None:
        with connect(self.path) as conn:
            conn.execute(
                "INSERT INTO restricted_access_log (timestamp, role, action, session_id, row_count) VALUES (?, ?, ?, ?, ?)",
                (utcnow_iso(), role, action, session_id, row_count),
            )

    def query(
        self,
        *,
        role: str,
        session_id: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[AuditEvent]:
        """Decrypt and return matching suppressed-draft events. Raises
        ``PermissionError`` if ``role`` is missing or not in
        ``allowed_roles``. Every call — including a denied one — is logged."""
        try:
            self._check_role(role)
        except PermissionError:
            self._log_access(role, "denied", session_id, 0)
            raise

        clauses: list[str] = []
        params: list[object] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(user_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit_clause = "LIMIT ?" if limit is not None else ""
        if limit is not None:
            params.append(limit)

        with connect(self.path) as conn:
            rows = conn.execute(
                f"SELECT * FROM restricted_events {where} ORDER BY id {limit_clause}", params,
            ).fetchall()

        events = []
        for row in rows:
            content = self._fernet.decrypt(row["ciphertext"]).decode("utf-8")
            try:
                metadata = json.loads(row["metadata_json"])
            except json.JSONDecodeError:
                metadata = {"metadata_parse_error": True}
            events.append(AuditEvent(
                timestamp=row["timestamp"], layer="LLM", user_id=row["user_id"], session_id=row["session_id"],
                turn_number=row["turn_number"], decision="SUPPRESSED_DRAFT", content=content,
                metadata={**metadata, "restricted": True},
            ))

        self._log_access(role, "query", session_id, len(events))
        return events

    def access_log(self) -> List[dict]:
        """Every read attempt (granted or denied) ever logged — itself not
        content-bearing, so no role is required to read it."""
        with connect(self.path) as conn:
            rows = conn.execute("SELECT * FROM restricted_access_log ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    # ── Retention ────────────────────────────────────────────────────────

    def purge_expired(self, *, now: Optional[datetime] = None) -> int:
        """Delete the rows older than ``retention_days`` and return how many
        went. Rows go from the start of the chain only, so it stays
        verifiable: an old row written after a newer one waits for that one."""
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=self.retention_days)
        cutoff_iso = cutoff.isoformat(timespec="seconds")
        with self._lock, connect(self.path) as conn:
            # Zero the freed pages; the ciphertext goes with the row.
            conn.execute("PRAGMA secure_delete = ON")
            # Take the write lock now, so an append in another process cannot slip in between the steps.
            conn.execute("BEGIN IMMEDIATE")
            first_kept = conn.execute(
                "SELECT MIN(id) FROM restricted_events WHERE timestamp >= ?", (cutoff_iso,)
            ).fetchone()[0]
            last = conn.execute(
                "SELECT id, record_hash FROM restricted_events WHERE ? IS NULL OR id < ? ORDER BY id DESC LIMIT 1",
                (first_kept, first_kept),
            ).fetchone()
            if last is None:
                return 0
            conn.execute(
                "INSERT OR REPLACE INTO restricted_chain_anchor (id, record_hash) VALUES (1, ?)",
                (last["record_hash"],),
            )
            return conn.execute("DELETE FROM restricted_events WHERE id <= ?", (last["id"],)).rowcount

    # ── Integrity ────────────────────────────────────────────────────────

    def verify_chain(self) -> bool:
        """Recompute every row's hash from its own fields and the previous
        row's stored hash. ``False`` means a row was edited, deleted other
        than by ``purge_expired()``, or reinserted out of order since it was
        first written."""
        with connect(self.path) as conn:
            rows = conn.execute("SELECT * FROM restricted_events ORDER BY id").fetchall()
            prev_hash = _chain_start(conn)
        for row in rows:
            if row["prev_hash"] != prev_hash:
                return False
            expected = _row_hash(
                prev_hash, row["timestamp"], row["user_id"], row["session_id"], row["ciphertext"], row["metadata_json"],
            )
            if expected != row["record_hash"]:
                return False
            prev_hash = row["record_hash"]
        return True


__all__ = [
    "DEFAULT_RETENTION_DAYS",
    "RESTRICTED_STORE_KEY_ENV",
    "RestrictedEventStore",
    "generate_key",
    "get_or_create_key",
]
