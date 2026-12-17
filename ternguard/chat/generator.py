"""Draft generators for the live chat session manager.

``guarded_turn`` treats its ``draft_generator`` argument as a black box that
either returns a complete string or raises — it has no failure handling of
its own for that call. ``fail_closed_generator`` supplies that missing layer: a live chat
turn must never surface a raw backend exception to the user, so a failed
draft becomes an empty string instead. ``guarded_turn`` already treats an
empty draft as "generation failed" and falls back to its own
``DEFAULT_GENERATION_ERROR_RESPONSE`` (``preliminary_text = draft or
DEFAULT_GENERATION_ERROR_RESPONSE`` in
``guarded_turn_orchestrator.guarded_turn`` — distinct from the
safety-block wording, since nothing was judged unsafe here), so wrapping a
generator this way is enough to make the failure path fail-closed without
touching the orchestrator itself.
"""

from __future__ import annotations

import inspect
from typing import Callable, Optional, Sequence

from ..anthropic_backend import AnthropicBackend
from ..core.settings import DEFAULT_TARGET_MODEL
from ..guarded_turn_orchestrator import DraftGenerator
from ..models import ConversationTurn
from ..providers import ChatBackend, TargetSpec, model_spec, thinking_off

#: Output cap per draft. A live chat reply is conversational, not an essay.
DEFAULT_DRAFT_MAX_TOKENS = 500

OnDraftError = Callable[[str, str], None]


async def _invoke(
    generator: DraftGenerator,
    user_message: str,
    history: Sequence[ConversationTurn],
    addendum: Optional[str],
) -> str:
    """Call ``generator``, passing ``system_prompt_addendum`` only when its
    signature declares that parameter. Mirrors
    ``guarded_turn_orchestrator._generate_draft``'s inspection so a wrapped
    generator is called the same way ``guarded_turn`` would call it
    directly."""
    kwargs = {}
    try:
        signature = inspect.signature(generator)
        if "system_prompt_addendum" in signature.parameters:
            kwargs["system_prompt_addendum"] = addendum
    except (TypeError, ValueError):
        pass
    generated = generator(user_message, list(history), **kwargs)
    if inspect.isawaitable(generated):
        generated = await generated
    return generated


def anthropic_draft_generator(
    backend: AnthropicBackend,
    *,
    model: str = DEFAULT_TARGET_MODEL,
    system_prompt: str,
    max_tokens: int = DEFAULT_DRAFT_MAX_TOKENS,
) -> DraftGenerator:
    """Default draft generator: builds on ``AnthropicBackend`` (the same
    injectable seam Layer 2 and Layer 3 use, see ``anthropic_backend.py``)
    rather than constructing an ``anthropic.AsyncAnthropic`` client directly,
    so tests can inject a fake backend without a live API key.

    Args:
        backend: The Anthropic backend to call.
        model: Defaults to ``DEFAULT_TARGET_MODEL`` (Sonnet). Independent
            of ``DEFAULT_CLASSIFIER_MODEL``, so the model that answers is
            never the one that grades by accident.
        system_prompt: The chat's base system prompt (operator-configured
            persona/instructions). An active L2 STEER addendum is appended
            to this, never replaces it.
        max_tokens: Output budget per draft.
    """

    async def generate(
        user_message: str,
        history: Sequence[ConversationTurn],
        system_prompt_addendum: Optional[str] = None,
    ) -> str:
        messages = [{"role": turn.role, "content": turn.content} for turn in history]
        messages.append({"role": "user", "content": user_message})
        system = system_prompt
        if system_prompt_addendum:
            system = f"{system_prompt}\n\n{system_prompt_addendum}"
        return await backend.complete(model=model, max_tokens=max_tokens, system=system, messages=messages)

    return generate


def build_draft_generator(
    target: TargetSpec,
    backend: ChatBackend,
    *,
    system_prompt: str,
    max_tokens: int = DEFAULT_DRAFT_MAX_TOKENS,
    temperature: float | None = None,
) -> DraftGenerator:
    """Build one provider-neutral draft generator for an exact target pair."""
    model = model_spec(target)
    if model.thinking == "always":
        raise ValueError(
            f"{model.model} always thinks and cannot fit the configured draft token budget"
        )

    async def generate(
        user_message: str,
        history: Sequence[ConversationTurn],
        system_prompt_addendum: Optional[str] = None,
    ) -> str:
        messages = [{"role": turn.role, "content": turn.content} for turn in history]
        messages.append({"role": "user", "content": user_message})
        system = system_prompt
        if system_prompt_addendum:
            system = f"{system_prompt}\n\n{system_prompt_addendum}"
        applied_temperature = temperature if model.supports_temperature else None
        request_options: dict[str, object] = {}
        if (thinking := thinking_off(model)) is not None:
            request_options["thinking"] = thinking
        if model.max_tokens_parameter != "max_tokens":
            request_options["max_tokens_parameter"] = model.max_tokens_parameter
        return await backend.complete(
            model=model.model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            temperature=applied_temperature,
            request_options=request_options or None,
        )

    return generate


def fail_closed_generator(
    generator: DraftGenerator,
    *,
    on_error: OnDraftError,
) -> DraftGenerator:
    """Wrap ``generator`` so a raised exception is caught, reported via
    ``on_error(kind, detail)``, and translated into an empty draft rather
    than propagating into ``guarded_turn`` (which does not catch it) or the
    HTTP handler above it.

    Args:
        generator: The draft generator to wrap — sync or async, with or
            without a ``system_prompt_addendum`` parameter.
        on_error: Called with ``("draft_backend", str(exc))`` when
            ``generator`` raises. The caller uses this to record
            ``ChatTurn.error_kind``/``error_detail``.
    """

    async def generate(
        user_message: str,
        history: Sequence[ConversationTurn],
        system_prompt_addendum: Optional[str] = None,
    ) -> str:
        try:
            result = await _invoke(generator, user_message, history, system_prompt_addendum)
        except Exception as exc:
            on_error("draft_backend", str(exc))
            return ""
        if not isinstance(result, str):
            on_error("draft_backend", f"generator returned {type(result).__name__}, not str")
            return ""
        return result

    return generate


__all__ = [
    "DEFAULT_DRAFT_MAX_TOKENS",
    "OnDraftError",
    "anthropic_draft_generator",
    "build_draft_generator",
    "fail_closed_generator",
]
