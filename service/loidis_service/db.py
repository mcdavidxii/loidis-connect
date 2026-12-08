"""Database connection (docs/DATABASE.md). SQLAlchemy Core only, no ORM.

Passwords come from the environment, never from the repo. Three roles:
  loidis_owner         owns the tables and runs migrations (alembic)
  loidis_app           what the service uses: no UPDATE or DELETE on audit_log
  loidis_audit_reader  SELECT on audit_log only
"""

from __future__ import annotations

import os

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL

ROLES = {
    "owner": ("loidis_owner", "LOIDIS_DB_OWNER_PASSWORD"),
    "app": ("loidis_app", "LOIDIS_DB_APP_PASSWORD"),
    "audit_reader": ("loidis_audit_reader", "LOIDIS_DB_AUDIT_READER_PASSWORD"),
}


def url_for(role: str, env: dict | None = None) -> URL:
    env = os.environ if env is None else env
    user, pw_var = ROLES[role]
    password = env.get(pw_var)
    if not password:
        raise RuntimeError(f"{pw_var} is not set (see service/.env.example).")
    return URL.create(
        "postgresql+psycopg", username=user, password=password,
        host=env.get("LOIDIS_DB_HOST", "127.0.0.1"), port=int(env.get("LOIDIS_DB_PORT", "5433")),
        database=env.get("LOIDIS_DB_NAME", "loidis"))


def make_engine(role: str = "app", env: dict | None = None) -> Engine:
    return create_engine(url_for(role, env), pool_pre_ping=True)
