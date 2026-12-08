"""Append-only audit log (docs/DATABASE.md, "Audit").

`record` stores who did what to which kind of record, and the names of the fields involved.
Never values: the log must not become a second copy of the data. The database role the
service uses can only INSERT into audit_log, and a trigger rejects UPDATE and DELETE.
"""

from __future__ import annotations

import re
import uuid
from typing import Iterable

from sqlalchemy import Connection, text

ACTIONS = ("view", "create", "update", "delete", "export", "import", "login")
_NAME = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")  # a column or field name, not a value


def record(conn: Connection, user_id: uuid.UUID | None, action: str, entity: str,
           entity_id: str | None = None, fields: Iterable[str] = ()) -> None:
    """Add one audit row. `fields` is a list of field names; a dict, or anything that does
    not look like a field name (a name, a postcode, a sentence), is refused."""
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action {action!r}")
    if isinstance(fields, (str, bytes, dict)):
        raise TypeError("fields must be a list of field names, not values")
    names = list(fields)
    if not _NAME.match(entity):
        raise ValueError("entity must be a table or entity name")
    for n in names:
        if not isinstance(n, str) or not _NAME.match(n):
            raise ValueError("fields must be field names (lower case, letters, digits, _ or .), never values")
    conn.execute(
        text("INSERT INTO audit_log (user_id, action, entity, entity_id, fields) "
             "VALUES (:u, :a, :e, :i, :f)"),
        {"u": user_id, "a": action, "e": entity, "i": entity_id, "f": names})
