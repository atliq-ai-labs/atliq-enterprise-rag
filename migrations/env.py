"""Alembic environment: the database comes from ``DATABASE_URL`` (the same variable the service reads)."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine, pool

from atliq_rag.config import Settings

config = context.config


def _url() -> str:
    explicit = config.get_main_option("sqlalchemy.url")
    return explicit or Settings.from_env().sqlalchemy_url


def run_migrations_offline() -> None:
    context.configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
