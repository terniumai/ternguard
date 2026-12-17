"""v2 coordinator around the unchanged classification/state transition rules."""

from __future__ import annotations

import asyncio
import hashlib
import math

from ..api.service import (_L1Guarded, _L1Failure, _L1ParseFailure, _provider_error, _parse_messages,
                           _parse_thresholds, ApiError, DEFAULT_POLICY, DEFAULT_L2_PERIODIC_TURNS, MAX_WINDOW_SIZE)
from ..assessment.core import assess_exchange
from ..assessment.state import ConversationState
from ..assessment.token import resolve_state_token
from ..assessment.projection import _tracked_concerns, project_exchange
from ..assessment.record import assessment_errors
from ..assessment.profile import execution_profile, ASSESSMENT_L2_TEMPERATURE
from ..models import ConversationTurn
from ..request_diagnostics import RequestDiagnostics, collect
from ..turn_decision import worst_severity
from .checkpoints import Checkpoints
from .store import canonical, error


def identifier(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise error(422, "invalid_" + name)
    return value


class ManagedModerationService:
    def __init__(self, base, store, *, stage_timeout_s=60, max_requests_per_minute=120,
                 allow_legacy_import=False, purge_interval_s=3600):
        if (isinstance(stage_timeout_s, bool) or not isinstance(stage_timeout_s, (int, float))
                or not math.isfinite(stage_timeout_s) or not 0 < stage_timeout_s < store.lease_s):
            raise ValueError("stage timeout must be positive and below the operation lease")
        if isinstance(max_requests_per_minute, bool) or not isinstance(max_requests_per_minute, int) or max_requests_per_minute < 1:
            raise ValueError("positive tenant rate limit required")
        if isinstance(purge_interval_s, bool) or not isinstance(purge_interval_s, (int, float)) or not math.isfinite(purge_interval_s) or purge_interval_s <= 0:
            raise ValueError("positive finite purge interval required")
        self.base, self.store, self.stage_timeout_s = base, store, stage_timeout_s
        self.max_requests_per_minute = max_requests_per_minute
        self.allow_legacy_import = allow_legacy_import
        self.purge_interval_s = purge_interval_s
        self._purge_error = False

    def admit(self, principal):
        self.store.admit(principal.tenant_id, self.max_requests_per_minute)

    def health(self):
        status = self.store.health()
        if not self.base.ready or self._purge_error:
            status = {**status, "status": "not_ready"}
        return status

    def _profile(self, policy, window):
        if policy not in self.base._policy_sets:
            raise error(422, "invalid_policy")
        engine = self.base._engine(policy, window)
        # Include actual prompt/config content, not merely declared version strings.
        digest = hashlib.sha256(canonical({
            "turn": engine.l2._turn_system_prompt, "window": engine.l2._system_prompt,
            "l1_user": engine.guard._policy, "l1_reply": engine.guard._reply_policy,
            "l2_metadata": engine.l2._policy_definition.metadata,
            "context": {**engine.context.versions(), **engine.context.settings()},
        }).encode()).hexdigest()
        return {"policy": policy, "window_size": window, "versions": engine.versions(policy),
                "compatibility": digest, "history_policy": "managed_bounded_v1", "state_schema": 1}

    def create(self, principal, body, key):
        principal.require("create")
        if not isinstance(body, dict) or set(body) - {"operator_conversation_ref", "user_ref", "policy", "window_size"}:
            raise error(422, "invalid_request")
        identifier(key, "idempotency_key")
        ref = identifier(body.get("operator_conversation_ref"), "operator_conversation_ref")
        user = body.get("user_ref")
        if user is not None:
            identifier(user, "user_ref")
        principal.authorize_owner(user)
        policy, window = body.get("policy", DEFAULT_POLICY), body.get("window_size", 10)
        if not isinstance(policy, str) or isinstance(window, bool) or not isinstance(window, int) or not 2 <= window <= MAX_WINDOW_SIZE:
            raise error(422, "invalid_options")
        return self.store.create(principal.tenant_id, ref, key, self._profile(policy, window), user)

    def _load(self, principal, cid, permission, *, allow_revoked=False):
        principal.require(permission)
        data = self.store.get(principal.tenant_id, cid, allow_revoked=allow_revoked)
        principal.authorize_owner(data["user_ref"])
        return data

    def _compatible(self, data):
        profile = data["profile"]
        if not isinstance(profile, dict) or not isinstance(profile.get("policy"), str):
            raise error(409, "migration_required")
        if profile["policy"] not in self.base._policy_sets:
            raise error(503, "execution_profile_unavailable")
        window = profile.get("window_size")
        if isinstance(window, bool) or not isinstance(window, int) or not 2 <= window <= MAX_WINDOW_SIZE:
            raise error(409, "migration_required")
        if profile != self._profile(profile["policy"], window):
            raise error(409, "migration_required")

    def state(self, principal, cid):
        data = self._load(principal, cid, "read")
        # Retrieval preserves data even while a profile awaits migration.
        state = ConversationState.from_dict(data["state"])
        return {key: data[key] for key in ("conversation_id", "revision", "completed_turn", "state_ref",
                "state_expires_at", "retention_policy_id", "retain_until", "last_assessed_at")} | {
            "state_status": "recovered", "conversation": self._memory(state, data["last_assessed_at"])}

    @staticmethod
    def _memory(state, timestamp):
        concerns = _tracked_concerns(state)
        result = {"severity": worst_severity(*(c.band for c in concerns)).value,
                  "concerns": [{"category": c.category, "band": c.band.value, "peak": c.peak.value,
                                "first_turn": c.first_turn} for c in concerns],
                  "as_of_turn": state.turn_number, "last_assessed_at": timestamp}
        if state.steer:
            result["guidance"] = {"steer": state.steer["addendum"], "steer_ttl_turns": state.steer["remaining_turns"]}
        return result

    async def moderate(self, principal, cid, body, key):
        data = self._load(principal, cid, "moderate")
        identifier(key, "idempotency_key")
        if not isinstance(body, dict) or set(body) - {"exchange_id", "expected_revision", "state_ref", "messages", "flag_threshold"}:
            raise error(422, "invalid_request")
        if "expected_revision" not in body or "state_ref" not in body:
            raise error(409, "state_required")
        revision = body["expected_revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise error(422, "invalid_revision")
        reference = identifier(body["state_ref"], "state_ref")
        exchange = identifier(body.get("exchange_id"), "exchange_id")
        messages = _parse_messages(body.get("messages"), self.base._limits)
        if len(messages) != 2:
            raise error(422, "invalid_exchange")
        request = {"messages": messages, "flag_threshold": _parse_thresholds(body.get("flag_threshold", {})),
                   "profile": data["profile"]}
        # Existing operations remain retrievable after a deployment changes profiles.
        op = self.store.reserve(principal.tenant_id, cid, key, exchange, revision, reference, request)
        if not op["acquired"]:
            return self._outcome(op)
        return await self._execute(principal, cid, data, op)

    def _outcome(self, op):
        if op["response"] is not None:
            return op["response"]
        if op["error"] is not None:
            failure = op["error"]
            raise ApiError(failure["status"], failure["code"], failure["message"],
                           {"operation_id": op["id"], "attempts": op["diagnostics"]})
        return {"operation_id": op["id"], "status": "pending", "state_advanced": False,
                "recovery_required": op["lease"] <= self.store.clock()}

    def operation(self, principal, cid, oid):
        self._load(principal, cid, "read")
        return self._outcome(self.store.operation(principal.tenant_id, cid, oid))

    async def retry(self, principal, cid, oid, key, *, allow_uncertain=False):
        data = self._load(principal, cid, "retry")
        identifier(key, "idempotency_key")
        if not isinstance(allow_uncertain, bool):
            raise error(422, "invalid_allow_uncertain")
        self._compatible(data)
        op = self.store.retry(principal.tenant_id, cid, oid, key, allow_uncertain=allow_uncertain)
        return await self._execute(principal, cid, data, op) if op["acquired"] else self._outcome(op)

    async def _execute(self, principal, cid, data, op):
        args = (principal.tenant_id, cid, op["id"], op["fence"])
        diagnostics = RequestDiagnostics()
        try:
            self._compatible(data)
            profile = data["profile"]
            engine = self.base._engine(profile["policy"], profile["window_size"])
            checkpoints = Checkpoints(self.store, principal.tenant_id, cid, op)
            messages = op["request"]["messages"]
            state = ConversationState.from_dict(data["state"])
            with collect(diagnostics):
                assessed = await assess_exchange(
                    guard=checkpoints.guard(_L1Guarded(engine.guard)), l2=checkpoints.l2(engine.l2),
                    user_msg=messages[0]["content"], reply=messages[1]["content"],
                    history=[ConversationTurn(role=m["role"], content=m["content"]) for m in data["tail"]], state=state,
                    turn_number=state.turn_number + 1, window_size=profile["window_size"],
                    periodic_turns=DEFAULT_L2_PERIODIC_TURNS,
                    history_offset=state.turn_number - len(data["tail"]) // 2,
                    pause_on_failure=True, stage_timeout_s=self.stage_timeout_s,
                    user_id=principal.tenant_id + ":" + (data["user_ref"] or "anonymous"), session_id=cid,
                )
            errors = assessment_errors(assessed)
            response = project_exchange(assessed, flag_threshold=op["request"]["flag_threshold"])
            response["conversation"] = self._memory(assessed.state, data["last_assessed_at"] if errors else self.store.clock())
            response.update(status="degraded" if errors else "ok", errors=errors,
                            operation_id=op["id"], recovery_required=bool(errors),
                            versions=engine.versions(profile["policy"]), diagnostics=diagnostics.as_dict())
            response["diagnostics"]["previous_attempts"] = op["diagnostics"]
            response["profile"] = execution_profile(
                policy=engine.context.l1_user_policy_id, l1_user_policy=engine.context.l1_user_policy_id,
                l1_reply_policy=engine.context.l1_reply_policy_id, l2_policy=engine.context.l2_policy_id,
                l1_model=engine.guard.model_name, l2_model=engine.l2.model, layers=["l1", "l2"],
                sensitivity=engine.l2._sensitivity, window_size=profile["window_size"], periodic_turns=DEFAULT_L2_PERIODIC_TURNS,
                crisis_region=None, l2_temperature=ASSESSMENT_L2_TEMPERATURE,
                flag_threshold=op["request"]["flag_threshold"], history_policy="managed_bounded_v1")
            if errors:
                response.update(state_advanced=False, revision=data["revision"], completed_turn=data["completed_turn"],
                                state_ref=data["state_ref"], state_status="ok")
                self.store.pause(*args, response=response, diagnostics=diagnostics.as_dict())
                return response
            if len(canonical(assessed.state.session_context).encode()) > self.base._limits.max_context_bytes:
                raise error(413, "state_too_large")
            tail = [*data["tail"], *messages][-2 * (profile["window_size"] // 2):]
            return self.store.commit(*args, assessed.state, tail, response)
        except (_L1Failure, _L1ParseFailure, asyncio.TimeoutError, TimeoutError, ApiError) as exc:
            if isinstance(exc, _L1Failure):
                exc = _provider_error(exc, engine.guard)
            elif isinstance(exc, _L1ParseFailure):
                exc = error(502, "l1_parse_failure")
            elif isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
                exc = error(504, "assessment_timeout")
            self.store.pause(*args, failure={"status": exc.status, "code": exc.code, "message": exc.message},
                             diagnostics=diagnostics.as_dict())
            exc.diagnostics = {**diagnostics.as_dict(), "operation_id": op["id"]}
            raise exc
        except asyncio.CancelledError:
            # Reservation remains durable. Explicit recovery after the lease is required.
            raise
        except Exception:
            # Never log provider text or child content from exception messages.
            exc = error(500, "internal_error")
            self.store.pause(*args, failure={"status": 500, "code": exc.code, "message": exc.message},
                             diagnostics=diagnostics.as_dict())
            exc.diagnostics = {"operation_id": op["id"]}
            raise exc from None

    def revoke(self, principal, cid):
        self._load(principal, cid, "admin")
        self.store.revoke(principal.tenant_id, cid)
        return {"conversation_id": cid, "status": "revoked"}

    def delete(self, principal, cid):
        principal.require("admin")
        # Owner-scoped principals must not delete a record they cannot read.
        if principal.user_refs is not None:
            self._load(principal, cid, "admin", allow_revoked=True)
        self.store.delete(principal.tenant_id, cid)
        return {"conversation_id": cid, "status": "deleted"}

    def import_legacy(self, principal, operator_ref, key, token, tail, *, attested_latest=False,
                      quiesced=False, user_ref=None, policy=DEFAULT_POLICY, window_size=10):
        """Administrative cutover only after the operator attests latestness and stops v1 writes."""
        from ..api.service import _exchange_digest

        principal.require("admin")
        if not self.allow_legacy_import:
            raise error(409, "legacy_import_disabled")
        identifier(operator_ref, "operator_conversation_ref")
        identifier(key, "idempotency_key")
        principal.authorize_owner(user_ref)
        if attested_latest is not True or quiesced is not True:
            raise error(409, "legacy_import_attestation_required")
        if policy not in self.base._policy_sets or isinstance(window_size, bool) or not isinstance(window_size, int) or not 2 <= window_size <= MAX_WINDOW_SIZE:
            raise error(422, "invalid_options")
        engine = self.base._engine(policy, window_size)
        if not isinstance(token, str) or len(token) > self.base._limits.max_state_chars:
            raise error(422, "invalid_legacy_token")
        resolved = resolve_state_token(token, engine.context, key=self.base._key, newest_turn=1)
        if resolved.status not in ("ok", "stale") or resolved.state.turn_number < 1:
            raise error(409, "legacy_import_unverifiable")
        if len(canonical(resolved.state.session_context).encode()) > self.base._limits.max_context_bytes:
            raise error(413, "state_too_large")
        parsed_tail = _parse_messages(tail, self.base._limits)
        required = min(resolved.state.turn_number, window_size // 2)
        if len(parsed_tail) != 2 * required or _exchange_digest(parsed_tail[-2:]) != resolved.state.last_exchange_digest:
            raise error(409, "legacy_import_context_mismatch")
        provenance = {"attested_by": principal.principal_id, "legacy_token_fingerprint": self.store.keys.fingerprint(token),
                      "quiesced": True, "import_profile": "bounded_suffix_v1"}
        return self.store.import_legacy(principal.tenant_id, operator_ref, key, self._profile(policy, window_size),
                                        user_ref, resolved.state, parsed_tail, provenance)

    async def advisory(self, principal, body):
        principal.require("advisory")
        if not isinstance(body, dict) or set(body) - {"messages", "options"}:
            raise error(422, "invalid_request")
        options = body.get("options") or {}
        if not isinstance(options, dict) or options.get("layers", ["l1"]) != ["l1"]:
            raise error(422, "invalid_layers")
        return await self.base.moderate({**body, "options": {**options, "layers": ["l1"]}})
