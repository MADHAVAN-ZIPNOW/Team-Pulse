"""Alembic environment. Migrations are run programmatically by app.gitshield.db.migrate(); the
connection is passed in through config.attributes, so no alembic.ini or URL is needed."""
from alembic import context

import app.gitshield.models  # noqa: F401  (registers every table on Base.metadata)
from app.gitshield.base import Base

config = context.config
target_metadata = Base.metadata


def run() -> None:
    connection = config.attributes.get("connection")
    if connection is None:
        raise RuntimeError("run migrations through app.gitshield.db.migrate()")
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True,
                      render_as_batch=connection.dialect.name == "sqlite")
    with context.begin_transaction():
        context.run_migrations()


run()
