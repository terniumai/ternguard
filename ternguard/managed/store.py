"""Encrypted SQLite conversation state and atomic operation ownership.

One durable host, independent connections/processes. Transactions never span
provider calls. A lease expiry permits explicit recovery, never implicit replay.
"""

from __future__ import annotations

import hashlib
import base64
import hmac
import json
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from ..api.service import ApiError
from ..assessment.state import ConversationState
from ..core.sqlite import connect
from ..layer2 import escalation


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def error(status, code):
    return ApiError(status, code, code.replace("_", " ").capitalize() + ".")


@dataclass(frozen=True)
class RetentionPolicy:
    policy_id: str
    conversation_s: float
    response_s: float
    checkpoint_s: float
    tombstone_s: float
    audit_s: float

    def __post_init__(self):
        if not isinstance(self.policy_id, str) or not self.policy_id.strip():
            raise ValueError("retention policy id is required")
        for name in ("conversation_s", "response_s", "checkpoint_s", "tombstone_s", "audit_s"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")


class KeyRing:
    """Authenticated envelopes with explicit scope and independent fingerprints."""

    def __init__(self, active, keys, *, fingerprint_key):
        from cryptography.fernet import Fernet

        if not isinstance(active, str) or not active or active not in keys or not isinstance(fingerprint_key, bytes) or len(fingerprint_key) < 32:
            raise ValueError("an active encryption key and independent 32-byte fingerprint key are required")
        if any(fingerprint_key == base64.urlsafe_b64decode(key) for key in keys.values()):
            raise ValueError("fingerprint and encryption keys must be independent")
        self.active, self.keys, self.fingerprint_key = active, dict(keys), fingerprint_key
        self._fernets = {kid: Fernet(key) for kid, key in keys.items()}

    def seal(self, data, scope):
        raw = canonical({"scope": scope, "schema": 1, "data": data}).encode()
        return canonical({"kid": self.active, "ciphertext": self._fernets[self.active].encrypt(raw).decode()})

    def open(self, blob, scope):
        from cryptography.fernet import InvalidToken

        try:
            envelope = json.loads(blob)
            decoded = json.loads(self._fernets[envelope["kid"]].decrypt(envelope["ciphertext"].encode()))
            if decoded["schema"] != 1 or decoded["scope"] != scope:
                raise ValueError("scope mismatch")
            return decoded["data"]
        except (InvalidToken, KeyError, ValueError, TypeError, AttributeError, RecursionError):
            raise error(409, "state_recovery_required") from None

    def fingerprint(self, data):
        return hmac.new(self.fingerprint_key, canonical(data).encode(), hashlib.sha256).hexdigest()


class ConversationStore:
    def __init__(self, path, keys, retention, *, clock=time.time, lease_s=300, max_pending_per_tenant=32,
                 receipt_path=None, max_provider_stages_per_day=None):
        self.path = Path(path)
        self.receipt_path = Path(receipt_path) if receipt_path is not None else None
        self._receipt_ready = False
        preexisting = self.path.exists()
        self.keys, self.retention, self.clock = keys, retention, clock
        if (isinstance(lease_s, bool) or not isinstance(lease_s, (int, float)) or not math.isfinite(lease_s)
                or lease_s <= 0 or isinstance(max_pending_per_tenant, bool)
                or not isinstance(max_pending_per_tenant, int) or max_pending_per_tenant < 1):
            raise ValueError("positive lease and admission limits required")
        self.lease_s, self.max_pending = lease_s, max_pending_per_tenant
        if max_provider_stages_per_day is not None and (isinstance(max_provider_stages_per_day, bool)
                                                        or not isinstance(max_provider_stages_per_day, int)
                                                        or max_provider_stages_per_day < 1):
            raise ValueError("provider stage budget must be positive")
        self.max_provider_stages_per_day = max_provider_stages_per_day
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS managed_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT OR IGNORE INTO managed_meta VALUES ('schema', '1');
                INSERT OR IGNORE INTO managed_meta VALUES ('quarantined', '0');
                INSERT OR IGNORE INTO managed_meta VALUES ('store_id', '');
                INSERT OR IGNORE INTO managed_meta VALUES ('generation', '0');
                INSERT OR IGNORE INTO managed_meta VALUES ('head', '');
                CREATE TABLE IF NOT EXISTS conversations (
                    tenant TEXT NOT NULL, id TEXT NOT NULL, operator_ref TEXT NOT NULL,
                    revision INTEGER NOT NULL, turn INTEGER NOT NULL, lifecycle TEXT NOT NULL,
                    created REAL NOT NULL, expires REAL NOT NULL, deleted REAL, assessed REAL,
                    payload TEXT, PRIMARY KEY(tenant,id), UNIQUE(tenant,operator_ref));
                CREATE TABLE IF NOT EXISTS operations (
                    tenant TEXT NOT NULL, conversation TEXT NOT NULL, id TEXT NOT NULL,
                    exchange_id TEXT NOT NULL, fingerprint TEXT NOT NULL, parent INTEGER NOT NULL,
                    status TEXT NOT NULL, fence INTEGER NOT NULL, lease REAL NOT NULL,
                    created REAL NOT NULL, finished REAL, payload TEXT,
                    PRIMARY KEY(tenant,conversation,id), UNIQUE(tenant,conversation,exchange_id),
                    FOREIGN KEY(tenant,conversation) REFERENCES conversations(tenant,id) ON DELETE CASCADE);
                CREATE UNIQUE INDEX IF NOT EXISTS one_pending ON operations(tenant,conversation)
                    WHERE status != 'complete';
                CREATE TABLE IF NOT EXISTS request_keys (
                    tenant TEXT NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, target TEXT NOT NULL,
                    PRIMARY KEY(tenant,scope,key));
                CREATE TABLE IF NOT EXISTS concern_archive (
                    tenant TEXT NOT NULL, conversation TEXT NOT NULL, number INTEGER NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(tenant,conversation,number),
                    FOREIGN KEY(tenant,conversation) REFERENCES conversations(tenant,id) ON DELETE CASCADE);
                CREATE TABLE IF NOT EXISTS managed_audit (
                    id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, conversation TEXT NOT NULL,
                    event TEXT NOT NULL, timestamp REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS tenant_admission (
                    tenant TEXT PRIMARY KEY, period INTEGER NOT NULL, count INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS provider_budget (
                    tenant TEXT NOT NULL, day INTEGER NOT NULL, count INTEGER NOT NULL,
                    PRIMARY KEY(tenant,day));
                CREATE TABLE IF NOT EXISTS closed_import_tenants (tenant TEXT PRIMARY KEY);
            """)
            if db.execute("SELECT value FROM managed_meta WHERE key='schema'").fetchone()[0] != "1":
                raise error(503, "migration_required")
            fingerprint = self.keys.fingerprint("ternguard-managed-fingerprint-key-v1")
            saved = db.execute("SELECT value FROM managed_meta WHERE key='fingerprint'").fetchone()
            if saved is not None and not hmac.compare_digest(saved[0], fingerprint):
                raise error(503, "state_key_mismatch")
            db.execute("INSERT OR IGNORE INTO managed_meta VALUES ('fingerprint', ?)", (fingerprint,))
            retention_identity = self.keys.fingerprint(asdict(self.retention))
            saved_retention = db.execute("SELECT value FROM managed_meta WHERE key='retention'").fetchone()
            if saved_retention is not None and not hmac.compare_digest(saved_retention[0], retention_identity):
                raise error(503, "retention_policy_mismatch")
            db.execute("INSERT OR IGNORE INTO managed_meta VALUES ('retention', ?)", (retention_identity,))
            if not db.execute("SELECT value FROM managed_meta WHERE key='store_id'").fetchone()[0]:
                db.execute("UPDATE managed_meta SET value=? WHERE key='store_id'", (secrets.token_hex(24),))
                db.execute("UPDATE managed_meta SET value=? WHERE key='head'", (secrets.token_hex(24),))
        self.path.chmod(0o600)
        if self.receipt_path is not None:
            self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
            with self.transaction(check_receipt=False) as db:
                if not preexisting and not self.receipt_path.exists():
                    self._persist_receipt(db)
                elif not self._receipt_matches(db):
                    db.execute("UPDATE managed_meta SET value='1' WHERE key='quarantined'")
            self._receipt_ready = True
        with self.transaction(check_receipt=False) as db:
            for table in ("conversations", "operations", "concern_archive"):
                for row in db.execute(f"SELECT payload FROM {table} WHERE payload IS NOT NULL"):
                    try:
                        kid = json.loads(row["payload"])["kid"]
                    except (ValueError, TypeError, KeyError):
                        raise error(503, "storage_envelope_invalid") from None
                    if kid not in self.keys.keys:
                        raise error(503, "storage_key_unavailable")
        stat = self.path.stat()
        self._file_identity = (stat.st_dev, stat.st_ino)

    @contextmanager
    def transaction(self, *, check_receipt=True):
        try:
            if hasattr(self, "_file_identity"):
                stat = self.path.stat()
                if (stat.st_dev, stat.st_ino) != self._file_identity:
                    raise error(503, "state_store_replaced")
            with connect(self.path) as db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE")
                if check_receipt and self._receipt_ready and not self._receipt_matches(db):
                    raise error(503, "state_recovery_required")
                yield db
        except (sqlite3.Error, OSError):
            raise error(503, "state_store_unavailable") from None

    def _receipt_value(self, db):
        return {row["key"]: row["value"] for row in db.execute(
            "SELECT key,value FROM managed_meta WHERE key IN ('store_id','generation','head')")}

    def _receipt_matches(self, db):
        if self.receipt_path is None or not self.receipt_path.exists():
            return False
        try:
            stored = self.keys.open(self.receipt_path.read_text(encoding="utf-8"), "managed-receipt/v1")
            return stored == self._receipt_value(db)
        except (OSError, ApiError):
            return False

    def _persist_receipt(self, db):
        if self.receipt_path is None:
            return
        text = self.keys.seal(self._receipt_value(db), "managed-receipt/v1")
        temporary = self.receipt_path.with_name(self.receipt_path.name + "." + secrets.token_hex(8))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.receipt_path)
        if os.name == "nt":  # a directory cannot be opened for fsync; the rename is already durable
            return
        directory = os.open(self.receipt_path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _receipt_sync(self, db):
        if self.receipt_path is None:
            return
        current = self._receipt_value(db)
        generation = int(current["generation"]) + 1
        head = self.keys.fingerprint([current["head"], generation, secrets.token_hex(24)])
        db.execute("UPDATE managed_meta SET value=? WHERE key='generation'", (str(generation),))
        db.execute("UPDATE managed_meta SET value=? WHERE key='head'", (head,))
        self._persist_receipt(db)

    def _scope(self, tenant, cid, suffix):
        return canonical([tenant, cid, suffix])

    def _audit(self, db, tenant, cid, event):
        db.execute("INSERT INTO managed_audit(tenant,conversation,event,timestamp) VALUES (?,?,?,?)",
                   (tenant, cid, event, self.clock()))

    def _row(self, db, tenant, cid, *, usable=True):
        if db.execute("SELECT value FROM managed_meta WHERE key='quarantined'").fetchone()[0] != "0":
            raise error(503, "state_recovery_required")
        row = db.execute("SELECT * FROM conversations WHERE tenant=? AND id=?", (tenant, cid)).fetchone()
        if row is None:
            raise error(404, "not_found")
        if usable:
            if row["lifecycle"] == "deleted" or row["expires"] <= self.clock():
                raise error(410, "conversation_deleted")
            if row["lifecycle"] != "active":
                raise error(409, "conversation_revoked")
        return dict(row)

    def _snapshot(self, row):
        data = self.keys.open(row["payload"], self._scope(row["tenant"], row["id"], f"snapshot/{row['revision']}"))
        try:
            if data["state_schema"] != 1 or data["state"]["turn_number"] != row["turn"]:
                raise ValueError("state identity")
            ConversationState.from_dict(data["state"])
            context = data["state"]["session_context"]
            total = context.get("prior_flags_total", 0)
            if isinstance(total, bool) or not isinstance(total, int) or total < 0 or context.get("prior_flags"):
                raise ValueError("archive identity")
            for item in context.get("active_concerns", []):
                if not isinstance(item, dict) or item.get("category") not in escalation.TIER_BY_CATEGORY:
                    raise ValueError("unknown concern")
                concern = escalation.from_dict(item)
                if (not math.isfinite(concern.score) or not math.isfinite(concern.peak_score)
                        or concern.score < 0 or concern.peak_score < 0 or concern.first_turn < 1
                        or concern.first_turn > row["turn"] or concern.pending_turns < 0 or concern.clean_runs < 0):
                    raise ValueError("invalid concern")
            tail = data["tail"]
            if not isinstance(tail, list) or len(tail) % 2 or len(tail) > data["profile"]["window_size"]:
                raise ValueError("invalid tail")
            for n in range(0, len(tail), 2):
                turn = row["turn"] - len(tail) // 2 + n // 2 + 1
                if (tail[n]["role"] != "user" or tail[n + 1]["role"] != "assistant"
                        or tail[n]["turn"] != turn or tail[n + 1]["turn"] != turn
                        or any(not isinstance(entry["content"], str) or not entry["content"].strip()
                               or len(entry["content"]) > 20_000
                               for entry in tail[n:n + 2])):
                    raise ValueError("invalid tail turn")
            return data
        except (KeyError, ValueError, TypeError, AttributeError, IndexError):
            raise error(409, "state_recovery_required") from None

    def _public(self, row, data, status="ok"):
        return {"conversation_id": row["id"], "revision": row["revision"], "completed_turn": row["turn"],
                "state_ref": data["state_ref"], "state_status": status, "state_expires_at": None,
                "retention_policy_id": data["retention_policy_id"], "retain_until": row["expires"],
                "last_assessed_at": row["assessed"]}

    def _key(self, db, tenant, scope, key, fingerprint, target=None):
        key = self.keys.fingerprint([tenant, scope, key])
        row = db.execute("SELECT * FROM request_keys WHERE tenant=? AND scope=? AND key=?", (tenant, scope, key)).fetchone()
        if row:
            if row["fingerprint"] != fingerprint:
                raise error(409, "idempotency_conflict")
            return row["target"]
        if target is not None:
            db.execute("INSERT INTO request_keys VALUES (?,?,?,?,?)", (tenant, scope, key, fingerprint, target))
        return None

    def create(self, tenant, operator_ref, key, profile, user_ref=None):
        fingerprint = self.keys.fingerprint([operator_ref, profile, user_ref])
        with self.transaction() as db:
            if db.execute("SELECT value FROM managed_meta WHERE key='quarantined'").fetchone()[0] != "0":
                raise error(503, "state_recovery_required")
            target = self._key(db, tenant, "create", key, fingerprint)
            ref = self.keys.fingerprint([tenant, operator_ref])
            row = db.execute("SELECT * FROM conversations WHERE tenant=? AND operator_ref=?", (tenant, ref)).fetchone()
            if target or row:
                row = self._row(db, tenant, target or row["id"])
                data = self._snapshot(row)
                if data["creation_fingerprint"] != fingerprint:
                    raise error(409, "conversation_conflict")
                self._key(db, tenant, "create", key, fingerprint, row["id"])
                # Creation retries never expose a stale state reference.
                return self._public(row, data, "new" if row["turn"] == 0 else "ok")
            cid = "c_" + secrets.token_urlsafe(24)
            now = self.clock()
            data = {"state_schema": 1, "state": ConversationState().to_dict(), "tail": [], "profile": profile,
                    "state_ref": "s_" + secrets.token_urlsafe(32), "user_ref": user_ref,
                    "creation_fingerprint": fingerprint, "retention_policy_id": self.retention.policy_id}
            db.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (tenant, cid, ref, 0, 0, "active", now, now + self.retention.conversation_s, None, None,
                        self.keys.seal(data, self._scope(tenant, cid, "snapshot/0"))))
            self._key(db, tenant, "create", key, fingerprint, cid)
            self._audit(db, tenant, cid, "created")
            self._receipt_sync(db)
            return self._public(self._row(db, tenant, cid), data, "new")

    def import_legacy(self, tenant, operator_ref, key, profile, user_ref, state, tail, provenance):
        """Atomic, attested legacy import; signed tokens alone grant no authority."""
        if not isinstance(state, ConversationState) or state.turn_number < 1 or not isinstance(provenance, dict):
            raise error(422, "invalid_import")
        fingerprint = self.keys.fingerprint([operator_ref, profile, user_ref, state.to_dict(), tail, provenance])
        with self.transaction() as db:
            closed_scope = self.keys.fingerprint(["legacy-import-closed", tenant])
            if db.execute("SELECT 1 FROM closed_import_tenants WHERE tenant=?", (closed_scope,)).fetchone():
                raise error(409, "legacy_import_closed")
            if db.execute("SELECT value FROM managed_meta WHERE key='quarantined'").fetchone()[0] != "0":
                raise error(503, "state_recovery_required")
            target = self._key(db, tenant, "import", key, fingerprint)
            if target:
                row = self._row(db, tenant, target)
                data = self._snapshot(row)
                return self._public(row, data, "recovered")
            operator_digest = self.keys.fingerprint([tenant, operator_ref])
            if db.execute("SELECT 1 FROM conversations WHERE tenant=? AND operator_ref=?",
                          (tenant, operator_digest)).fetchone():
                raise error(409, "conversation_conflict")
            if len(tail) % 2 or len(tail) > profile["window_size"]:
                raise error(422, "invalid_import_tail")
            cid = "c_" + secrets.token_urlsafe(24)
            state = ConversationState.from_dict(state.to_dict())
            flags = list(state.session_context.get("prior_flags", []))
            state.session_context["prior_flags"] = []
            state.session_context["prior_flags_total"] = len(flags)
            start = state.turn_number - len(tail) // 2 + 1
            indexed_tail = [{**message, "turn": start + n // 2} for n, message in enumerate(tail)]
            now = self.clock()
            data = {"state_schema": 1, "state": state.to_dict(), "tail": indexed_tail, "profile": profile,
                    "state_ref": "s_" + secrets.token_urlsafe(32), "user_ref": user_ref,
                    "creation_fingerprint": fingerprint, "retention_policy_id": self.retention.policy_id,
                    "import_provenance": provenance}
            db.execute("INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (tenant, cid, operator_digest, 0, state.turn_number, "active", now,
                        now + self.retention.conversation_s, None, now,
                        self.keys.seal(data, self._scope(tenant, cid, "snapshot/0"))))
            for index, flag in enumerate(flags, 1):
                db.execute("INSERT INTO concern_archive VALUES (?,?,?,?)",
                           (tenant, cid, index, self.keys.seal(flag, self._scope(tenant, cid, f"flag/{index}"))))
            self._snapshot(self._row(db, tenant, cid))
            self._key(db, tenant, "import", key, fingerprint, cid)
            self._audit(db, tenant, cid, "legacy_imported")
            self._receipt_sync(db)
            return self._public(self._row(db, tenant, cid), data, "recovered")

    def get(self, tenant, cid, *, allow_revoked=False):
        with self.transaction() as db:
            row = self._row(db, tenant, cid, usable=not allow_revoked)
            if row["lifecycle"] == "deleted" or row["expires"] <= self.clock():
                raise error(410, "conversation_deleted")
            data = self._snapshot(row)
            return {**self._public(row, data), **data}

    def archived_flags(self, tenant, cid, *, start=1, limit=100):
        """Scoped lossless archive for authorized internal audit/L3 consumers."""
        if (isinstance(start, bool) or not isinstance(start, int) or start < 1
                or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100):
            raise error(422, "invalid_archive_range")
        with self.transaction() as db:
            row = self._row(db, tenant, cid, usable=False)
            if row["lifecycle"] == "deleted":
                raise error(410, "conversation_deleted")
            entries = db.execute("SELECT number,payload FROM concern_archive WHERE tenant=? AND conversation=? "
                                 "AND number>=? ORDER BY number LIMIT ?", (tenant, cid, start, limit)).fetchall()
            return [{"number": entry["number"], "flag": self.keys.open(
                entry["payload"], self._scope(tenant, cid, f"flag/{entry['number']}"))} for entry in entries]

    def _operation(self, db, tenant, cid, oid):
        row = db.execute("SELECT * FROM operations WHERE tenant=? AND conversation=? AND id=?", (tenant, cid, oid)).fetchone()
        if row is None:
            raise error(404, "not_found")
        row = dict(row)
        if row["status"] == "complete" and row["finished"] + self.retention.response_s <= self.clock():
            raise error(410, "result_unavailable")
        if row["payload"] is None or (row["status"] != "complete" and row["created"] + self.retention.checkpoint_s <= self.clock()):
            raise error(409, "state_recovery_required")
        return {**row, **self.keys.open(row["payload"], self._scope(tenant, cid, f"operation/{oid}"))}

    def operation(self, tenant, cid, oid):
        with self.transaction() as db:
            self._row(db, tenant, cid)
            return self._operation(db, tenant, cid, oid)

    def _write_op(self, db, op):
        data = {name: op.get(name) for name in ("request", "stages", "response", "error", "retry_keys", "diagnostics")}
        db.execute("UPDATE operations SET status=?,fence=?,lease=?,finished=?,payload=? WHERE tenant=? AND conversation=? AND id=?",
                   (op["status"], op["fence"], op["lease"], op.get("finished"),
                    self.keys.seal(data, self._scope(op["tenant"], op["conversation"], f"operation/{op['id']}")),
                   op["tenant"], op["conversation"], op["id"]))
        self._receipt_sync(db)

    def reserve(self, tenant, cid, key, exchange, revision, reference, request):
        fingerprint = self.keys.fingerprint([revision, reference, exchange, request])
        with self.transaction() as db:
            row = self._row(db, tenant, cid)
            oid = self._key(db, tenant, cid, key, fingerprint)
            existing = db.execute("SELECT id,fingerprint FROM operations WHERE tenant=? AND conversation=? AND exchange_id=?",
                                  (tenant, cid, self.keys.fingerprint(exchange))).fetchone()
            if oid or existing:
                if existing and existing["fingerprint"] != fingerprint:
                    raise error(409, "exchange_conflict")
                op = self._operation(db, tenant, cid, oid or existing["id"])
                self._key(db, tenant, cid, key, fingerprint, op["id"])
                return {**op, "acquired": False}
            data = self._snapshot(row)
            if revision != row["revision"] or reference != data["state_ref"]:
                raise error(409, "state_conflict")
            if db.execute("SELECT 1 FROM operations WHERE tenant=? AND conversation=? AND status!='complete'", (tenant, cid)).fetchone():
                raise error(409, "conversation_busy")
            count = db.execute("SELECT count(*) FROM operations WHERE tenant=? AND status='running' AND lease>?",
                               (tenant, self.clock())).fetchone()[0]
            if count >= self.max_pending:
                raise error(429, "concurrency_limit")
            oid = "op_" + secrets.token_urlsafe(24)
            now = self.clock()
            payload = {"request": request, "stages": {}, "response": None, "error": None,
                       "retry_keys": {}, "diagnostics": []}
            db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (tenant, cid, oid, self.keys.fingerprint(exchange), fingerprint, revision, "running", 1,
                        now + self.lease_s, now, None,
                        self.keys.seal(payload, self._scope(tenant, cid, f"operation/{oid}"))))
            self._key(db, tenant, cid, key, fingerprint, oid)
            self._audit(db, tenant, cid, "reserved")
            self._receipt_sync(db)
            return {**self._operation(db, tenant, cid, oid), "acquired": True}

    def _owned(self, db, tenant, cid, oid, fence):
        row = self._row(db, tenant, cid)
        op = self._operation(db, tenant, cid, oid)
        if op["status"] != "running" or op["fence"] != fence or op["parent"] != row["revision"] or op["lease"] <= self.clock():
            raise error(409, "operation_fenced")
        return row, op

    def start_stage(self, tenant, cid, oid, fence, stage):
        with self.transaction() as db:
            _, op = self._owned(db, tenant, cid, oid, fence)
            if op["stages"].get(stage, {}).get("status") == "success":
                return op["stages"][stage]["result"]
            if self.max_provider_stages_per_day is not None:
                day = int(self.clock() // 86400)
                row = db.execute("SELECT count FROM provider_budget WHERE tenant=? AND day=?", (tenant, day)).fetchone()
                if row and row["count"] >= self.max_provider_stages_per_day:
                    raise error(429, "provider_budget_exceeded")
                db.execute("INSERT INTO provider_budget VALUES (?,?,1) ON CONFLICT(tenant,day) "
                           "DO UPDATE SET count=count+1", (tenant, day))
            op["stages"][stage] = {"status": "dispatched"}
            op["lease"] = self.clock() + self.lease_s
            self._write_op(db, op)
            return None

    def save_stage(self, tenant, cid, oid, fence, stage, result):
        if len(canonical(result).encode()) > 1_048_576:
            raise error(413, "stage_result_too_large")
        with self.transaction() as db:
            _, op = self._owned(db, tenant, cid, oid, fence)
            if op["stages"].get(stage, {}).get("status") == "success":
                raise error(409, "stage_already_completed")
            op["stages"][stage] = {"status": "success", "result": result}
            self._write_op(db, op)

    def fail_stage(self, tenant, cid, oid, fence, stage, *, uncertain=False):
        with self.transaction() as db:
            _, op = self._owned(db, tenant, cid, oid, fence)
            if op["stages"].get(stage, {}).get("status") == "success":
                raise error(409, "stage_already_completed")
            op["stages"][stage] = {"status": "uncertain" if uncertain else "failed"}
            self._write_op(db, op)

    def pause(self, tenant, cid, oid, fence, *, response=None, failure=None, diagnostics=None):
        with self.transaction() as db:
            _, op = self._owned(db, tenant, cid, oid, fence)
            op.update(status="paused", response=response, error=failure)
            op["diagnostics"].append(diagnostics or {})
            self._write_op(db, op)
            self._audit(db, tenant, cid, "paused")

    def retry(self, tenant, cid, oid, key, *, allow_uncertain=False):
        with self.transaction() as db:
            self._row(db, tenant, cid)
            op = self._operation(db, tenant, cid, oid)
            fingerprint = self.keys.fingerprint([oid, allow_uncertain])
            prior = self._key(db, tenant, f"retry/{cid}", key, fingerprint)
            if prior or op["status"] == "complete":
                return {**op, "acquired": False}
            if any(s["status"] == "uncertain" for s in op["stages"].values()) and not allow_uncertain:
                raise error(409, "execution_uncertain")
            if op["status"] == "running":
                if op["lease"] > self.clock():
                    raise error(409, "conversation_busy")
                if any(s["status"] == "dispatched" for s in op["stages"].values()) and not allow_uncertain:
                    raise error(409, "execution_uncertain")
            if op["status"] == "paused" and any(s["status"] == "dispatched" for s in op["stages"].values()) and not allow_uncertain:
                raise error(409, "execution_uncertain")
            op.update(status="running", fence=op["fence"] + 1, lease=self.clock() + self.lease_s,
                      error=None, response=None)
            self._key(db, tenant, f"retry/{cid}", key, fingerprint, oid)
            self._write_op(db, op)
            self._audit(db, tenant, cid, "retry_uncertain" if allow_uncertain else "retry")
            return {**op, "acquired": True}

    def retire_pending(self, tenant, cid, oid, *, attested_discontinuity=False):
        if attested_discontinuity is not True:
            raise error(409, "discontinuity_attestation_required")
        with self.transaction() as db:
            self._row(db, tenant, cid)
            op = self._operation(db, tenant, cid, oid)
            if op["status"] == "complete":
                raise error(409, "operation_completed")
            op.update(status="complete", fence=op["fence"] + 1, finished=self.clock(), response=None,
                      error={"status": 409, "code": "operation_retired", "message": "Operation retired for reviewed migration."})
            self._write_op(db, op)
            self._audit(db, tenant, cid, "operation_retired")

    def commit(self, tenant, cid, oid, fence, state, tail, response):
        with self.transaction() as db:
            row, op = self._owned(db, tenant, cid, oid, fence)
            data = self._snapshot(row)
            if state.turn_number != row["turn"] + 1:
                raise error(409, "state_conflict")
            state = ConversationState.from_dict(state.to_dict())
            count = data["state"]["session_context"].get("prior_flags_total", 0)
            for flag in state.session_context.get("prior_flags", []):
                count += 1
                db.execute("INSERT INTO concern_archive VALUES (?,?,?,?)",
                           (tenant, cid, count, self.keys.seal(flag, self._scope(tenant, cid, f"flag/{count}"))))
            state.session_context["prior_flags"] = []
            state.session_context["prior_flags_total"] = count
            if len(tail) % 2 or len(tail) > data["profile"]["window_size"]:
                raise error(409, "state_recovery_required")
            start = state.turn_number - len(tail) // 2 + 1
            indexed_tail = [{**message, "turn": start + n // 2} for n, message in enumerate(tail)]
            data.update(state=state.to_dict(), tail=indexed_tail, state_ref="s_" + secrets.token_urlsafe(32))
            row.update(revision=row["revision"] + 1, turn=state.turn_number, assessed=self.clock())
            db.execute("UPDATE conversations SET revision=?,turn=?,assessed=?,payload=? WHERE tenant=? AND id=? AND revision=?",
                       (row["revision"], row["turn"], row["assessed"],
                        self.keys.seal(data, self._scope(tenant, cid, f"snapshot/{row['revision']}")), tenant, cid, op["parent"]))
            response = {**response, **self._public(row, data), "state_advanced": True, "operation_id": oid}
            op.update(status="complete", finished=self.clock(), response=response, request=None, stages={})
            self._write_op(db, op)
            self._audit(db, tenant, cid, "committed")
            return response

    def revoke(self, tenant, cid):
        with self.transaction() as db:
            row = self._row(db, tenant, cid, usable=False)
            if row["lifecycle"] == "deleted":
                raise error(410, "conversation_deleted")
            db.execute("UPDATE conversations SET lifecycle='revoked' WHERE tenant=? AND id=?", (tenant, cid))
            db.execute("UPDATE operations SET fence=fence+1 WHERE tenant=? AND conversation=?", (tenant, cid))
            self._audit(db, tenant, cid, "revoked")
            self._receipt_sync(db)

    def _delete(self, db, tenant, cid):
        # A legacy token has no authoritative ownership/latestness. Once this
        # tenant deletes managed content, its import window closes permanently.
        db.execute("INSERT OR IGNORE INTO closed_import_tenants VALUES (?)",
                   (self.keys.fingerprint(["legacy-import-closed", tenant]),))
        db.execute("UPDATE conversations SET lifecycle='deleted',payload=NULL,deleted=? WHERE tenant=? AND id=?",
                   (self.clock(), tenant, cid))
        db.execute("DELETE FROM operations WHERE tenant=? AND conversation=?", (tenant, cid))
        db.execute("DELETE FROM concern_archive WHERE tenant=? AND conversation=?", (tenant, cid))
        db.execute("DELETE FROM request_keys WHERE tenant=? AND (scope=? OR scope=?)", (tenant, cid, f"retry/{cid}"))
        self._audit(db, tenant, cid, "deleted")
        self._receipt_sync(db)

    def delete(self, tenant, cid):
        with self.transaction() as db:
            row = self._row(db, tenant, cid, usable=False)
            if row["lifecycle"] != "deleted":
                self._delete(db, tenant, cid)

    def purge(self):
        with self.transaction() as db:
            now = self.clock()
            for row in db.execute("SELECT tenant,id FROM conversations WHERE expires<=? AND lifecycle!='deleted'", (now,)).fetchall():
                self._delete(db, row["tenant"], row["id"])
            db.execute("UPDATE operations SET payload=NULL WHERE (status='complete' AND finished<=?) OR (status!='complete' AND created<=?)",
                       (now - self.retention.response_s, now - self.retention.checkpoint_s))
            for row in db.execute("SELECT tenant,id FROM conversations WHERE deleted<=?", (now - self.retention.tombstone_s,)).fetchall():
                db.execute("DELETE FROM request_keys WHERE tenant=? AND target=?", (row["tenant"], row["id"]))
                db.execute("DELETE FROM conversations WHERE tenant=? AND id=?", (row["tenant"], row["id"]))
            db.execute("DELETE FROM managed_audit WHERE timestamp<=?", (now - self.retention.audit_s,))
            db.execute("DELETE FROM tenant_admission WHERE period<?", (int(now // 60) - 1,))
            db.execute("DELETE FROM provider_budget WHERE day<?", (int(now // 86400) - 1,))
            self._receipt_sync(db)

    def migrate_profile(self, tenant, cid, revision, reference, new_profile, *, verified_tail=None,
                        context_attested_by=None):
        """Explicit compatible migration; caller must review semantic compatibility."""
        if not isinstance(new_profile, dict) or not new_profile:
            raise error(422, "invalid_profile")
        with self.transaction() as db:
            row = self._row(db, tenant, cid)
            data = self._snapshot(row)
            if row["revision"] != revision or data["state_ref"] != reference:
                raise error(409, "state_conflict")
            if db.execute("SELECT 1 FROM operations WHERE tenant=? AND conversation=? AND status!='complete'",
                          (tenant, cid)).fetchone():
                raise error(409, "conversation_busy")
            new_window = new_profile.get("window_size")
            if isinstance(new_window, bool) or not isinstance(new_window, int) or not 2 <= new_window <= 50:
                raise error(422, "invalid_profile")
            required = min(row["turn"], new_window // 2)
            if len(data["tail"]) < 2 * required:
                if not context_attested_by or not isinstance(verified_tail, list) or not data["tail"]:
                    raise error(409, "verified_context_required")
                if len(verified_tail) != 2 * required:
                    raise error(422, "invalid_verified_context")
                existing = [{"role": item["role"], "content": item["content"]} for item in data["tail"]]
                if verified_tail[-len(existing):] != existing:
                    raise error(409, "verified_context_mismatch")
                start = row["turn"] - required + 1
                data["tail"] = [{**message, "turn": start + n // 2}
                                for n, message in enumerate(verified_tail)]
                data["migration_provenance"] = {"context_attested_by": context_attested_by,
                                                "trusted_overlap_exchanges": len(existing) // 2}
            elif verified_tail is not None:
                raise error(422, "verified_context_unneeded")
            else:
                data["tail"] = data["tail"][-2 * (new_window // 2):]
            data.update(profile=new_profile, state_ref="s_" + secrets.token_urlsafe(32))
            row["revision"] += 1
            db.execute("UPDATE conversations SET revision=?,payload=? WHERE tenant=? AND id=?",
                       (row["revision"], self.keys.seal(data, self._scope(tenant, cid, f"snapshot/{row['revision']}")),
                        tenant, cid))
            self._snapshot(self._row(db, tenant, cid))
            self._audit(db, tenant, cid, "profile_migrated")
            self._receipt_sync(db)
            return self._public(row, data)

    def receipts(self):
        """Revision and state hashes for an independently protected acknowledgment file."""
        with self.transaction() as db:
            return {"ledger": self._receipt_value(db), "conversations": self._receipts_from(db)}

    def _receipts_from(self, db):
        receipts = {}
        for row in db.execute("SELECT * FROM conversations WHERE lifecycle!='deleted'").fetchall():
            row = dict(row)
            data = self._snapshot(row)
            receipts[row["id"]] = {"revision": row["revision"], "turn": row["turn"],
                                   "state_hash": self.keys.fingerprint([data["state_ref"], data["state"],
                                                                        data["tail"], data["profile"]])}
        return receipts

    def backup(self, path):
        """Consistent encrypted export; SQLite's point-in-time backup stays in memory."""
        destination = Path(path)
        if destination.exists():
            raise FileExistsError(destination)
        memory = sqlite3.connect(":memory:")
        memory.row_factory = sqlite3.Row
        try:
            with connect(self.path) as db:
                db.backup(memory)
            script = "\n".join(memory.iterdump())
            receipts = {"ledger": self._receipt_value(memory), "conversations": self._receipts_from(memory)}
            ciphertext = self.keys.seal({"sqlite_dump": script}, "managed-backup/v1")
        finally:
            memory.close()
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(ciphertext)
            output.flush()
            os.fsync(output.fileno())
        return {"path": str(destination), "receipts": receipts}

    @staticmethod
    def restore_backup(backup_path, target_path, keys):
        target = Path(target_path)
        if target.exists():
            raise FileExistsError(target)
        data = keys.open(Path(backup_path).read_text(encoding="utf-8"), "managed-backup/v1")
        script = data.get("sqlite_dump")
        if not isinstance(script, str):
            raise error(409, "state_recovery_required")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        db = sqlite3.connect(target)
        try:
            db.executescript(script)
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise error(409, "state_recovery_required")
            db.execute("UPDATE managed_meta SET value='1' WHERE key='quarantined'")
            db.commit()
        finally:
            db.close()

    def reconcile(self, acknowledged_revisions):
        """Keep restore unavailable until trusted external receipts match exactly."""
        if not isinstance(acknowledged_revisions, dict):
            raise error(422, "invalid_receipts")
        with self.transaction(check_receipt=False) as db:
            actual = {"ledger": self._receipt_value(db), "conversations": self._receipts_from(db)}
            if actual != acknowledged_revisions:
                raise error(409, "recovery_gap")
            db.execute("UPDATE managed_meta SET value='0' WHERE key='quarantined'")
            self._audit(db, "system", "*", "backup_reconciled")
            self._receipt_sync(db)

    def reencrypt(self):
        """Rewrite envelopes under the active key without advancing safety state."""
        count = 0
        with self.transaction() as db:
            specs = (
                ("conversations", "SELECT tenant,id,revision,payload FROM conversations WHERE payload IS NOT NULL",
                 lambda row: self._scope(row["tenant"], row["id"], f"snapshot/{row['revision']}"),
                 lambda row: (row["tenant"], row["id"])),
                ("operations", "SELECT tenant,conversation,id,payload FROM operations WHERE payload IS NOT NULL",
                 lambda row: self._scope(row["tenant"], row["conversation"], f"operation/{row['id']}"),
                 lambda row: (row["tenant"], row["conversation"], row["id"])),
                ("concern_archive", "SELECT tenant,conversation,number,payload FROM concern_archive",
                 lambda row: self._scope(row["tenant"], row["conversation"], f"flag/{row['number']}"),
                 lambda row: (row["tenant"], row["conversation"], row["number"])),
            )
            where = {"conversations": "tenant=? AND id=?", "operations": "tenant=? AND conversation=? AND id=?",
                     "concern_archive": "tenant=? AND conversation=? AND number=?"}
            for table, query, scope_for, identity_for in specs:
                for row in db.execute(query).fetchall():
                    if json.loads(row["payload"])["kid"] == self.keys.active:
                        continue
                    scope = scope_for(row)
                    plaintext = self.keys.open(row["payload"], scope)
                    db.execute(f"UPDATE {table} SET payload=? WHERE {where[table]}",
                               (self.keys.seal(plaintext, scope), *identity_for(row)))
                    count += 1
            self._persist_receipt(db)
            self._audit(db, "system", "*", "encryption_rotated")
        return count

    def health(self):
        try:
            with self.transaction() as db:
                quarantined = db.execute("SELECT value FROM managed_meta WHERE key='quarantined'").fetchone()[0] != "0"
                return {"status": "not_ready" if quarantined else "ok", "schema": 1}
        except ApiError:
            return {"status": "not_ready", "schema": 1}

    def admit(self, tenant, maximum, period_s=60):
        if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum < 1:
            raise ValueError("a positive tenant admission limit is required")
        slot = int(self.clock() // period_s)
        with self.transaction() as db:
            row = db.execute("SELECT period,count FROM tenant_admission WHERE tenant=?", (tenant,)).fetchone()
            if row and row["period"] == slot and row["count"] >= maximum:
                raise error(429, "rate_limit")
            db.execute("INSERT INTO tenant_admission VALUES (?,?,?) ON CONFLICT(tenant) DO UPDATE SET period=excluded.period,count=excluded.count",
                       (tenant, slot, row["count"] + 1 if row and row["period"] == slot else 1))
