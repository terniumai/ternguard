"""Offline managed-state maintenance. No model calls are made by this tool."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ternguard.api.server import build_app  # noqa: E402
from ternguard.api.service import _parse_messages  # noqa: E402
from ternguard.managed.config import load_crypto_config, load_store_config  # noqa: E402
from ternguard.managed.store import ConversationStore  # noqa: E402


def _private_json(path, data):
    target = Path(path)
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())


def _admin_service(config_path):
    # The normal startup path validates policy availability. It constructs
    # clients but this CLI never invokes classification/provider methods.
    environment = {**os.environ, "TERNGUARD_MANAGED_CONFIG": str(config_path)}
    app = build_app(environment)
    secret = os.environ.get("TERNGUARD_MANAGED_ADMIN_KEY", "")
    principal = app.managed_credentials.authenticate("Bearer " + secret)
    if principal is None:
        app.stop()
        raise ValueError("TERNGUARD_MANAGED_ADMIN_KEY must identify an admin principal")
    principal.require("admin")
    return app, principal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health")
    commands.add_parser("purge")
    commands.add_parser("reencrypt")
    backup = commands.add_parser("backup")
    backup.add_argument("--output", required=True, type=Path)
    restore = commands.add_parser("restore")
    restore.add_argument("--input", required=True, type=Path)
    restore.add_argument("--target", required=True, type=Path)
    reconcile = commands.add_parser("reconcile")
    reconcile.add_argument("--acknowledged-receipts", required=True, type=Path)
    migrate = commands.add_parser("migrate-profile")
    migrate.add_argument("--tenant", required=True)
    migrate.add_argument("--conversation", required=True)
    migrate.add_argument("--revision", required=True, type=int)
    migrate.add_argument("--state-ref", required=True)
    migrate.add_argument("--window-size", type=int)
    migrate.add_argument("--attest-compatible", action="store_true")
    migrate.add_argument("--verified-tail-file", type=Path)
    migrate.add_argument("--attest-verified-context", action="store_true")
    retire = commands.add_parser("retire-operation")
    retire.add_argument("--conversation", required=True)
    retire.add_argument("--operation", required=True)
    retire.add_argument("--attest-discontinuity", action="store_true")
    imp = commands.add_parser("import-legacy")
    imp.add_argument("--operator-ref", required=True)
    imp.add_argument("--idempotency-key", required=True)
    imp.add_argument("--token-file", required=True, type=Path)
    imp.add_argument("--tail-file", required=True, type=Path)
    imp.add_argument("--user-ref")
    imp.add_argument("--policy", default="grades_3_5")
    imp.add_argument("--window-size", type=int, default=10)
    imp.add_argument("--attest-latest", action="store_true")
    imp.add_argument("--quiesced", action="store_true")
    arguments = parser.parse_args()

    if arguments.command == "restore":
        _, keys, _ = load_crypto_config(arguments.config)
        ConversationStore.restore_backup(arguments.input, arguments.target, keys)
        output = {"status": "quarantined", "target": str(arguments.target)}
    elif arguments.command in ("import-legacy", "migrate-profile", "retire-operation"):
        app, principal = _admin_service(arguments.config)
        try:
            service = app.managed_service
            if arguments.command == "migrate-profile":
                if arguments.tenant != principal.tenant_id:
                    raise ValueError("requested tenant does not match the authenticated admin")
                if not arguments.attest_compatible:
                    raise ValueError("review and attest profile compatibility before migration")
                if arguments.verified_tail_file and not arguments.attest_verified_context:
                    raise ValueError("attest the additional verified context before migration")
                data = service._load(principal, arguments.conversation, "admin")
                profile = service._profile(data["profile"]["policy"],
                                           arguments.window_size or data["profile"]["window_size"])
                verified_tail = (_parse_messages(json.loads(arguments.verified_tail_file.read_text(encoding="utf-8")), service.base._limits)
                                 if arguments.verified_tail_file else None)
                output = service.store.migrate_profile(principal.tenant_id, arguments.conversation,
                                                       arguments.revision, arguments.state_ref, profile,
                                                       verified_tail=verified_tail,
                                                       context_attested_by=principal.principal_id if verified_tail else None)
            elif arguments.command == "retire-operation":
                service._load(principal, arguments.conversation, "admin")
                service.store.retire_pending(principal.tenant_id, arguments.conversation, arguments.operation,
                                             attested_discontinuity=arguments.attest_discontinuity)
                output = {"status": "retired", "operation_id": arguments.operation}
            else:
                token = arguments.token_file.read_text(encoding="utf-8").strip()
                tail = json.loads(arguments.tail_file.read_text(encoding="utf-8"))
                output = service.import_legacy(principal, arguments.operator_ref, arguments.idempotency_key,
                                               token, tail, attested_latest=arguments.attest_latest,
                                               quiesced=arguments.quiesced, user_ref=arguments.user_ref,
                                               policy=arguments.policy, window_size=arguments.window_size)
        finally:
            app.stop()
    else:
        store, _, _ = load_store_config(arguments.config)
        if arguments.command == "health":
            output = store.health()
        elif arguments.command == "purge":
            store.purge()
            output = {"status": "purged"}
        elif arguments.command == "reencrypt":
            output = {"rewritten_records": store.reencrypt()}
        elif arguments.command == "backup":
            output = store.backup(arguments.output)
            _private_json(str(arguments.output) + ".receipts.json", output["receipts"])
        else:
            receipts = json.loads(arguments.acknowledged_receipts.read_text(encoding="utf-8"))
            store.reconcile(receipts)
            output = {"status": "reconciled"}
    print(json.dumps(output, sort_keys=True))


if __name__ == "__main__":
    main()
