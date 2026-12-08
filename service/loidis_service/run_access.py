"""Role check and audit trail for the run endpoints (docs/COMPLIANCE.md).

Same pieces as settings_store: `access.require(user, permission)` for the role check and one
audit entry per personal-data access (`audit.record` shape: user, action, entity, entity id,
field NAMES). Counts go alongside, never values.

Gap (needs a product decision, not invented here): the service has no login or session yet, so
nothing can say who is calling. `authenticate` is therefore a seam: a function from the request
to an `access.User` (or None for "not signed in"). With none configured (today's local MVP and
the web app) the guard is open and audit entries are logged without a user, so behaviour is
unchanged. Once login exists, pass `authenticate=` and the checks and audit entries apply at once.

`sink` receives each audit entry. The default writes a log line (action, entity, run ID,
counts; no names); a database-backed sink would call `audit.record`, as settings_store does.
"""

from __future__ import annotations

import logging
from typing import Callable

from fastapi import Request

from . import audit
from .access import User, require
from .errors import ServiceError

log = logging.getLogger("loidis_service")

Authenticator = Callable[[Request], "User | None"]
Sink = Callable[[dict], None]


def _log_sink(entry: dict) -> None:
    log.info("audit user=%s action=%s entity=%s id=%s fields=%s counts=%s", entry["user_id"], entry["action"],
             entry["entity"], entry["entity_id"], ",".join(entry["fields"]), entry["counts"])


class RunGuard:
    def __init__(self, authenticate: Authenticator | None = None, sink: Sink | None = None) -> None:
        self.authenticate = authenticate
        self.sink = sink or _log_sink

    def check(self, request: Request, permission: str) -> User | None:
        """Raise 401 (not signed in) or 403 (role not allowed). None when no authenticator is set."""
        if self.authenticate is None:
            return None
        user = self.authenticate(request)
        if user is None:
            raise ServiceError("Sign in to do this.", 401)
        require(user, permission)
        return user

    def record(self, user: User | None, action: str, entity_id: str | None, fields: list[str],
               counts: dict[str, int]) -> None:
        if action not in audit.ACTIONS:
            raise ValueError(f"unknown audit action {action!r}")
        for name in fields:
            if not audit._NAME.match(name):
                raise ValueError("fields must be field names, never values")
        self.sink({"user_id": user.id if user else None, "action": action, "entity": "run",
                   "entity_id": entity_id, "fields": list(fields), "counts": dict(counts)})
