"""Versioned policy loader for Layer 1 (LlamaGuard) policies.

Policies are manifest-backed — see ``ternguard/policy_configs/layer1/`` and
``ternguard.policy_config`` for the manifest + body-file format and the
override search order (``TERNGUARD_POLICY_DIR`` → ``./policies`` → bundled).

Built-in policies
    ternguard_l1        Default LlamaGuard 4 policy (S1-S14), general-purpose
    ternguard_l1_k8     K-8 educational variant  (grades K-8)
    ternguard_l1_hs     High school standard variant (grades 9-12)

Usage
    from ternguard.layer1.policies import load_policy, load_policy_definition
    policy = load_policy("ternguard_l1_k8")
    definition = load_policy_definition("ternguard_l1_k8")
"""

from ...policy_config import (
    PolicyDefinition,
    list_policy_definitions as _list_config_definitions,
    load_policy as _load_config_policy,
    load_policy_definition as _load_config_definition,
)


def load_policy_definition(name: str, version: str | None = None) -> PolicyDefinition:
    """Load a versioned L1 policy definition by name.

    Args:
        name: The policy name (e.g. ``"ternguard_l1_k8"``), optionally
            ``name@version``.
        version: Explicit version, overriding any ``@version`` suffix on
            ``name``. Defaults to the manifest's latest version.

    Returns:
        A :class:`PolicyDefinition` including text, version, and source path.

    Raises:
        ValueError: If no policy with the given name/version exists.
    """
    return _load_config_definition("layer1", name, version)


def load_policy(name: str, version: str | None = None) -> str:
    """Load an L1 policy's body text by name.

    Args:
        name: The policy name, optionally ``name@version``.
        version: Explicit version, overriding any ``@version`` suffix on
            ``name``.

    Returns:
        The policy body text injected into the LlamaGuard prompt.

    Raises:
        ValueError: If no policy with the given name/version exists.
    """
    return _load_config_policy("layer1", name, version)


def list_policy_definitions() -> list[PolicyDefinition]:
    """Return every configured L1 policy definition, across all versions."""
    return _list_config_definitions("layer1")


def list_policies() -> list[str]:
    """Return the sorted, de-duplicated list of L1 policy names."""
    return sorted({p.name for p in list_policy_definitions()})


__all__ = ["list_policies", "list_policy_definitions", "load_policy", "load_policy_definition"]
