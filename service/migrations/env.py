"""Alembic environment. Runs as the owner role; the URL is built from the environment
(loidis_service.db), never stored. Tests pass an open connection in config.attributes."""

from alembic import context

from loidis_service.db import make_engine

config = context.config


def run() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()
        return
    with make_engine("owner").connect() as conn:
        context.configure(connection=conn, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()
        conn.commit()


run()
