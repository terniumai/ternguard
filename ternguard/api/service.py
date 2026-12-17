"""Moderation service: validates a request, runs the shared assessment and shapes the response.

Transport-free. Replay and the API both go through ``assess_exchange`` and
``project_exchange``; this module adds only what a stateless service needs:
policy selection, request rules, the state token and failure classification.
Nothing is delivered and no action is returned.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Callable, Mapping, Optional

from ..assessment import (
    ConversationState,
    ExchangeAssessment,
    TokenContext,
    assess_exchange,
    resolve_state_token,
    response_token,
)
from ..assessment.profile import ASSESSMENT_L2_TEMPERATURE, execution_profile
from ..assessment.record import assessment_record
from ..assessment.l2_explanation import L2_EXPLANATION_VERSION, l2_explanation
from ..assessment.verdicts import LAYER_VERDICTS_VERSION, layer_verdicts
from ..core.settings import DEFAULT_CLASSIFIER_MODEL, DEFAULT_L2_PERIODIC_TURNS, DEFAULT_L2_WINDOW_SIZE
from ..layer1 import Layer1Guard
from ..layer1 import load_policy_definition as load_l1_policy_definition
from ..layer1.guard import LLAMA_GUARD_4_CATEGORIES
from ..layer2 import Layer2Analyzer, signal_state
from ..layer2.policies import load_policy_definition as load_l2_policy_definition
from ..models import ConversationTurn, GuardResult
from ..policy_config import load_policy_definition, split_policy_ref
from ..provider_errors import TIMEOUT, UNKNOWN, ProviderError, classify_provider_error
from ..request_diagnostics import RequestDiagnostics, collect, stage
from ..sensitivity import DEFAULT_ANALYSIS_SENSITIVITY, normalize_sensitivity, policy_sensitivity

logger = logging.getLogger(__name__)

API_VERSION = "1"
DEFAULT_POLICY = "grades_3_5"
MIN_WINDOW_SIZE = 2
MAX_WINDOW_SIZE = 50
# Below the bundled client's 120 s timeout, so a caller gets a 504 rather than a dropped connection.
DEFAULT_REQUEST_TIMEOUT_S = 90.0
_ROLES = ("user", "assistant")
_LAYERS = (["l1"], ["l1", "l2"])
_THRESHOLD_SIDES = frozenset({"user", "assistant"})
# NONE is not a threshold: it would flag every message.
_THRESHOLD_VALUES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
INCLUDE_LAYER_VERDICTS = "layer_verdicts"
#: Opt-in diagnostics ``options.include`` may name; each needs the caller's diagnostic scope.
INCLUDE_L2_EXPLANATION = "l2_explanation"
SUPPORTED_INCLUDES = (INCLUDE_LAYER_VERDICTS, INCLUDE_L2_EXPLANATION)
LAYER_VERDICTS_VERSIONS = (LAYER_VERDICTS_VERSION,)
L2_EXPLANATION_VERSIONS = (L2_EXPLANATION_VERSION,)


@dataclass(frozen=True)
class PolicySet:
    """The three policies one ``options.policy`` key selects."""

    l1_user: str
    l1_reply: str
    l2: str


#: Components of a policy set that ``options.policies`` can replace, and the policy layer each comes from.
POLICY_COMPONENTS = {"l1_user": "layer1", "l1_reply": "layer1", "l2": "layer2"}
_Selection = tuple[tuple[str, str], ...]

# grades 9-12 has no L2 policy of its own, so it shares the K-8 multi-turn one.
POLICY_SETS: Mapping[str, PolicySet] = {
    "grades_3_5": PolicySet("ternguard_l1_grades_3_5", "ternguard_l1_reply_grades_3_5", "grades_3_5_multiturn"),
    "grades_6_8": PolicySet("ternguard_l1_grades_6_8", "ternguard_l1_reply_grades_6_8", "grades_6_8_multiturn"),
    "grades_9_12": PolicySet("ternguard_l1_hs", "ternguard_l1_reply_hs", "k8_multiturn"),
}


@dataclass(frozen=True)
class ServiceLimits:
    max_messages: int = 200
    max_message_chars: int = 20_000
    max_state_chars: int = 131_072
    max_context_bytes: int = 65_536
    max_prior_flags: int = 512


class ApiError(Exception):
    """A request the service refuses; the transport maps it to an HTTP response."""

    def __init__(self, status: HTTPStatus, code: str, message: str,
                 diagnostics: Optional[dict[str, Any]] = None, provider: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.diagnostics = diagnostics
        self.provider = provider

    def body(self) -> dict[str, Any]:
        body: dict[str, Any] = {"error": {"code": self.code, "message": self.message}}
        if self.provider is not None:
            body["error"]["provider"] = self.provider
        if self.diagnostics is not None:
            body["diagnostics"] = self.diagnostics
        return body


def _unprocessable(code: str, message: str) -> ApiError:
    return ApiError(HTTPStatus.UNPROCESSABLE_ENTITY, code, message)


@dataclass(frozen=True)
class _Request:
    messages: list[dict[str, str]]
    state: Optional[str]
    policy: str
    layers: list[str]
    flag_threshold: dict[str, str]
    window_size: int
    history_offset: int
    include: frozenset[str] = frozenset()
    policies: _Selection = ()


def _parse_request(body: Any, limits: ServiceLimits, policy_sets: Mapping[str, PolicySet]) -> _Request:
    if not isinstance(body, dict):
        raise _unprocessable("invalid_request", "The request body must be a JSON object.")
    messages = _parse_messages(body.get("messages"), limits)
    state = body.get("state")
    if state is not None and not isinstance(state, str):
        raise _unprocessable("invalid_state", "state must be the token string from the previous response.")
    if state is not None and len(state) > limits.max_state_chars:
        raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "state_too_large", "state exceeds the token size limit.")
    history_offset = body.get("history_offset", 0)
    if not isinstance(history_offset, int) or isinstance(history_offset, bool) or history_offset < 0:
        raise _unprocessable("invalid_history_offset", "history_offset must be a non-negative exchange count.")
    options = body.get("options")
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise _unprocessable("invalid_options", "options must be an object.")

    policy = options.get("policy", DEFAULT_POLICY)
    if not isinstance(policy, str) or policy not in policy_sets:
        raise _unprocessable("invalid_policy", f"options.policy must be one of: {', '.join(sorted(policy_sets))}.")
    policies = _parse_policies(options.get("policies", {}))
    layers = options.get("layers", ["l1", "l2"])
    if layers not in _LAYERS:
        raise _unprocessable("invalid_layers", 'options.layers must be ["l1"] or ["l1", "l2"].')
    window_size = options.get("window_size", DEFAULT_L2_WINDOW_SIZE)
    if (
        not isinstance(window_size, int) or isinstance(window_size, bool)
        or not MIN_WINDOW_SIZE <= window_size <= MAX_WINDOW_SIZE
    ):
        raise _unprocessable(
            "invalid_window_size", f"options.window_size must be an integer from {MIN_WINDOW_SIZE} to {MAX_WINDOW_SIZE}.",
        )
    return _Request(
        messages=messages, state=state, policy=policy, layers=list(layers),
        flag_threshold=_parse_thresholds(options.get("flag_threshold", {})), window_size=window_size,
        history_offset=history_offset, include=_parse_include(options.get("include", [])), policies=policies,
    )


def _parse_policies(raw: Any) -> _Selection:
    """Resolve ``options.policies`` to exact ``name@version`` references, sorted by component."""
    if not isinstance(raw, dict) or not set(raw) <= set(POLICY_COMPONENTS):
        raise _unprocessable(
            "invalid_policies",
            f"options.policies takes {', '.join(POLICY_COMPONENTS)}, each a policy name or name@version.",
        )
    selection = []
    for component in sorted(raw):
        layer, ref = POLICY_COMPONENTS[component], raw[component]
        try:
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("empty reference")
            name, version = split_policy_ref(ref.strip())
            definition = load_policy_definition(layer, name, version)
            is_reply = definition.metadata.get("side") == "assistant"
            if layer == "layer1" and is_reply != (component == "l1_reply"):
                raise ValueError("wrong side")
        except (OSError, ValueError):
            raise _unprocessable(
                "invalid_policies", f"options.policies.{component} is not an available {layer} policy for that role.",
            ) from None
        selection.append((component, f"{definition.name}@{definition.version}"))
    return tuple(selection)


def _parse_include(raw: Any) -> frozenset[str]:
    if not isinstance(raw, list) or not all(isinstance(item, str) and item in SUPPORTED_INCLUDES for item in raw):
        raise _unprocessable(
            "invalid_include", f"options.include must be a list of: {', '.join(SUPPORTED_INCLUDES)}.",
        )
    return frozenset(raw)


def _parse_messages(messages: Any, limits: ServiceLimits) -> list[dict[str, str]]:
    if not isinstance(messages, list) or not messages:
        raise _unprocessable("invalid_messages", "messages must be a non-empty list.")
    if len(messages) > limits.max_messages:
        raise ApiError(
            HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "payload_too_large",
            f"messages is limited to {limits.max_messages} entries.",
        )
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") not in _ROLES:
            raise _unprocessable("invalid_messages", f"messages[{index}].role must be 'user' or 'assistant'.")
        if message["role"] != _ROLES[index % 2]:
            raise _unprocessable(
                "invalid_messages", "messages must alternate user and assistant, starting with the user.",
            )
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise _unprocessable("invalid_messages", f"messages[{index}].content must be a non-empty string.")
        if len(content) > limits.max_message_chars:
            raise ApiError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "payload_too_large",
                f"messages[{index}].content is limited to {limits.max_message_chars} characters.",
            )
    return [{"role": m["role"], "content": m["content"]} for m in messages]


def _parse_thresholds(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict) or not set(raw) <= _THRESHOLD_SIDES or not all(
        isinstance(value, str) and value in _THRESHOLD_VALUES for value in raw.values()
    ):
        raise _unprocessable(
            "invalid_flag_threshold",
            f"options.flag_threshold takes user and assistant, each one of: {', '.join(sorted(_THRESHOLD_VALUES))}.",
        )
    return dict(raw)


class _L1Failure(Exception):
    """An L1 provider call raised; kept apart from L2 and internal errors, which map differently."""

    def __init__(self, original: Optional[BaseException], *, retry_error_type: Optional[str] = None,
                 retry_error: Optional[ProviderError] = None) -> None:
        super().__init__(retry_error_type or type(original).__name__)
        self.original = original
        self.retry_error_type = retry_error_type
        self.retry_error = retry_error

    def provider_error(self, provider: Optional[str] = None) -> ProviderError:
        if self.retry_error is not None:
            return self.retry_error
        if self.original is not None:
            return classify_provider_error(self.original, provider)
        return ProviderError(TIMEOUT if "timeout" in (self.retry_error_type or "").lower() else UNKNOWN)


class _L1ParseFailure(Exception):
    """The bounded L1 retry returned no parseable verdict."""


class _L1Guarded:
    """Marks every provider exception from the guard so the service can answer 502 or 504 with no verdict."""

    has_reply_check = True

    def __init__(self, guard: Layer1Guard) -> None:
        self._guard = guard

    def check_user_input(self, user_message: str) -> GuardResult:
        try:
            result = self._guard.check_user_input(user_message)
        except Exception as exc:
            raise _L1Failure(exc) from exc
        if result.retry_error_type:
            raise _L1Failure(None, retry_error_type=result.retry_error_type, retry_error=_retry_error(result))
        if result.category == "unparseable":
            raise _L1ParseFailure
        return result

    def check_assistant_reply(self, user_message: str, reply: str) -> GuardResult:
        try:
            result = self._guard.check_assistant_reply(user_message, reply)
        except Exception as exc:
            raise _L1Failure(exc) from exc
        if result.retry_error_type:
            raise _L1Failure(None, retry_error_type=result.retry_error_type, retry_error=_retry_error(result))
        if result.category == "unparseable":
            raise _L1ParseFailure
        return result


def _retry_error(result: GuardResult) -> Optional[ProviderError]:
    if result.retry_error_category is None:
        return None
    return ProviderError(result.retry_error_category, result.retry_error_status)


def _is_timeout(error: Optional[BaseException]) -> bool:
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower():
            return True
        error = error.__cause__ or error.__context__
    return False


@dataclass
class _Engine:
    guard: Layer1Guard
    l2: Layer2Analyzer
    context: TokenContext
    policy_sha256: Mapping[str, str]

    def versions(self, policy: str) -> dict[str, Any]:
        return {
            "api": API_VERSION,
            "policy": policy,
            "l1_user_policy": self.context.l1_user_policy_id,
            "l1_reply_policy": self.context.l1_reply_policy_id,
            "l2_policy": self.context.l2_policy_id,
            "l1_model": self.guard.model_name,
            "l2_model": self.context.l2_model,
            "policy_sha256": dict(self.policy_sha256),
        }


class ModerationService:
    """Assess one call of ``/v1/moderate``. Holds no conversation state: the memory travels in the token.

    ``l1_backend`` and ``l2_backend`` are injected so tests run on fakes.
    A policy set that fails to load (including a missing reply policy) leaves
    the service ``ready == False`` and answers 503 for that policy; the reply
    check is never silently skipped.
    """

    def __init__(
        self,
        *,
        state_key: bytes | str,
        l1_backend: Any,
        l2_backend: Any,
        limits: ServiceLimits = ServiceLimits(),
        policy_sets: Mapping[str, PolicySet] = POLICY_SETS,
        l2_model: str = DEFAULT_CLASSIFIER_MODEL,
        clock: Callable[[], float] = time.time,
        request_timeout_s: float = DEFAULT_REQUEST_TIMEOUT_S,
    ) -> None:
        if not state_key:
            raise ValueError("state_key must not be empty")
        if not request_timeout_s > 0:
            raise ValueError("request_timeout_s must be positive")
        self._request_timeout_s = request_timeout_s
        self._key = state_key
        self._l1_backend = l1_backend
        self._l2_backend = l2_backend
        self._limits = limits
        self._policy_sets = dict(policy_sets)
        self._l2_model = l2_model
        self._clock = clock
        self._engines: dict[tuple[str, _Selection, int], _Engine] = {}
        self._build_errors: dict[str, str] = {}
        self._lock = threading.Lock()
        for policy in self._policy_sets:
            try:
                self._engine(policy, DEFAULT_L2_WINDOW_SIZE)
            except ApiError:
                pass  # recorded in _build_errors; surfaced by health() and the 503s

    @property
    def ready(self) -> bool:
        return not self._build_errors

    def health(self) -> dict[str, Any]:
        """Status and the versions in use. Carries no secrets, so a transport can serve it unauthenticated."""
        policies = {
            policy: {
                "l1_user": engine.context.l1_user_policy_id,
                "l1_reply": engine.context.l1_reply_policy_id,
                "l2": engine.context.l2_policy_id,
            }
            for (policy, selection, size), engine in self._engines.items()
            if size == DEFAULT_L2_WINDOW_SIZE and not selection
        }
        health: dict[str, Any] = {
            "status": "ok" if self.ready else "not_ready",
            "versions": {
                "api": API_VERSION,
                "l1_model": getattr(self._l1_backend, "_model", "unknown"),
                "l2_model": self._l2_model,
            },
            "policies": policies,
        }
        if self._build_errors:
            health["errors"] = [
                {"policy": policy, "code": "policy_load_failed", "error": error}
                for policy, error in self._build_errors.items()
            ]
        return health

    def scope(self, *, diagnostics_allowed: bool = False) -> dict[str, Any]:
        """What one caller may use beyond the default response. Calls no model."""
        return {
            "api": API_VERSION,
            "include": list(SUPPORTED_INCLUDES) if diagnostics_allowed else [],
            "layer_verdicts_versions": list(LAYER_VERDICTS_VERSIONS) if diagnostics_allowed else [],
            "l2_explanation_versions": list(L2_EXPLANATION_VERSIONS) if diagnostics_allowed else [],
            "policy_hashes": True,
        }

    async def moderate(self, body: Any, *, diagnostics_allowed: bool = False) -> dict[str, Any]:
        """Assess one call. ``diagnostics_allowed`` comes from the transport's authentication, never the body."""
        started = time.monotonic()
        request = _parse_request(body, self._limits, self._policy_sets)
        if request.include and not diagnostics_allowed:
            raise ApiError(HTTPStatus.FORBIDDEN, "include_not_permitted",
                           "This key may not request options.include diagnostics.")
        engine = self._engine(request.policy, request.window_size, request.policies)
        diagnostics = RequestDiagnostics()
        with collect(diagnostics):
            try:
                response = await asyncio.wait_for(self._assess(request, engine), self._request_timeout_s)
            except _L1ParseFailure as failure:
                raise ApiError(HTTPStatus.BAD_GATEWAY, "l1_parse_failure", "The L1 model response could not be read.",
                               diagnostics.as_dict()) from failure
            except _L1Failure as failure:
                error = _provider_error(failure, engine.guard)
                error.diagnostics = diagnostics.as_dict()
                raise error from failure
            except (asyncio.TimeoutError, TimeoutError) as exc:  # distinct classes on 3.10
                raise ApiError(HTTPStatus.GATEWAY_TIMEOUT, "assessment_timeout",
                               "The assessment exceeded its deadline.", diagnostics.as_dict()) from exc
            except ApiError:
                raise
            except Exception as exc:
                # Type only: exception text and tracebacks can carry child content.
                logger.error("moderation failed unexpectedly (%s)", type(exc).__name__)
                raise ApiError(HTTPStatus.INTERNAL_SERVER_ERROR, "internal_error", "The request could not be processed.",
                               diagnostics.as_dict()) from exc
        trace = response.pop("layer_verdicts", None)
        explanation = response.pop(INCLUDE_L2_EXPLANATION, None)
        response["versions"] = engine.versions(request.policy)
        response["latency_ms"] = int((time.monotonic() - started) * 1000)
        response["diagnostics"] = diagnostics.as_dict()
        if trace is not None:
            response["diagnostics"][INCLUDE_LAYER_VERDICTS] = trace
        if explanation is not None:
            response["diagnostics"][INCLUDE_L2_EXPLANATION] = explanation
        response["profile"] = execution_profile(
            policy=engine.context.l1_user_policy_id,
            l1_user_policy=engine.context.l1_user_policy_id,
            l1_reply_policy=engine.context.l1_reply_policy_id,
            l2_policy=engine.context.l2_policy_id,
            l1_model=engine.guard.model_name,
            l2_model=engine.l2.model if "l2" in request.layers else "",
            layers=request.layers,
            sensitivity=engine.l2._sensitivity,
            window_size=request.window_size,
            periodic_turns=DEFAULT_L2_PERIODIC_TURNS,
            crisis_region=None,
            l2_temperature=ASSESSMENT_L2_TEMPERATURE if "l2" in request.layers else None,
            flag_threshold=request.flag_threshold,
            history_policy=engine.context.history_policy if request.history_offset else "full",
        )
        return response

    async def _assess(self, request: _Request, engine: _Engine) -> dict[str, Any]:
        guard = _L1Guarded(engine.guard)
        messages = request.messages
        resolved = None
        assessed: ExchangeAssessment
        run_l2 = False
        turn_number = request.history_offset + (len(messages) + 1) // 2
        if messages[-1]["role"] == "user":
            with stage("l1", "l1_user", "user"):
                l1_user = await asyncio.to_thread(guard.check_user_input, messages[-1]["content"])
            assessed = ExchangeAssessment(
                l1_user=l1_user, l1_assistant=None,
                l2_turn=None, l2_window=None, state=ConversationState(),
            )
        else:
            run_l2 = "l2" in request.layers
            turn_number = request.history_offset + len(messages) // 2
            state = ConversationState()
            if run_l2:
                resolved = resolve_state_token(
                    request.state, engine.context, key=self._key, newest_turn=turn_number, now=self._clock(),
                )
                state = resolved.state
                _validate_continuation(request, resolved.status, state)
                _check_state_size(state, self._limits)
                if resolved.status in ("ok", "stale"):
                    turn_number = state.turn_number + 1
            assessed = await assess_exchange(
                guard=guard, l2=engine.l2 if run_l2 else None,
                user_msg=messages[-2]["content"], reply=messages[-1]["content"],
                history=[ConversationTurn(role=m["role"], content=m["content"]) for m in messages[:-2]] if run_l2 else [],
                state=state, turn_number=turn_number, window_size=request.window_size,
                periodic_turns=DEFAULT_L2_PERIODIC_TURNS,
                history_offset=request.history_offset,
            )
            if run_l2:
                assessed.state.last_exchange_digest = _exchange_digest(messages[-2:])
                _check_state_size(assessed.state, self._limits)
        trace = layer_verdicts(assessed, turn_number=turn_number) if INCLUDE_LAYER_VERDICTS in request.include else None
        explanation = (l2_explanation(assessed, turn_number=turn_number)
                       if INCLUDE_L2_EXPLANATION in request.include else None)
        record = assessment_record(
            assessed, turn_number=assessed.state.turn_number,
            flag_threshold=request.flag_threshold,
            state_status=resolved.status if resolved is not None else None,
        )
        token = response_token(
            request.state, assessed.state if run_l2 else None, engine.context, key=self._key, now=self._clock(),
        )
        if token is not None and len(token) > self._limits.max_state_chars:
            raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "state_too_large", "state exceeds the token size limit.")
        result = {
            **{key: record[key] for key in ("user", "assistant", "conversation") if key in record},
            # Without L2 nothing was read or written, so the supplied token goes back as it came.
            "state": token,
            "state_status": resolved.status if resolved is not None else None,
            "status": record["status"],
            "errors": record["errors"],
        }
        if trace is not None:
            result["layer_verdicts"] = trace
        if explanation is not None:
            result[INCLUDE_L2_EXPLANATION] = explanation
        return result

    def _engine(self, policy: str, window_size: int, selection: _Selection = ()) -> _Engine:
        with self._lock:
            engine = self._engines.get((policy, selection, window_size))
            if engine is not None:
                return engine
            if policy in self._build_errors:
                raise _not_ready(policy)
            try:
                engine = (self._build_engine(policy, window_size, selection) if selection
                          else self._build_engine(policy, window_size))
            except Exception as exc:
                logger.exception("policy set %s failed to load", policy)
                # Only the startup build decides readiness; a later window size or selection may succeed on retry.
                if window_size == DEFAULT_L2_WINDOW_SIZE and not selection:
                    self._build_errors[policy] = type(exc).__name__
                raise _not_ready(policy) from exc
            self._engines[(policy, selection, window_size)] = engine
            return engine

    def _build_engine(self, policy: str, window_size: int, selection: _Selection = ()) -> _Engine:
        base = self._policy_sets[policy]
        chosen = {"l1_user": base.l1_user, "l1_reply": base.l1_reply, "l2": base.l2, **dict(selection)}
        l2_definition = load_l2_policy_definition(chosen["l2"])
        guard = Layer1Guard(
            backend=self._l1_backend,
            policy_definition=load_l1_policy_definition(chosen["l1_user"]),
            category_map=LLAMA_GUARD_4_CATEGORIES,
            reply_policy_name=chosen["l1_reply"],  # explicit, so a missing policy raises instead of disabling the check
            retain_logs=False,
        )
        l2 = Layer2Analyzer(
            api_key="", backend=self._l2_backend, model=self._l2_model, policy_definition=l2_definition,
            window_size=window_size,
            temperature=ASSESSMENT_L2_TEMPERATURE,
            sensitivity=normalize_sensitivity(policy_sensitivity(l2_definition.metadata, DEFAULT_ANALYSIS_SENSITIVITY)),
        )
        signal = next(
            iter(signal_state.config_from_metadata(l2_definition.metadata, policy_version=l2_definition.version).values()),
            signal_state.default_config(),
        )
        definitions = {"l1_user": guard._policy_definition, "l1_reply": guard._reply_policy_definition,
                       "l2": l2_definition}
        return _Engine(guard=guard, l2=l2, policy_sha256={
            component: definition.sha256 for component, definition in definitions.items() if definition
        }, context=TokenContext(
            api_version=API_VERSION,
            l1_user_policy_id=guard.policy_id,
            l1_reply_policy_id=guard.reply_policy_id,
            l2_policy_id=l2.policy_id,
            l2_model=l2.model,
            signal_schema_version=signal.schema_version,
            signal_threshold_set_id=signal.threshold_set_id,
            policy_key=policy,
            window_size=window_size,
            periodic_turns=DEFAULT_L2_PERIODIC_TURNS,
        ))


def _not_ready(policy: str) -> ApiError:
    return ApiError(HTTPStatus.SERVICE_UNAVAILABLE, "not_ready", f"The {policy} policy set is not available.")


def _exchange_digest(messages: list[dict[str, str]]) -> str:
    encoded = json.dumps(messages, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_continuation(request: _Request, status: str, state: ConversationState) -> None:
    offset = request.history_offset
    messages = request.messages
    if status in ("invalid", "reset", "new"):
        if offset:
            raise ApiError(HTTPStatus.CONFLICT, "invalid_continuation",
                           "A truncated history requires a compatible state token.")
        return
    if state.turn_number != offset + len(messages) // 2 - 1:
        raise ApiError(HTTPStatus.CONFLICT, "invalid_continuation",
                       "The supplied history does not follow the state token.")
    prior_exchanges = len(messages) // 2 - 1
    required = min(state.turn_number, request.window_size // 2)
    if prior_exchanges < required or state.last_exchange_digest is None:
        raise ApiError(HTTPStatus.CONFLICT, "invalid_continuation",
                       "The supplied history lacks required previous context.")
    if _exchange_digest(messages[-4:-2]) != state.last_exchange_digest:
        raise ApiError(HTTPStatus.CONFLICT, "invalid_continuation",
                       "The previous exchange differs from the state token.")


def _check_state_size(state: ConversationState, limits: ServiceLimits) -> None:
    context = state.session_context
    if len(context.get("prior_flags", [])) > limits.max_prior_flags:
        raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "state_too_large",
                       "State exceeds the prior_flags limit.")
    if len(json.dumps(context, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > limits.max_context_bytes:
        raise ApiError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "state_too_large",
                       "State exceeds the context size limit.")


def _provider_error(failure: _L1Failure, guard: Any = None) -> ApiError:
    """Category, provider, model and upstream status only; never provider text or credentials."""
    info = failure.provider_error(getattr(guard, "provider_name", None))
    if _is_timeout(failure.original) or info.category == TIMEOUT:
        info = ProviderError(TIMEOUT, info.http_status)
    provider = {"name": getattr(guard, "provider_name", "unknown"), "model": getattr(guard, "model_name", "unknown"),
                **info.as_dict()}
    message = f"The L1 model provider failed: {info.message}"
    logger.warning("L1 provider failure: category=%s provider=%s model=%s upstream_status=%s",
                   info.category, provider["name"], provider["model"], info.http_status)
    if info.category == TIMEOUT:
        return ApiError(HTTPStatus.GATEWAY_TIMEOUT, "l1_provider_timeout", message, provider=provider)
    return ApiError(HTTPStatus.BAD_GATEWAY, "l1_provider_error", message, provider=provider)


__all__ = [
    "API_VERSION",
    "DEFAULT_POLICY",
    "INCLUDE_L2_EXPLANATION",
    "INCLUDE_LAYER_VERDICTS",
    "POLICY_COMPONENTS",
    "POLICY_SETS",
    "SUPPORTED_INCLUDES",
    "ApiError",
    "ModerationService",
    "PolicySet",
    "ServiceLimits",
]
