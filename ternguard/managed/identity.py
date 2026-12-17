"""Authenticated tenant authority; no body field or state reference grants access."""

from dataclasses import dataclass

from .store import error


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    principal_id: str
    permissions: frozenset[str]
    user_refs: frozenset[str] | None = None
    allow_legacy_l2: bool = False

    def __post_init__(self):
        if any(not isinstance(value, str) or not value.strip() or len(value) > 128
               for value in (self.tenant_id, self.principal_id)):
            raise ValueError("tenant and principal identity are required")
        allowed = {"create", "read", "moderate", "retry", "admin", "advisory"}
        if not isinstance(self.permissions, frozenset) or not self.permissions or not self.permissions <= allowed:
            raise ValueError("managed permissions must be explicit and supported")
        if self.user_refs is not None and (not isinstance(self.user_refs, frozenset)
                                           or any(not isinstance(value, str) or not value.strip() for value in self.user_refs)):
            raise ValueError("user_refs must contain pseudonymous strings")
        if not isinstance(self.allow_legacy_l2, bool):
            raise ValueError("allow_legacy_l2 must be boolean")

    def require(self, permission):
        if permission not in self.permissions:
            raise error(403, "forbidden")

    def authorize_owner(self, user_ref):
        if self.user_refs is not None and user_ref not in self.user_refs:
            raise error(404, "not_found")
