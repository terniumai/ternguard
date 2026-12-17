"""Layer 1: synchronous per-turn guard.

Re-exports the pluggable ``Layer1Guard`` (backed by LlamaGuard on Together AI,
OpenRouter, or a local transformers model) and the L1 policy loader. Layer 1
is the only layer that runs on every single message, before the user's text
is accepted and again before the assistant's draft is shown — see
``ternguard.guarded_turn_orchestrator`` for how the two checks are sequenced.
"""

from .guard import (
    Layer1Guard,
    LocalTransformersBackend,
    OpenRouterBackend,
    TogetherAIBackend,
    LLAMA_GUARD_4_CATEGORIES,
)
from .policies import load_policy, load_policy_definition, list_policy_definitions, list_policies

__all__ = [
    "Layer1Guard",
    "OpenRouterBackend",
    "TogetherAIBackend",
    "LocalTransformersBackend",
    "LLAMA_GUARD_4_CATEGORIES",
    "list_policies",
    "list_policy_definitions",
    "load_policy",
    "load_policy_definition",
]
