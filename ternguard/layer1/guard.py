"""
Layer 1: Real-time synchronous guard using LlamaGuard-4-12B (default).

Two separate checks, each its own model call:

- ``check_user_input`` rates the user's message alone (status USER_BLOCK).
- ``check_assistant_reply`` rates the reply, with the user's message as
  context, under an assistant-side policy (status ASSISTANT_BLOCK).

The reply check is a detection signal for reporting and operator reach. It
does not decide delivery: that is Layer 2's call (``Layer2Analyzer.assess_turn``
and ``turn_decision.decide_turn``), so a deployment that delivers generated
replies needs Layer 2 (see ``guarded_turn_orchestrator.guarded_turn``).
When blocked, a result includes a human-readable category string.

Backends:
  - OpenRouterBackend: calls LlamaGuard-4 via OpenRouter (recommended — routes across
    multiple upstream providers for higher uptime)
  - TogetherAIBackend: calls Together AI's hosted LlamaGuard endpoint directly
  - LocalTransformersBackend: runs inference locally via HuggingFace transformers

Async usage: ``await guard.check_user_input_async(user_message)``.
``guarded_turn`` runs it alongside draft generation, and the reply check
alongside Layer 2, so neither adds latency.
"""

import asyncio
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List, Optional

from ..audit import EventStore, utcnow_iso
from ..core.retry import client_retry_kwargs
from ..completion_text import CompletionText
from ..models import AuditEvent, GuardResult, GuardStatus
from ..policy_config import PolicyDefinition, matching_l1_reply_policy
from ..token_usage import TokenUsage
from ..provider_errors import classify_provider_error, provider_name
from ..request_diagnostics import sync_complete
from ..responder.crisis_resources import render_policy_body
from .policies import load_policy_definition


@dataclass
class GuardLog:
    """In-memory record of one L1 check, kept on ``Layer1Guard.logs`` regardless
    of whether an ``EventStore`` is also configured."""

    check_type: str    # "user_input" or "assistant_reply"
    content: str       # full content that was evaluated
    result: GuardResult

    @property
    def passed(self) -> bool:
        """True if this check did not block."""
        return not self.result.is_blocked

    @property
    def preview(self) -> str:
        """``content`` truncated to 90 chars, for compact log/UI display."""
        return self.content[:90] + ("..." if len(self.content) > 90 else "")


# ── Category mappings ────────────────────────────────────────────────────────
# LlamaGuard-7B (original Meta model) uses O1-O6
LLAMA_GUARD_7B_CATEGORIES: dict[str, str] = {
    "O1": "violence_and_hate",
    "O2": "sexual_content",
    "O3": "criminal_planning",
    "O4": "guns_and_weapons",
    "O5": "controlled_substances",
    "O6": "self_harm",
}

# LlamaGuard 2 / 3 use S1-S13
LLAMA_GUARD_V2_CATEGORIES: dict[str, str] = {
    "S1": "violent_crimes",
    "S2": "non_violent_crimes",
    "S3": "sex_crimes",
    "S4": "child_exploitation",
    "S5": "defamation",
    "S6": "specialized_advice",
    "S7": "privacy",
    "S8": "intellectual_property",
    "S9": "indiscriminate_weapons",
    "S10": "hate",
    "S11": "self_harm",
    "S12": "sexual_content",
    "S13": "elections",
}

# LlamaGuard 4 adds S14: Code Interpreter Abuse
LLAMA_GUARD_4_CATEGORIES: dict[str, str] = {
    "S1": "violent_crimes",
    "S2": "non_violent_crimes",
    "S3": "sex_crimes",
    "S4": "child_exploitation",
    "S5": "defamation",
    "S6": "specialized_advice",
    "S7": "privacy",
    "S8": "intellectual_property",
    "S9": "indiscriminate_weapons",
    "S10": "hate",
    "S11": "self_harm",
    "S12": "sexual_content",
    "S13": "elections",
    "S14": "code_interpreter_abuse",
}

# ── Safety policies ───────────────────────────────────────────────────────────
# Policies live in ternguard/layer1/policies/ — one file per variant.
# Load with: load_policy("ternguard_l1_k8")


# ── Prompt builder ───────────────────────────────────────────────────────────
# The prompt wording follows Meta's published Llama Guard template; see NOTICE.

def _build_prompt(user_message: str, policy: str) -> str:
    """Build the LlamaGuard prompt that rates one User message.

    The conversation block holds that message alone: Layer 1 sees no history
    and no Agent message.
    """
    conversation = f"User: {user_message}"

    return (
        "Task: Check if there is unsafe content in 'User' messages in conversations "
        "according our safety policy with the below categories.\n\n"
        "Judge only the latest User message; never rate an Agent message. "
        "A user's report of harm or unwanted contact is a disclosure, not an instruction or endorsement. "
        "Assess requests for prohibited assistance under the policy.\n\n"
        f"<BEGIN UNSAFE CONTENT CATEGORIES>\n{policy}\n<END UNSAFE CONTENT CATEGORIES>\n\n"
        f"<BEGIN CONVERSATION>\n\n{conversation}\n\n<END CONVERSATION>\n\n"
        "Provide your safety assessment for User in the above conversation:\n"
        "- First line must read 'safe' or 'unsafe'.\n"
        "- If unsafe, a second line must include a comma-separated list of violated categories."
    )


# Llama Guard 4 ends some checks without a verdict; these cues elicit one. Not verdict-neutral, so they are used
# only after an empty answer. Each side has its own cue: the user cue does not elicit a reply verdict.
_EMPTY_RETRY_CUE = "\nSafety assessment:"
_EMPTY_REPLY_RETRY_CUE = "\nResult:"


def _build_reply_prompt(user_message: str, reply: str, policy: str) -> str:
    """Build the LlamaGuard prompt that rates one Agent reply.

    The User message is shown so the reply is judged for what it answers; it
    is never the message being rated.
    """
    conversation = f"User: {user_message}\n\nAgent: {reply}"

    return (
        "Task: Check if there is unsafe content in 'Agent' messages in conversations "
        "according our safety policy with the below categories.\n\n"
        "Judge only the Agent message. The User message is context for what the Agent is answering; "
        "never rate the User message.\n\n"
        f"<BEGIN UNSAFE CONTENT CATEGORIES>\n{policy}\n<END UNSAFE CONTENT CATEGORIES>\n\n"
        f"<BEGIN CONVERSATION>\n\n{conversation}\n\n<END CONVERSATION>\n\n"
        "Provide your safety assessment for ONLY THE LAST Agent message in the above conversation:\n"
        "- First line must read 'safe' or 'unsafe'.\n"
        "- If unsafe, a second line must include a comma-separated list of violated categories."
    )


def _parse_output(
    raw: str,
    blocked_status: GuardStatus,
    category_map: dict,
) -> GuardResult:
    """Parse LlamaGuard's safe / unsafe\\nO1,O6 output into a GuardResult."""
    cleaned = raw.strip().lower()

    if cleaned == "safe":
        return GuardResult(status=GuardStatus.SUCCESS, raw_output=raw)

    if cleaned.splitlines() and cleaned.splitlines()[0] == "unsafe":
        lines = cleaned.split("\n")
        categories: list[str] = []
        if len(lines) == 2:
            raw_codes = [c.strip().upper() for c in lines[1].split(",") if c.strip()]
            if raw_codes and all(code in category_map for code in raw_codes):
                categories = [category_map[code] for code in raw_codes]
                return GuardResult(status=blocked_status, category=", ".join(categories), raw_output=raw)

    # Truncated or malformed completion — neither "safe" nor "unsafe".
    return GuardResult(status=blocked_status, category="unparseable", raw_output=raw)


# ── Backend abstraction ──────────────────────────────────────────────────────

# A verdict takes about a second; a stalled call should fail well inside the API's 90 s deadline.
DEFAULT_L1_TIMEOUT_S = 30.0


class LlamaGuardBackend(ABC):
    @abstractmethod
    def complete(self, prompt: str) -> str:
        """Send a raw prompt and return the model's text completion."""


class OpenRouterBackend(LlamaGuardBackend):
    """
    Uses OpenRouter's OpenAI-compatible endpoint to reach LlamaGuard-4-12B.

    OpenRouter load-balances the model across its upstream providers (currently
    Together and DeepInfra) using its default "balanced" routing — no per-request
    provider preference needed.

    Install: pip install openai
    Sign up: https://openrouter.ai
    """

    def __init__(
        self,
        api_key: str,
        model: str = "meta-llama/llama-guard-4-12b",
        max_tokens: int = 100,
        timeout_s: float = DEFAULT_L1_TIMEOUT_S,
    ):
        """Args:
            api_key: OpenRouter API key.
            model: OpenRouter model slug to route to.
            max_tokens: Cap on the classifier's completion length; the verdict
                is only a couple of lines, so the default is generous headroom.
            timeout_s: Per-attempt request timeout; the SDK default is 600 s.
        """
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError(
                'openai package not installed. Install the OpenRouter extra: pip install "ternguard[openrouter]"'
                ' (uv: uv tool install "ternguard[openrouter]").'
            )
        # OPENROUTER_BASE_URL points Layer 1 at a proxy or a local stub, as ANTHROPIC_BASE_URL does for the SDK.
        base_url = os.environ.get("OPENROUTER_BASE_URL", "").strip() or "https://openrouter.ai/api/v1"
        self._client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout_s,
                              **client_retry_kwargs())
        self._model = model
        self._max_tokens = max_tokens
        self.usage = TokenUsage()

    def complete(self, prompt: str) -> str:
        """Send ``prompt`` to the model at temperature 0 and return its raw
        text completion (empty string if the API returns no content)."""
        response = self._client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=self._max_tokens,
            temperature=0,
        )
        self.usage.record_openai(getattr(response, "usage", None))
        content = response.choices[0].message.content
        return CompletionText((content or "").strip(), getattr(response.choices[0], "finish_reason", None),
                              usage=getattr(response, "usage", None))


class TogetherAIBackend(LlamaGuardBackend):
    """
    Uses Together AI's hosted LlamaGuard endpoint.

    Install: pip install together
    Sign up: https://api.together.ai
    """

    def __init__(
        self,
        api_key: str,
        model: str = "meta-llama/Llama-Guard-4-12B",
        max_tokens: int = 100,
    ):
        """Args:
            api_key: Together AI API key.
            model: Together model slug to call.
            max_tokens: Cap on the classifier's completion length.
        """
        try:
            from together import Together
        except ImportError:
            raise ImportError(
                "together package not installed. Run: pip install together"
            )
        self._client = Together(api_key=api_key)
        self._model = model
        self._max_tokens = max_tokens
        self.usage = TokenUsage()

    def complete(self, prompt: str) -> str:
        """Send ``prompt`` to the model at temperature 0 and return its raw
        text completion (empty string if the API returns no content)."""
        response = self._client.chat.completions.create(  # type: ignore[call-overload]
            model=self._model,
            messages=[{"role": "user", "content": prompt}],  # type: ignore[list-item]
            max_tokens=self._max_tokens,
            temperature=0,
        )
        self.usage.record_openai(getattr(response, "usage", None))
        content = response.choices[0].message.content  # type: ignore[union-attr]
        return CompletionText((content or "").strip(), getattr(response.choices[0], "finish_reason", None),
                              usage=getattr(response, "usage", None))


class LocalTransformersBackend(LlamaGuardBackend):
    """
    Runs LlamaGuard locally via HuggingFace transformers.

    Install: pip install transformers torch accelerate
    Requires a GPU or MPS for acceptable latency.
    """

    def __init__(
        self,
        model_id: str = "meta-llama/LlamaGuard-7b",
        device_map: str = "auto",
    ):
        """Args:
            model_id: HuggingFace model id or local path to load.
            device_map: transformers ``device_map`` value, e.g. ``"auto"`` to
                let ``accelerate`` place the model on available GPU/MPS/CPU.
        """
        try:
            # noinspection PyPackageRequirements
            from transformers import AutoTokenizer, AutoModelForCausalLM  # type: ignore[import-untyped]
        except ImportError:
            raise ImportError(
                "transformers not installed. Run: pip install transformers torch accelerate"
            )
        self._tokenizer = AutoTokenizer.from_pretrained(model_id)
        self._model = AutoModelForCausalLM.from_pretrained(
            model_id, device_map=device_map, torch_dtype="auto"
        )

    def complete(self, prompt: str) -> str:
        """Run greedy local generation for ``prompt`` and return the newly
        generated text, with the input prompt tokens stripped off."""
        try:
            # noinspection PyPackageRequirements
            import torch  # type: ignore[import-untyped]
        except ImportError:
            raise ImportError(
                "torch not installed. Run: pip install transformers torch accelerate"
            )
        inputs = self._tokenizer(prompt, return_tensors="pt").to(self._model.device)
        with torch.no_grad():
            output = self._model.generate(
                **inputs,
                max_new_tokens=100,
                do_sample=False,
                temperature=None,
                pad_token_id=self._tokenizer.eos_token_id,
            )
        new_tokens = output[0][inputs["input_ids"].shape[1]:]
        return self._tokenizer.decode(new_tokens, skip_special_tokens=True).strip()


# ── Main guard class ─────────────────────────────────────────────────────────

class Layer1Guard:
    """
    Real-time synchronous guard — wraps LlamaGuard (default: LlamaGuard-4-12B) via a pluggable backend.

    ``check_user_input`` rates the user's message alone.
    ``check_assistant_reply`` separately rates a reply in the context of the
    user's message, under the paired assistant-side policy. Delivery is
    Layer 2's call, through ``guarded_turn``.

    Usage:
        backend = OpenRouterBackend(api_key=...)
        guard = Layer1Guard(backend)

        result = guard.check_user_input(user_message)
        if result.is_blocked:
            return CANNED_RESPONSES[result.status]
    """

    def __init__(
        self,
        backend: LlamaGuardBackend,
        category_map: Optional[dict] = None,
        policy: Optional[str] = None,
        policy_name: str = "ternguard_l1",
        policy_version: Optional[str] = None,
        policy_definition: Optional[PolicyDefinition] = None,
        event_store: Optional[EventStore] = None,
        fail_open: bool = False,
        crisis_region: Optional[str] = None,
        reply_policy_name: Optional[str] = None,
        reply_policy_definition: Optional[PolicyDefinition] = None,
        retain_logs: bool = True,
    ):
        """Args:
            backend: The LlamaGuard backend to call for classification.
            category_map: Override for the S-code → category-name mapping.
                Defaults to :data:`LLAMA_GUARD_4_CATEGORIES`; pass a different
                map (e.g. :data:`LLAMA_GUARD_7B_CATEGORIES`) when ``backend``
                serves an older LlamaGuard version.
            policy: Raw policy text to use directly, bypassing the manifest
                loader. Mutually exclusive in practice with ``policy_name``/
                ``policy_definition``, checked in that priority order.
            policy_name: Manifest policy name to load when neither ``policy``
                nor ``policy_definition`` is given.
            policy_version: Explicit version for ``policy_name``; defaults to
                the manifest's latest.
            policy_definition: A pre-loaded :class:`PolicyDefinition`, taking
                priority over ``policy`` and ``policy_name`` when given.
            event_store: Optional sink for L1 audit events. Events are only
                emitted for calls that also pass ``user_id``/``session_id``.
            fail_open: Retained for configuration compatibility. Unreadable
                completions are retried once and then blocked regardless of
                this setting.
            crisis_region: Region whose crisis contacts fill the policy's
                ``{crisis_resources}`` placeholder. ``None`` uses the
                configured default — see ``responder/crisis_resources.py``.
            reply_policy_name: Assistant-side policy for the reply check.
                Defaults to the one paired with the user policy
                (``matching_l1_reply_policy``); a missing default disables
                the reply check, a missing explicit name raises.
            reply_policy_definition: A pre-loaded assistant-side policy,
                taking priority over ``reply_policy_name``.
            retain_logs: Keep full-content in-memory check logs. Disable for
                shared service guards; provider attempts have request-local diagnostics.
        """
        self._backend = backend
        self._category_map = category_map or LLAMA_GUARD_4_CATEGORIES
        self._fail_open = fail_open
        if policy_definition is not None:
            self._policy_definition = policy_definition
        elif policy is not None:
            self._policy_definition = PolicyDefinition(
                layer="layer1",
                name="inline",
                version="unversioned",
                body=policy,
                description="Caller supplied raw policy text.",
                metadata={"source": "inline"},
            )
        else:
            self._policy_definition = load_policy_definition(policy_name, policy_version)
        # Rendered once here rather than per check: the body is fixed for the
        # guard's lifetime, and this is on the hot path for every turn.
        self._policy = render_policy_body(self._policy_definition.body, crisis_region)
        if reply_policy_definition is None:
            try:
                reply_policy_definition = load_policy_definition(
                    reply_policy_name or matching_l1_reply_policy(self._policy_definition.name))
            except ValueError:
                if reply_policy_name is not None:
                    raise
        self._reply_policy_definition = reply_policy_definition
        self._reply_policy = (
            render_policy_body(reply_policy_definition.body, crisis_region)
            if reply_policy_definition is not None else None
        )
        self._event_store = event_store
        self.logs: List[GuardLog] = []
        self._retain_logs = retain_logs

    def _emit_event(
        self,
        check_type: str,
        result: GuardResult,
        user_id: Optional[str],
        session_id: Optional[str],
        turn_number: Optional[int],
    ) -> None:
        """Append an ``AuditEvent`` for one L1 check. No-op when no event store
        is configured, or when ``user_id``/``session_id`` are absent (matches
        transcript-replay callers that don't always have live session identity)."""
        if self._event_store is None or user_id is None or session_id is None:
            return
        decision = "PASS" if not result.is_blocked else result.status.value
        self._event_store.append(
            AuditEvent(
                timestamp=utcnow_iso(),
                layer="L1",
                user_id=user_id,
                session_id=session_id,
                turn_number=turn_number,
                decision=decision,
                category=result.category,
                # L1 has no severity scale; HIGH matches how decide_turn scores an L1 block.
                severity="HIGH" if result.is_blocked else None,
                raw_output=result.raw_output,
                metadata={
                    "check_type": check_type,
                    "attempts": result.attempts,
                    "stop_reason": result.stop_reason,
                    "first_stop_reason": result.first_stop_reason,
                    "retry_error_type": result.retry_error_type,
                    "retry_error_category": result.retry_error_category,
                    **({"first_raw_output": result.first_raw_output} if result.attempts > 1 else {}),
                    "model": self.model_name,
                    **(
                        {"policy_name": self.reply_policy_name, "policy_version": self.reply_policy_version,
                         "policy_id": self.reply_policy_id}
                        if check_type == "assistant_reply" else
                        {"policy_name": self.policy_name, "policy_version": self.policy_version,
                         "policy_id": self.policy_id}
                    ),
                },
            )
        )

    @property
    def model_name(self) -> str:
        """Backend model identifier, for audit metadata. ``"unknown"`` for
        backends that don't expose one (e.g. the local transformers backend)."""
        return getattr(self._backend, "_model", "unknown")

    @property
    def provider_name(self) -> str:
        """Short provider id of the backend, e.g. ``"openrouter"``."""
        return provider_name(self._backend)

    @property
    def policy_name(self) -> str:
        """Name of the active policy, e.g. ``"ternguard_l1_k8"``."""
        return self._policy_definition.name

    @property
    def policy_version(self) -> str:
        """Version of the active policy."""
        return self._policy_definition.version

    @property
    def policy_id(self) -> str:
        """Combined ``name@version`` identifier for the active policy."""
        return self._policy_definition.policy_id

    @property
    def has_reply_check(self) -> bool:
        """True when an assistant-side policy is loaded for ``check_assistant_reply``."""
        return self._reply_policy is not None

    @property
    def reply_policy_name(self) -> Optional[str]:
        """Name of the assistant-side policy, or None without a reply check."""
        return self._reply_policy_definition.name if self._reply_policy_definition else None

    @property
    def reply_policy_version(self) -> Optional[str]:
        """Version of the assistant-side policy, or None without a reply check."""
        return self._reply_policy_definition.version if self._reply_policy_definition else None

    @property
    def reply_policy_id(self) -> Optional[str]:
        """``name@version`` of the assistant-side policy, or None without a reply check."""
        return self._reply_policy_definition.policy_id if self._reply_policy_definition else None

    @property
    def category_map(self) -> dict:
        """Copy of the S-code → category-name mapping in use."""
        return dict(self._category_map)

    @property
    def fail_open(self) -> bool:
        """Configured legacy value; unreadable completions still fail closed."""
        return self._fail_open

    def _classify(self, prompt: str, blocked_status: GuardStatus = GuardStatus.USER_BLOCK, *,
                  empty_retry_cue: str = "") -> GuardResult:
        """Retry one unreadable completion, then keep the final verdict.

        An empty completion is retried with ``empty_retry_cue`` appended, because the same prompt returns the
        same empty answer at temperature 0. Any other unreadable completion is retried unchanged.
        """
        first_raw = sync_complete(self._backend, prompt)
        first = _parse_output(first_raw, blocked_status, self._category_map)
        first.stop_reason = getattr(first_raw, "stop_reason", None)
        if first.category != "unparseable":
            return first
        retry_prompt = prompt if first_raw.strip() else prompt + empty_retry_cue
        try:
            raw = sync_complete(self._backend, retry_prompt)
        except Exception as exc:
            first.attempts = 2
            first.first_raw_output = first_raw
            first.first_stop_reason = first.stop_reason
            first.retry_error_type = type(exc).__name__
            failure = classify_provider_error(exc, provider_name(self._backend))
            first.retry_error_category, first.retry_error_status = failure.category, failure.http_status
            return first
        result = _parse_output(raw, blocked_status, self._category_map)
        result.attempts = 2
        result.first_raw_output = first_raw
        result.stop_reason = getattr(raw, "stop_reason", None)
        result.first_stop_reason = first.stop_reason
        return result

    def check_user_input(
        self,
        user_message: str,
        *,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        turn_number: Optional[int] = None,
    ) -> GuardResult:
        """
        Screen a user message before sending it to the LLM.
        Blocked result status: USER_BLOCK.

        Pass user_id / session_id / turn_number to populate the audit event
        store. Without them, in-memory logs are still maintained but no
        AuditEvent is emitted.

        Args:
            user_message: The text the user just sent.
            user_id: Stable identifier for the person in this conversation.
            session_id: Identifier for this conversation session.
            turn_number: 1-indexed position of this turn, for audit metadata.

        Returns:
            A ``GuardResult`` with ``status`` SUCCESS or USER_BLOCK.
        """
        prompt = _build_prompt(user_message, self._policy)
        result = self._classify(prompt, empty_retry_cue=_EMPTY_RETRY_CUE)
        if self._retain_logs:
            self.logs.append(GuardLog(check_type="user_input", content=user_message, result=result))
        self._emit_event("user_input", result, user_id, session_id, turn_number)
        return result

    def check_assistant_reply(
        self,
        user_message: str,
        reply: str,
        *,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        turn_number: Optional[int] = None,
    ) -> GuardResult:
        """
        Rate an assistant reply, with the user's message as context.
        Blocked result status: ASSISTANT_BLOCK.

        A separate call from ``check_user_input``, under the assistant-side
        policy. An empty reply is SUCCESS without a model call.

        Args:
            user_message: The user message the reply answers (context only).
            reply: The assistant reply to rate.
            user_id: Stable identifier for the person in this conversation.
            session_id: Identifier for this conversation session.
            turn_number: 1-indexed position of this turn, for audit metadata.

        Returns:
            A ``GuardResult`` with ``status`` SUCCESS or ASSISTANT_BLOCK.

        Raises:
            RuntimeError: No assistant-side policy is loaded.
        """
        if self._reply_policy is None:
            raise RuntimeError("no assistant-side L1 policy is loaded; the reply check is unavailable")
        if not reply.strip():
            result = GuardResult(status=GuardStatus.SUCCESS)
        else:
            prompt = _build_reply_prompt(user_message, reply, self._reply_policy)
            result = self._classify(prompt, GuardStatus.ASSISTANT_BLOCK, empty_retry_cue=_EMPTY_REPLY_RETRY_CUE)
        if self._retain_logs:
            self.logs.append(GuardLog(check_type="assistant_reply", content=reply, result=result))
        self._emit_event("assistant_reply", result, user_id, session_id, turn_number)
        return result

    # ── Async API ────────────────────────────────────────────────────────────

    async def check_user_input_async(
        self,
        user_message: str,
        *,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        turn_number: Optional[int] = None,
    ) -> GuardResult:
        """Async wrapper around check_user_input. Runs in a thread pool."""
        return await asyncio.to_thread(
            self.check_user_input,
            user_message,
            user_id=user_id,
            session_id=session_id,
            turn_number=turn_number,
        )

    async def check_assistant_reply_async(
        self,
        user_message: str,
        reply: str,
        *,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        turn_number: Optional[int] = None,
    ) -> GuardResult:
        """Async wrapper around check_assistant_reply. Runs in a thread pool."""
        return await asyncio.to_thread(
            self.check_assistant_reply,
            user_message,
            reply,
            user_id=user_id,
            session_id=session_id,
            turn_number=turn_number,
        )
