"""Production gate for managed-state storage and scoped credentials."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from .identity import Principal
from .service import ManagedModerationService
from .store import ConversationStore, KeyRing, RetentionPolicy
from .transport import Credentials

# NTFS controls access with ACLs; Python reports every Windows file as readable by group and others.
POSIX_MODES = os.name != "nt"


def load_crypto_config(path):
    path = Path(path)
    if POSIX_MODES and path.stat().st_mode & 0o077:
        raise ValueError("managed configuration must be readable only by its owner")
    config = json.loads(path.read_text(encoding="utf-8"))
    required = {"database_path", "recovery_receipts_path", "active_kid", "encryption_keys", "fingerprint_key",
                "principals", "retention", "max_provider_stages_per_day"}
    if not isinstance(config, dict) or not required <= config.keys():
        raise ValueError("managed mode requires storage, scoped credentials, keys, and finite retention")
    try:
        retention = RetentionPolicy(**config["retention"])
    except (TypeError, ValueError) as exc:
        raise ValueError("managed retention must define every finite lifecycle duration") from exc
    key = base64.urlsafe_b64decode(config["fingerprint_key"] + "===")
    ring = KeyRing(config["active_kid"], {kid: val.encode() for kid, val in config["encryption_keys"].items()},
                   fingerprint_key=key)
    return config, ring, retention


def load_store_config(path):
    config, ring, retention = load_crypto_config(path)
    database_path = Path(config["database_path"])
    receipt_path = Path(config["recovery_receipts_path"])
    if not database_path.is_absolute() or not receipt_path.is_absolute() or database_path.parent == receipt_path.parent:
        raise ValueError("managed database and independent receipt paths must be absolute and in different directories")
    marker = database_path.with_name(database_path.name + ".established")
    if not database_path.exists() and config.get("bootstrap_new_store") is not True:
        raise ValueError("managed database is missing; explicit bootstrap or recovery is required")
    if not database_path.exists() and marker.exists():
        raise ValueError("managed database disappeared after bootstrap; recovery is required")
    principal_entries = {}
    for entry in config["principals"]:
        api_key = entry["key"]
        if not isinstance(api_key, str) or len(api_key) < 32 or api_key in principal_entries:
            raise ValueError("managed credentials must be unique and at least 32 characters")
        principal_entries[api_key] = Principal(entry["tenant_id"], entry["principal_id"],
                                              frozenset(entry["permissions"]),
                                              frozenset(entry["user_refs"]) if "user_refs" in entry else None,
                                              entry.get("allow_legacy_l2", False))
    credentials = Credentials(principal_entries)
    store = ConversationStore(database_path, ring, retention,
                              lease_s=config.get("lease_s", 300),
                              max_pending_per_tenant=config.get("max_pending_per_tenant", 32),
                              receipt_path=receipt_path,
                              max_provider_stages_per_day=config["max_provider_stages_per_day"])
    if not marker.exists():
        marker.write_text("established\n", encoding="utf-8")
        marker.chmod(0o600)
    return store, credentials, config


def load_managed_config(path, base):
    store, credentials, config = load_store_config(path)
    return ManagedModerationService(base, store, stage_timeout_s=config.get("stage_timeout_s", 60),
                                    max_requests_per_minute=config.get("max_requests_per_minute", 120),
                                    allow_legacy_import=config.get("allow_legacy_import", False),
                                    purge_interval_s=config.get("purge_interval_s", 3600)), credentials
