"""Versioned policy loader for the Layer 2 multi-turn analyzer.

Policies are manifest-backed — see ``ternguard/policy_configs/layer2/`` and
``ternguard.policy_config`` for the manifest + body-file format. The policy
string is injected into the analyzer's system prompt at runtime; the analyzer
itself contains only the fixed framing (persona, JSON output format), making
the policy operator-tunable without analyzer code changes.

Built-in policies
    default     General-purpose L2 policy with fourteen categories,
                including eating_disorder_trajectory and
                bullying_harassment_escalation.

Adding a custom policy
    1. Create policies/layer2/my_policy.json with name, version, and body_file.
    2. Create policies/layer2/my_policy.md with the policy text.
    3. Use: Layer2Analyzer(policy_name="my_policy", policy_version="...")
       or set TERNGUARD_POLICY_DIR to an external policy directory.

Usage
    from ternguard.layer2.policies import load_policy, load_policy_definition, list_policies
    policy = load_policy("default")
    definition = load_policy_definition("default")
    print(definition.version)
    print(list_policies())   # ["default", ...]
"""

from ...policy_config import (
    PolicyDefinition,
    list_policy_definitions as _list_config_definitions,
    load_policy as _load_config_policy,
    load_policy_definition as _load_config_definition,
)


def load_policy_definition(name: str, version: str | None = None) -> PolicyDefinition:
    """Load a versioned L2 policy definition by name.

    Args:
        name: The policy name (e.g. ``"default"``), optionally ``name@version``.

    Returns:
        A :class:`PolicyDefinition` including text, version, and source path.

    Raises:
        ValueError: If no policy with the given name exists.
    """
    return _load_config_definition("layer2", name, version)


def load_policy(name: str, version: str | None = None) -> str:
    """Load an L2 policy string by name."""
    return _load_config_policy("layer2", name, version)


def list_policy_definitions() -> list[PolicyDefinition]:
    """Return configured L2 policy definitions."""
    return _list_config_definitions("layer2")


def list_policies() -> list[str]:
    """Return a sorted list of all available L2 policy names."""
    return sorted({p.name for p in list_policy_definitions()})


__all__ = ["load_policy", "load_policy_definition", "list_policy_definitions", "list_policies"]
