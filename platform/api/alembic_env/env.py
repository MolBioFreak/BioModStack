"""Alembic migration environment for BioModStack Control Platform.

Uses SQLAlchemy Base.metadata with render_as_batch=True on SQLite and native
Postgres DDL (render_as_batch=False) on PostgreSQL.
"""
from __future__ import annotations

from logging.config import fileConfig
from pathlib import Path
import sys

from sqlalchemy import create_engine, pool

_API_ROOT = Path(__file__).resolve().parents[1]
_REPO_ROOT = _API_ROOT.parent.parent
for _path in (str(_REPO_ROOT), str(_API_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from database import Base
import metric_models  # noqa: F401  # noqa: E402
from db_dialect import (  # noqa: E402
    configure_engine_dialect,
    is_sqlite_url,
    resolve_sync_database_url,
)

try:
    from alembic import context
except ModuleNotFoundError:  # pragma: no cover - optional until alembic is installed
    context = None  # type: ignore[assignment]

target_metadata = Base.metadata


def get_url() -> str:
    """Resolve synchronous migration URL from Alembic -x, config, or BMS_DATABASE_URL."""
    configured = ""
    if context is not None and getattr(context, "config", None) is not None:
        x_args = context.get_x_argument(as_dictionary=True)
        configured = str(x_args.get("db_url") or context.config.get_main_option("sqlalchemy.url") or "").strip()
    return resolve_sync_database_url(configured or None)


def run_migrations_offline() -> None:
    """Run migrations in offline mode (SQL script emission without a live DB connection)."""
    if context is None:
        raise RuntimeError("alembic is required to run migrations")
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        render_as_batch=is_sqlite_url(url),
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in online mode against SQLite (batch DDL) or PostgreSQL (native DDL)."""
    if context is None:
        raise RuntimeError("alembic is required to run migrations")
    url = get_url()
    connect_args = {"timeout": 30} if is_sqlite_url(url) else {}
    connectable = create_engine(url, poolclass=pool.NullPool, connect_args=connect_args)
    configure_engine_dialect(connectable, register_sha256=True)
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
                render_as_batch=(connection.dialect.name == "sqlite"),
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


def _run_from_alembic_cli() -> None:
    if context is None or getattr(context, "config", None) is None:
        return
    config = context.config
    if config.config_file_name is not None:
        fileConfig(config.config_file_name, disable_existing_loggers=False)
    if context.is_offline_mode():
        run_migrations_offline()
    else:
        run_migrations_online()


_run_from_alembic_cli()
