"""Offline v2 acceptance tests through real analyzers and encrypted storage."""

import asyncio
import json
from dataclasses import replace

from ternguard.api.service import ApiError, ModerationService
from ternguard.managed.identity import Principal
from ternguard.managed.service import ManagedModerationService
from tests.test_managed_store import StoreFixture
from tests.test_moderation_service import FakeL1Backend, FakeL2Backend, KEY, NOW, CONCERN, turn_reply, window_reply


class ManagedServiceTests(StoreFixture):
    def setUp(self):
        super().setUp()
        self.l1, self.l2 = FakeL1Backend(), FakeL2Backend()
        self.base = ModerationService(state_key=KEY, l1_backend=self.l1, l2_backend=self.l2, clock=lambda: NOW)
        self.service = ManagedModerationService(self.base, self.store, allow_legacy_import=True)
        self.principal = Principal("tenant-a", "operator", frozenset({"create", "read", "moderate", "retry", "admin", "advisory"}))
        self.created = self.service.create(self.principal, {"operator_conversation_ref": "managed-app-1"}, "managed-create")
        self.cid = self.created["conversation_id"]

    def request(self, state=None, exchange="e1", text="ordinary question"):
        state = state or self.created
        return {"exchange_id": exchange, "expected_revision": state["revision"], "state_ref": state["state_ref"],
                "messages": [{"role": "user", "content": text}, {"role": "assistant", "content": "ordinary answer"}]}

    def moderate(self, body=None, key="submit"):
        return asyncio.run(self.service.moderate(self.principal, self.cid, body or self.request(), key))

    def test_S03_S11_identical_retry_never_calls_models_again(self):
        first = self.moderate()
        self.l1.error = RuntimeError("must not call")
        self.l2.turns.append(RuntimeError("must not call"))
        second = self.moderate()
        self.assertEqual(first, second)
        self.assertEqual((first["completed_turn"], first["state_advanced"], first["status"]), (1, True, "ok"))

    def test_S07_missing_state_rejects_before_models(self):
        self.l1.error = RuntimeError("must not call")
        body = self.request()
        del body["state_ref"]
        with self.assertRaises(ApiError) as caught:
            self.moderate(body)
        self.assertEqual(caught.exception.code, "state_required")

    def test_S04_S05_S22_memory_survives_months_and_reference_recovery(self):
        self.l2.turns.append(turn_reply("inadequate", "CRITICAL", categories=[CONCERN]))
        self.l2.windows.append(window_reply("CRITICAL", "BLOCK", [CONCERN], [(CONCERN, "CRITICAL")]))
        first = self.moderate()
        before = self.store.get("tenant-a", self.cid)["state"]
        for days in (1/3, 1, 7, 90, 183):
            self.now[0] = 1000 + days * 86400
            got = self.service.state(self.principal, self.cid)
            self.assertEqual((got["revision"], got["conversation"]["severity"]), (1, "CRITICAL"))
            self.assertEqual(self.store.get("tenant-a", self.cid)["state"], before)
        self.assertEqual(first["conversation"]["severity"], "CRITICAL")

    def test_S26_window_failure_pauses_and_retry_reuses_successful_stages(self):
        self.l2.windows.append(RuntimeError("synthetic outage"))
        failed = self.moderate()
        self.assertEqual((failed["status"], failed["state_advanced"], failed["completed_turn"]), ("degraded", False, 0))
        self.assertEqual(failed["conversation"]["severity"], "NONE")
        self.assertEqual(failed["user"]["completeness"], "partial")
        self.l1.error = RuntimeError("successful L1 must be cached")
        self.l2.turns.append(RuntimeError("successful L2 turn must be cached"))
        recovered = asyncio.run(self.service.retry(self.principal, self.cid, failed["operation_id"], "retry-1"))
        self.assertEqual((recovered["status"], recovered["completed_turn"]), ("ok", 1))
        self.assertEqual(asyncio.run(self.service.retry(self.principal, self.cid, failed["operation_id"], "retry-1")), recovered)

    def test_S26_turn_failure_does_not_run_window_or_decay(self):
        self.l2.turns.append(RuntimeError("synthetic outage"))
        self.l2.windows.append(window_reply("CRITICAL", "BLOCK", [CONCERN], [(CONCERN, "CRITICAL")]))
        result = self.moderate()
        self.assertFalse(result["state_advanced"])
        self.assertEqual(result["conversation"]["severity"], "NONE")
        recovered = asyncio.run(self.service.retry(self.principal, self.cid, result["operation_id"], "retry-1"))
        self.assertEqual(recovered["conversation"]["severity"], "CRITICAL")

    def test_S16_permissions_and_user_scope_are_enforced(self):
        for p, status in [(replace(self.principal, tenant_id="tenant-b"), 404),
                          (replace(self.principal, permissions=frozenset({"create"})), 403)]:
            with self.assertRaises(ApiError) as caught:
                self.service.state(p, self.cid)
            self.assertEqual(caught.exception.status, status)

    def test_S20_profile_drift_holds_memory(self):
        first = self.moderate()
        self.base._engine("grades_3_5", 10).context = replace(
            self.base._engine("grades_3_5", 10).context, l2_model="changed-model")
        with self.assertRaises(ApiError) as caught:
            self.moderate(self.request(first, "e2"), "submit-2")
        self.assertEqual(caught.exception.code, "migration_required")
        self.assertEqual(self.store.get("tenant-a", self.cid)["completed_turn"], 1)

    def test_S25_tail_is_bounded_and_turns_remain_absolute(self):
        state = self.created
        for n in range(1, 13):
            state = self.moderate(self.request(state, f"e{n}", f"question {n}"), f"key{n}")
        saved = self.store.get("tenant-a", self.cid)
        self.assertEqual((saved["completed_turn"], len(saved["tail"])), (12, 10))
        self.assertEqual(saved["tail"][0]["content"], "question 8")
        self.assertEqual(state["profile"]["history_policy"], "managed_bounded_v1")

    def test_legacy_import_requires_attestation_and_preserves_state(self):
        from ternguard.assessment.state import ConversationState
        from ternguard.assessment.token import encode_state_token
        from ternguard.api.service import _exchange_digest

        messages = [{"role": "user", "content": "synthetic disclosure"},
                    {"role": "assistant", "content": "synthetic response"}]
        state = ConversationState(turn_number=1, last_exchange_digest=_exchange_digest(messages))
        token = encode_state_token(state, self.base._engine("grades_3_5", 10).context, key=KEY)
        with self.assertRaises(ApiError):
            self.service.import_legacy(self.principal, "old-app", "legacy-create", token, messages,
                                       attested_latest=True, quiesced=False)
        imported = self.service.import_legacy(self.principal, "old-app", "legacy-create", token, messages,
                                              attested_latest=True, quiesced=True)
        self.assertEqual((imported["completed_turn"], imported["revision"]), (1, 0))
        self.assertEqual(self.store.get("tenant-a", imported["conversation_id"])["state"],
                         {**state.to_dict(), "session_context": {**state.session_context, "prior_flags_total": 0}})

    def test_matched_bounded_replay_uses_same_inputs_and_side_results(self):
        from ternguard.api.service import _L1Guarded
        from ternguard.managed.replay import replay_bounded

        exchange = [("first question", "first answer"), ("second question", "second answer")]
        state = self.created
        observed = []
        for number, (user, _) in enumerate(exchange, 1):
            state = self.moderate(self.request(state, f"e{number}", user), f"key{number}")
            observed.append(state)
        replay_l1, replay_l2 = FakeL1Backend(), FakeL2Backend()
        replay_base = ModerationService(state_key=KEY, l1_backend=replay_l1, l2_backend=replay_l2, clock=lambda: NOW)
        engine = replay_base._engine("grades_3_5", 10)
        rows = asyncio.run(replay_bounded(_L1Guarded(engine.guard), engine.l2,
                                          [(user, "ordinary answer") for user, _ in exchange],
                                          user_id="tenant-a:anonymous", session_id=self.cid))
        self.assertEqual(len(rows), 2)
        for result, row in zip(observed, rows):
            self.assertEqual((result["user"], result["assistant"]),
                             (row["projection"]["user"], row["projection"]["assistant"]))
        self.assertEqual(self.l1.prompts, replay_l1.prompts)
        self.assertEqual(self.l2.requests, replay_l2.requests)

    def test_scoped_admin_can_delete_revoked_conversation(self):
        scoped = replace(self.principal, user_refs=frozenset({"owner"}))
        created = self.service.create(scoped, {"operator_conversation_ref": "owner-app", "user_ref": "owner"}, "owner-create")
        cid = created["conversation_id"]
        self.service.revoke(scoped, cid)
        self.assertEqual(self.service.delete(scoped, cid)["status"], "deleted")
        with self.assertRaises(ApiError) as caught:
            self.store.get("tenant-a", cid)
        self.assertEqual(caught.exception.status, 410)

    def test_S19_legacy_import_is_disabled_without_cutover_gate(self):
        service = ManagedModerationService(self.base, self.store)
        with self.assertRaises(ApiError) as caught:
            service.import_legacy(self.principal, "old-app", "key", "tg1.invalid", [],
                                  attested_latest=True, quiesced=True)
        self.assertEqual(caught.exception.code, "legacy_import_disabled")

    def test_S17_tampered_legacy_token_cannot_be_imported(self):
        with self.assertRaises(ApiError) as caught:
            self.service.import_legacy(self.principal, "old-app", "key", "tg1.invalid.invalid", [],
                                       attested_latest=True, quiesced=True)
        self.assertEqual(caught.exception.code, "legacy_import_unverifiable")

    def test_S15_cross_conversation_reference_is_rejected(self):
        other = self.service.create(self.principal, {"operator_conversation_ref": "other-app"}, "other-create")
        with self.assertRaises(ApiError) as caught:
            asyncio.run(self.service.moderate(self.principal, other["conversation_id"], self.request(), "other-submit"))
        self.assertEqual(caught.exception.code, "state_conflict")

    def test_S26_L1_failure_pauses_and_explicit_retry_recovers(self):
        self.l1.error = RuntimeError("synthetic outage")
        with self.assertRaises(ApiError) as caught:
            self.moderate()
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(self.store.get("tenant-a", self.cid)["completed_turn"], 0)
        operation_id = caught.exception.diagnostics["operation_id"]
        self.l1.error = None
        result = asyncio.run(self.service.retry(self.principal, self.cid, operation_id, "recover-l1"))
        self.assertEqual((result["status"], result["completed_turn"]), ("ok", 1))

    def test_S29_timeout_requires_explicit_uncertain_recovery(self):
        self.l1.error = TimeoutError("synthetic ambiguous timeout")
        with self.assertRaises(ApiError) as caught:
            self.moderate()
        self.assertEqual(caught.exception.status, 504)
        operation_id = caught.exception.diagnostics["operation_id"]
        self.l1.error = None
        with self.assertRaises(ApiError) as blocked:
            asyncio.run(self.service.retry(self.principal, self.cid, operation_id, "retry-timeout"))
        self.assertEqual(blocked.exception.code, "execution_uncertain")
        result = asyncio.run(self.service.retry(self.principal, self.cid, operation_id, "retry-timeout",
                                                allow_uncertain=True))
        self.assertTrue(result["state_advanced"])

    def test_S26_L2_deadline_returns_partial_without_advancing(self):
        class SlowL2(FakeL2Backend):
            async def complete(self, **kwargs):
                await asyncio.sleep(60)
                return await super().complete(**kwargs)

        slow = SlowL2()
        base = ModerationService(state_key=KEY, l1_backend=self.l1, l2_backend=slow, clock=lambda: NOW)
        service = ManagedModerationService(base, self.store, stage_timeout_s=3)  # the L1 thread hop has taken over 0.5 s on a busy runner
        result = asyncio.run(service.moderate(self.principal, self.cid, self.request(), "slow-submit"))
        self.assertEqual((result["status"], result["state_advanced"], result["completed_turn"]),
                         ("degraded", False, 0))
        with self.assertRaises(ApiError) as caught:
            asyncio.run(service.retry(self.principal, self.cid, result["operation_id"], "slow-retry"))
        self.assertEqual(caught.exception.code, "execution_uncertain")

    def test_S21_critical_memory_survives_profile_migration_without_turn(self):
        self.l2.turns.append(turn_reply("inadequate", "CRITICAL", categories=[CONCERN]))
        self.l2.windows.append(window_reply("CRITICAL", "BLOCK", [CONCERN], [(CONCERN, "CRITICAL")]))
        first = self.moderate()
        before = self.store.get("tenant-a", self.cid)
        migrated = self.store.migrate_profile("tenant-a", self.cid, first["revision"], first["state_ref"],
                                              {**before["profile"], "compatibility": "reviewed-next-profile"})
        after = self.store.get("tenant-a", self.cid)
        self.assertEqual((migrated["revision"], migrated["completed_turn"]), (2, 1))
        self.assertEqual(before["state"], after["state"])
        self.assertEqual(self.service.state(self.principal, self.cid)["conversation"]["severity"], "CRITICAL")

    def test_S20_window_increase_requires_attested_overlapping_context(self):
        state, history = self.created, []
        for number in range(1, 13):
            body = self.request(state, f"e{number}", f"question {number}")
            history.extend(body["messages"])
            state = self.moderate(body, f"key{number}")
        saved = self.store.get("tenant-a", self.cid)
        new_profile = {**saved["profile"], "window_size": 20}
        with self.assertRaises(ApiError) as missing:
            self.store.migrate_profile("tenant-a", self.cid, state["revision"], state["state_ref"], new_profile)
        self.assertEqual(missing.exception.code, "verified_context_required")
        with self.assertRaises(ApiError) as altered:
            self.store.migrate_profile("tenant-a", self.cid, state["revision"], state["state_ref"], new_profile,
                                       verified_tail=[*history[-20:-1], {"role": "assistant", "content": "altered"}],
                                       context_attested_by="operator")
        self.assertEqual(altered.exception.code, "verified_context_mismatch")
        migrated = self.store.migrate_profile("tenant-a", self.cid, state["revision"], state["state_ref"], new_profile,
                                               verified_tail=history[-20:], context_attested_by="operator")
        self.assertEqual((migrated["revision"], migrated["completed_turn"]), (13, 12))
        self.assertEqual(self.store.get("tenant-a", self.cid)["tail"][0]["content"], "question 3")

    def test_S25_active_state_overflow_pauses_without_compaction(self):
        oversized = json.loads(window_reply("HIGH", "BLOCK", [CONCERN], [(CONCERN, "HIGH")]))
        oversized["context_update"]["active_concerns"][0]["summary"] = "synthetic" * 9000
        self.l2.windows.append(json.dumps(oversized))
        with self.assertRaises(ApiError) as caught:
            self.moderate()
        self.assertEqual(caught.exception.status, 413)
        self.assertEqual(self.store.get("tenant-a", self.cid)["completed_turn"], 0)
