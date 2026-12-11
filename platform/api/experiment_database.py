"""Async SQLAlchemy access to the global experiment/workspace SQLite store."""
from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from db_dialect import install_row_size_guard
from experiment_migrations import run_all
from experiment_models import ExperimentBase
from migrations.sqlite_sha256 import register_sqlite_sha256
from paths import get_experiment_db_path, get_experiment_db_url


def _sqlite_path_from_url(url: str) -> Path | None:
    if not url.startswith("sqlite"):
        return None
    if ":///" in url:
        return Path(url.split(":///", 1)[1]).expanduser().resolve()
    parsed = urlparse(url)
    return Path(parsed.path).expanduser().resolve() if parsed.path else None


def create_experiment_engine(url: str | None = None):
    database_url = url or get_experiment_db_url()
    kwargs: dict[str, object] = {"echo": False}
    if database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"timeout": 30}
    engine = create_async_engine(database_url, **kwargs)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine.sync_engine, "connect")
        def _configure_experiment_sqlite(dbapi_connection, _connection_record):
            # Disable pysqlite implicit transactions so SQLAlchemy emits explicit BEGIN
            # before SAVEPOINT (begin_nested()); otherwise RELEASE SAVEPOINT commits
            # inner writes directly to disk even when the outer transaction rolls back.
            dbapi_connection.isolation_level = None
            register_sqlite_sha256(dbapi_connection)
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA synchronous=FULL")
                cursor.execute("PRAGMA busy_timeout=30000")
            finally:
                cursor.close()

        @event.listens_for(engine.sync_engine, "begin")
        def _begin_experiment_sqlite(conn):
            conn.exec_driver_sql("BEGIN")
    return engine


experiment_engine = create_experiment_engine()
experiment_session_factory = async_sessionmaker(
    experiment_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)
install_row_size_guard(experiment_session_factory)


def create_experiment_session_factory(engine):
    factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    install_row_size_guard(factory)
    return factory


_EXPERIMENT_PERF_INDEX_STATEMENTS = (
    # Non-manifest performance indexes (ix_perf_* prefix is intentionally outside
    # experiment_migrations._schema_definition_manifest ix_experiment_*/ux_experiment_* scope).
    ("CREATE INDEX IF NOT EXISTS ix_perf_run_groups_state_updated "
     "ON run_groups (state, updated_at DESC)"),
    ("CREATE INDEX IF NOT EXISTS ix_perf_run_attempts_late_output "
     "ON run_attempts (workflow_run_id, resource_id) "
     "WHERE state IN ('completed', 'failed', 'cancelled') "
     "AND json_extract(terminal_receipt_json, '$.output_evidence') IS NOT NULL"),
)


async def ensure_experiment_perf_indexes(engine=None) -> None:
    target_engine = engine or experiment_engine
    if target_engine.dialect.name != "sqlite":
        return
    async with target_engine.begin() as conn:
        for stmt in _EXPERIMENT_PERF_INDEX_STATEMENTS:
            await conn.execute(text(stmt))
        stat_tbl = (await conn.execute(text(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'"
        ))).scalar_one_or_none()
        needs_analyze = stat_tbl is None
        if not needs_analyze:
            has_perf_stat = (await conn.execute(text(
                "SELECT 1 FROM sqlite_stat1 WHERE idx='ix_perf_run_attempts_late_output' LIMIT 1"
            ))).scalar_one_or_none()
            needs_analyze = has_perf_stat is None
        if needs_analyze:
            await conn.execute(text("PRAGMA analysis_limit=400"))
            await conn.execute(text("ANALYZE"))


async def init_experiment_db() -> None:
    path = _sqlite_path_from_url(get_experiment_db_url())
    if path is None:
        raise RuntimeError("global experiment persistence currently requires a SQLite URL")
    await asyncio.to_thread(run_all, path, verify_data=False)
    await ensure_experiment_perf_indexes(experiment_engine)


async def get_experiment_session():
    async with experiment_session_factory() as session:
        yield session


__all__ = [
    "ExperimentBase",
    "experiment_engine",
    "experiment_session_factory",
    "create_experiment_engine",
    "create_experiment_session_factory",
    "get_experiment_db_path",
    "get_experiment_db_url",
    "get_experiment_session",
    "init_experiment_db",
]
