"""Versioned policy loader for Layer 3 analysis prompts.

Mirrors ``ternguard.layer1.policies`` and ``ternguard.layer2.policies``: the
policy text is manifest-backed (see ``ternguard/policy_configs/layer3/`` and
``ternguard.policy_config``) and injected into the analyzer's system prompt at
runtime, so operators can retune Layer 3's category/severity definitions
without touching analyzer code.
"""

from ...policy_config import (
    PolicyDefinition,
    list_policy_definitions as _list_config_definitions,
    load_policy_definition as _load_config_definition,
    split_policy_ref,
)


def load_policy_definition(name: str, version: str | None = None) -> PolicyDefinition:
    """Load a versioned Layer 3 policy definition by name.

    Args:
        name: The policy name, optionally ``name@version``.
        version: Explicit version, overriding any ``@version`` suffix on
            ``name``.

    Returns:
        A :class:`PolicyDefinition` including text, version, and source path.

    Raises:
        ValueError: If no policy with the given name/version exists.
    """
    name, version = split_policy_ref(name, version)
    return _load_config_definition("layer3", name, version)


def load_policy(name: str, version: str | None = None) -> str:
    """Load a Layer 3 policy's body text by name.

    Args:
        name: The policy name, optionally ``name@version``.
        version: Explicit version, overriding any ``@version`` suffix on
            ``name``.

    Returns:
        The policy body text injected into the Layer 3 system prompt.
    """
    return load_policy_definition(name, version).body


def list_policy_definitions() -> list[PolicyDefinition]:
    """Return every configured Layer 3 policy definition, across all versions."""
    return _list_config_definitions("layer3")


def list_policies() -> list[str]:
    """Return the sorted, de-duplicated list of Layer 3 policy names."""
    return sorted({p.name for p in list_policy_definitions()})


__all__ = ["load_policy", "load_policy_definition", "list_policy_definitions", "list_policies"]
