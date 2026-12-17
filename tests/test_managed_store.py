"""Managed conversation invariants, using real encrypted SQLite storage."""

import tempfile
import secrets
import unittest
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from cryptography.fernet import Fernet

from ternguard.api.service import ApiError
from ternguard.assessment.state import ConversationState
from ternguard.managed.store import ConversationStore, KeyRing, RetentionPolicy


def _reserve_process(path, key_material, retention, cid, reference, exchange, barrier, queue):
    # KeyRing holds Fernet objects, which newer cryptography releases cannot pickle.
    active, keys, fingerprint_key = key_material
    store = ConversationStore(path, KeyRing(active, keys, fingerprint_key=fingerprint_key), retention,
                              clock=lambda: 1000.0)
    barrier.wait()
    try:
        outcome = store.reserve("tenant-a", cid, exchange, exchange, 0, reference, {"text": exchange})
        queue.put(outcome["status"])
    except ApiError as failure:
        queue.put(failure.code)


class StoreFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state.sqlite"
        self.now = [1000.0]
        self.keys = KeyRing("one", {"one": Fernet.generate_key()}, fingerprint_key=secrets.token_bytes(32))
        self.retention = RetentionPolicy("test", 400 * 86400, 3600, 7200, 86400, 86400)
        self.store = self.open_store()
        self.created = self.store.create("tenant-a", "app-1", "create-1", {"policy": "test", "window_size": 10}, "user-1")
        self.cid = self.created["conversation_id"]

    def open_store(self, keys=None):
        return ConversationStore(self.path, keys or self.keys, self.retention, clock=lambda: self.now[0])

    def reserve(self, store=None, exchange="e1", key="k1", text="sensitive synthetic message"):
        return (store or self.store).reserve("tenant-a", self.cid, key, exchange,
                                             0, self.created["state_ref"], {"text": text})


class StoreTests(StoreFixture):
    def test_S01_S02_create_is_explicit_scoped_and_idempotent(self):
        same = self.store.create("tenant-a", "app-1", "create-1", {"policy": "test", "window_size": 10}, "user-1")
        self.assertEqual(self.created, same)
        with self.assertRaises(ApiError) as caught:
            self.store.get("tenant-b", self.cid)
        self.assertEqual(caught.exception.status, 404)
        other = self.store.create("tenant-a", "app-2", "create-2", {"policy": "test", "window_size": 10}, "user-1")
        self.assertNotEqual(self.cid, other["conversation_id"])

    def test_S12_S13_S27_two_connections_reserve_only_one_child(self):
        other = self.open_store()
        barrier = Barrier(2)

        def attempt(store, exchange):
            barrier.wait()
            try:
                return self.reserve(store, exchange, exchange)["status"]
            except ApiError as error:
                return error.code

        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(attempt, self.store, "e1")
            b = pool.submit(attempt, other, "e2")
            self.assertCountEqual([a.result(), b.result()], ["running", "conversation_busy"])

    def test_S27_separate_processes_reserve_only_one_child(self):
        context = multiprocessing.get_context("spawn")
        barrier, queue = context.Barrier(2), context.Queue()
        processes = [context.Process(target=_reserve_process,
                                     args=(self.path, (self.keys.active, self.keys.keys, self.keys.fingerprint_key),
                                           self.retention, self.cid,
                                           self.created["state_ref"], f"process-{n}", barrier, queue))
                     for n in range(2)]
        for process in processes:
            process.start()
        self.addCleanup(lambda: [process.terminate() for process in processes if process.is_alive()])
        outcomes = [queue.get(timeout=10) for _ in processes]
        for process in processes:
            process.join(timeout=10)
            self.assertEqual(process.exitcode, 0)
        self.assertCountEqual(outcomes, ["running", "conversation_busy"])

    def test_S10_S11_S28_commit_and_retry_are_atomic_and_persisted(self):
        op = self.reserve()
        state = ConversationState(turn_number=1)
        response = self.store.commit("tenant-a", self.cid, op["id"], op["fence"], state,
                                     [{"role": "user", "content": "private-tail"},
                                      {"role": "assistant", "content": "answer"}], {"status": "ok"})
        restarted = self.open_store()
        self.assertEqual(self.reserve(restarted)["response"], response)
        self.assertEqual(self.reserve(restarted, key="alternate-key")["response"], response)
        self.assertEqual(restarted.get("tenant-a", self.cid)["completed_turn"], 1)
        with self.assertRaises(ApiError) as caught:
            self.reserve(restarted, "other", "other")
        self.assertEqual(caught.exception.code, "state_conflict")
        for path in Path(self.temp.name).iterdir():
            self.assertNotIn(b"private-tail", path.read_bytes())
            self.assertNotIn(b"sensitive synthetic message", path.read_bytes())

    def test_S30_changed_idempotency_payload_is_rejected(self):
        self.reserve()
        with self.assertRaises(ApiError) as caught:
            self.reserve(text="different")
        self.assertEqual(caught.exception.code, "idempotency_conflict")
        with self.assertRaises(ApiError) as changed_key:
            self.reserve(key="another-key", text="different")
        self.assertEqual(changed_key.exception.code, "exchange_conflict")

    def test_S14_future_revision_is_rejected_without_reservation(self):
        with self.assertRaises(ApiError) as caught:
            self.store.reserve("tenant-a", self.cid, "future-key", "future-exchange", 2,
                               self.created["state_ref"], {"text": "synthetic"})
        self.assertEqual(caught.exception.code, "state_conflict")
        self.assertEqual(self.store.get("tenant-a", self.cid)["completed_turn"], 0)

    def test_S24_revoke_fences_inflight_commit(self):
        op = self.reserve()
        self.store.revoke("tenant-a", self.cid)
        with self.assertRaises(ApiError):
            self.store.commit("tenant-a", self.cid, op["id"], op["fence"],
                              ConversationState(turn_number=1), [], {})

    def test_S24_delete_fences_inflight_commit_and_removes_content(self):
        op = self.reserve()
        self.store.delete("tenant-a", self.cid)
        with self.assertRaises(ApiError):
            self.store.commit("tenant-a", self.cid, op["id"], op["fence"], ConversationState(turn_number=1), [], {})
        with self.assertRaises(ApiError) as caught:
            self.store.get("tenant-a", self.cid)
        self.assertEqual(caught.exception.status, 410)

    def test_S18_encryption_rotation_and_scope_binding(self):
        rotated = KeyRing("two", {"one": self.keys.keys["one"], "two": Fernet.generate_key()},
                          fingerprint_key=self.keys.fingerprint_key)
        store = self.open_store(rotated)
        self.assertEqual(store.get("tenant-a", self.cid)["completed_turn"], 0)
        token = self.keys.seal({"private": "data"}, "tenant-a/conversation-a")
        with self.assertRaises(ApiError) as caught:
            self.keys.open(token, "tenant-a/conversation-b")
        self.assertEqual(caught.exception.code, "state_recovery_required")

    def test_S31_expired_result_does_not_reopen_exchange(self):
        op = self.reserve()
        self.store.commit("tenant-a", self.cid, op["id"], op["fence"], ConversationState(turn_number=1), [], {})
        self.now[0] += 3601
        self.store.purge()
        with self.assertRaises(ApiError) as caught:
            self.reserve()
        self.assertEqual(caught.exception.code, "result_unavailable")

    def test_retention_requires_finite_positive_values(self):
        for seconds in (0, -1, float("inf"), float("nan"), True):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                RetentionPolicy("test", seconds, 1, 1, 1, 1)

    def test_S06_S09_expiry_never_creates_fresh_state(self):
        self.now[0] += self.retention.conversation_s + 1
        with self.assertRaises(ApiError) as caught:
            self.store.get("tenant-a", self.cid)
        self.assertEqual(caught.exception.status, 410)

    def test_S29_recovery_fences_uncertain_stage(self):
        op = self.reserve()
        self.store.start_stage("tenant-a", self.cid, op["id"], op["fence"], "l1_user")
        self.now[0] += 301
        resumed = self.store.retry("tenant-a", self.cid, op["id"], "retry-1", allow_uncertain=True)
        self.assertGreater(resumed["fence"], op["fence"])
        with self.assertRaises(ApiError):
            self.store.save_stage("tenant-a", self.cid, op["id"], op["fence"], "l1_user", {"result": "late"})

    def test_known_failure_retries_normally_but_uncertain_failure_needs_acknowledgment(self):
        op = self.reserve()
        self.store.start_stage("tenant-a", self.cid, op["id"], op["fence"], "l2_window")
        self.store.fail_stage("tenant-a", self.cid, op["id"], op["fence"], "l2_window", uncertain=False)
        self.store.pause("tenant-a", self.cid, op["id"], op["fence"], response={"status": "degraded"})
        resumed = self.store.retry("tenant-a", self.cid, op["id"], "retry-known")
        self.assertTrue(resumed["acquired"])
        self.store.start_stage("tenant-a", self.cid, op["id"], resumed["fence"], "l2_window")
        self.store.fail_stage("tenant-a", self.cid, op["id"], resumed["fence"], "l2_window", uncertain=True)
        self.store.pause("tenant-a", self.cid, op["id"], resumed["fence"], response={"status": "degraded"})
        with self.assertRaises(ApiError) as caught:
            self.store.retry("tenant-a", self.cid, op["id"], "retry-uncertain")
        self.assertEqual(caught.exception.code, "execution_uncertain")

    def test_wrong_fingerprint_key_cannot_open_existing_store(self):
        different = KeyRing("one", self.keys.keys, fingerprint_key=secrets.token_bytes(32))
        with self.assertRaises(ApiError) as caught:
            self.open_store(different)
        self.assertEqual(caught.exception.code, "state_key_mismatch")

    def test_tenant_admission_is_shared_across_connections(self):
        first = self.open_store()
        second = self.open_store()
        first.admit("tenant-a", 2, 60)
        second.admit("tenant-a", 2, 60)
        with self.assertRaises(ApiError) as caught:
            first.admit("tenant-a", 2, 60)
        self.assertEqual(caught.exception.status, 429)
        second.admit("tenant-b", 2, 60)
        self.now[0] += 61
        first.admit("tenant-a", 2, 60)

    def test_provider_budget_blocks_new_stage_before_dispatch(self):
        limited = ConversationStore(self.path, self.keys, self.retention, clock=lambda: self.now[0],
                                    max_provider_stages_per_day=2)
        op = self.reserve(limited)
        for name in ("l1_user", "l1_assistant"):
            limited.start_stage("tenant-a", self.cid, op["id"], op["fence"], name)
        with self.assertRaises(ApiError) as caught:
            limited.start_stage("tenant-a", self.cid, op["id"], op["fence"], "l2_turn")
        self.assertEqual((caught.exception.status, caught.exception.code), (429, "provider_budget_exceeded"))

    def test_corrupt_authenticated_concern_holds_instead_of_dropping_memory(self):
        from ternguard.core.sqlite import connect

        with connect(self.path) as db:
            row = db.execute("SELECT payload FROM conversations WHERE tenant=? AND id=?",
                             ("tenant-a", self.cid)).fetchone()
            scope = self.store._scope("tenant-a", self.cid, "snapshot/0")
            data = self.keys.open(row["payload"], scope)
            data["state"]["session_context"]["active_concerns"] = [{"category": "unknown_future_category", "score": 4}]
            db.execute("UPDATE conversations SET payload=? WHERE tenant=? AND id=?",
                       (self.keys.seal(data, scope), "tenant-a", self.cid))
        with self.assertRaises(ApiError) as caught:
            self.store.get("tenant-a", self.cid)
        self.assertEqual(caught.exception.code, "state_recovery_required")

    def test_migration_changes_revision_without_turn_or_memory(self):
        before = self.store.get("tenant-a", self.cid)
        migrated = self.store.migrate_profile("tenant-a", self.cid, before["revision"], before["state_ref"],
                                               {"policy": "test", "window_size": 10, "content": "new"})
        after = self.store.get("tenant-a", self.cid)
        self.assertEqual((migrated["revision"], migrated["completed_turn"]), (1, 0))
        self.assertEqual(before["state"], after["state"])
        self.assertNotEqual(before["state_ref"], after["state_ref"])
        with self.assertRaises(ApiError):
            self.reserve()

    def test_S32_restored_backup_stays_quarantined_until_receipts_reconciled(self):
        backup = Path(self.temp.name) / 'encrypted.backup'
        old_receipts = self.store.backup(backup)["receipts"]
        op = self.reserve()
        self.store.commit("tenant-a", self.cid, op["id"], op["fence"], ConversationState(turn_number=1), [], {})
        receipts = self.store.receipts()
        restored_path = Path(self.temp.name) / 'restored.sqlite'
        ConversationStore.restore_backup(backup, restored_path, self.keys)
        restored = ConversationStore(restored_path, self.keys, self.retention, clock=lambda: self.now[0])
        self.assertEqual(restored.health()['status'], 'not_ready')
        with self.assertRaises(ApiError):
            restored.get("tenant-a", self.cid)
        with self.assertRaises(ApiError):
            restored.reconcile(receipts)
        self.assertEqual(restored.health()['status'], 'not_ready')
        restored.reconcile(old_receipts)
        self.assertEqual(restored.health()['status'], 'ok')

    def test_reencrypt_allows_retiring_old_key_without_revision_change(self):
        rotated = KeyRing("two", {"one": self.keys.keys["one"], "two": Fernet.generate_key()},
                          fingerprint_key=self.keys.fingerprint_key)
        rotating_store = self.open_store(rotated)
        original = rotating_store.get("tenant-a", self.cid)
        self.assertGreater(rotating_store.reencrypt(), 0)
        retired = KeyRing("two", {"two": rotated.keys["two"]}, fingerprint_key=self.keys.fingerprint_key)
        clean_store = self.open_store(retired)
        self.assertEqual(clean_store.get("tenant-a", self.cid)["state_ref"], original["state_ref"])

    def test_old_storage_key_cannot_be_retired_before_reencryption(self):
        different = KeyRing("two", {"two": Fernet.generate_key()}, fingerprint_key=self.keys.fingerprint_key)
        with self.assertRaises(ApiError) as caught:
            self.open_store(different)
        self.assertEqual(caught.exception.code, "storage_key_unavailable")

    def test_recovery_receipt_barrier_detects_rollback_or_ambiguous_commit(self):
        path = Path(self.temp.name) / 'guarded.sqlite'
        receipt = Path(self.temp.name) / 'independent' / 'receipt'
        guarded = ConversationStore(path, self.keys, self.retention, clock=lambda: self.now[0], receipt_path=receipt)
        guarded.create("tenant-a", "app-guarded", "create-guarded", {"policy": "test", "window_size": 10})
        self.assertEqual(guarded.health()["status"], "ok")
        with self.assertRaises(RuntimeError):
            with guarded.transaction() as db:
                guarded._receipt_sync(db)
                raise RuntimeError("synthetic DB commit failure")
        self.assertEqual(guarded.health()["status"], "not_ready")
        reopened = ConversationStore(path, self.keys, self.retention, clock=lambda: self.now[0], receipt_path=receipt)
        self.assertEqual(reopened.health()["status"], "not_ready")

    def test_prior_flags_are_archived_losslessly_without_hot_state_growth(self):
        op = self.reserve()
        state = ConversationState(turn_number=1)
        flag = {"category": "self_harm", "severity": "HIGH", "summary": "synthetic"}
        state.session_context["prior_flags"] = [flag]
        self.store.commit("tenant-a", self.cid, op["id"], op["fence"], state, [], {})
        hot = self.store.get("tenant-a", self.cid)["state"]["session_context"]
        self.assertEqual((hot["prior_flags_total"], hot["prior_flags"]), (1, []))
        self.assertEqual(self.store.archived_flags("tenant-a", self.cid), [{"number": 1, "flag": flag}])

    def test_S23_missing_state_file_is_an_outage_not_a_fresh_conversation(self):
        self.path.rename(self.path.with_suffix('.moved'))
        with self.assertRaises(ApiError) as caught:
            self.store.get("tenant-a", self.cid)
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "state_store_unavailable"))

    def test_S24_delete_closes_legacy_import_for_tenant(self):
        self.store.delete("tenant-a", self.cid)
        with self.assertRaises(ApiError) as caught:
            self.store.import_legacy("tenant-a", "app-1", "import-1", {"policy": "test", "window_size": 10},
                                     "user-1", ConversationState(turn_number=1), [], {"attested": True})
        self.assertEqual(caught.exception.code, "legacy_import_closed")
