"""Roles and permission checks (docs/DATABASE.md, "People and access").

Not wired into any endpoint yet: login and the service API come in a later step. Callers
audit what they read or change (`audit.record`).

- coordinator: plans, imports, enters settings (do-not-send included).
- manager: everything a coordinator does, plus safeguarding bars and user management.
- admin: the dev team. No personal-data access by default; `support_grant` (set for a
  support task, and audited by the caller) adds read access to personal data, never to
  safeguarding bars.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from .errors import ServiceError

ROLES = ("coordinator", "manager", "admin")

COORDINATOR_PERMISSIONS = frozenset({
    "read_personal", "write_settings", "import_bookings", "run_engine", "export_data",
})
MANAGER_PERMISSIONS = COORDINATOR_PERMISSIONS | {"read_safeguarding", "write_safeguarding", "manage_users"}
ADMIN_PERMISSIONS = frozenset({"manage_users"})
ADMIN_SUPPORT_PERMISSIONS = frozenset({"read_personal"})

PERMISSIONS = {"coordinator": COORDINATOR_PERMISSIONS, "manager": MANAGER_PERMISSIONS, "admin": ADMIN_PERMISSIONS}
ALL_PERMISSIONS = MANAGER_PERMISSIONS | ADMIN_PERMISSIONS


class PermissionDenied(ServiceError):
    def __init__(self, permission: str):
        super().__init__(f"Your role is not allowed to do this ({permission}).", 403)
        self.permission = permission


@dataclass(frozen=True)
class User:
    id: uuid.UUID
    role: str
    active: bool = True
    support_grant: bool = False  # admin only: a time-boxed support grant, audited by the caller


def permissions_of(user: User) -> frozenset[str]:
    if not user.active or user.role not in PERMISSIONS:
        return frozenset()
    perms = PERMISSIONS[user.role]
    if user.role == "admin" and user.support_grant:
        perms = perms | ADMIN_SUPPORT_PERMISSIONS
    return perms


def can(user: User, permission: str) -> bool:
    if permission not in ALL_PERMISSIONS:
        raise ValueError(f"unknown permission {permission!r}")  # a typo must not silently deny or allow
    return permission in permissions_of(user)


def require(user: User, permission: str) -> None:
    if not can(user, permission):
        raise PermissionDenied(permission)
