"""Async SQLAlchemy access to the global experiment/workspace store (SQLite + PostgreSQL)."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from db_dialect import (
    HOT_ROW_BUDGET_TABLES,
    create_bms_async_engine,
    install_row_size_guard,
    resolve_database_url,
    sqlite_path_from_url,
)
from experiment_migrations import run_all
from experiment_models import ExperimentBase
from paths import get_experiment_db_path, get_experiment_db_url

UNIFIED_EXPERIMENT_DB_ENV = "BMS_UNIFIED_EXPERIMENT_DB"

EXPERIMENT_ROW_BUDGET_TABLES = frozenset({
    *HOT_ROW_BUDGET_TABLES,
    "workflow_setup_contexts",
    "idempotency_claims",
    "workflow_drafts",
    "revisions",
    "workflow_plan_authority",
    "workflow_preparations",
    "run_events",
    "run_attempts",
    "validations",
    "dispatch_outbox",
})


def unified_experiment_db_enabled() -> bool:
    """Return True when experiments share the unified BMS core database URL."""
    return os.environ.get(UNIFIED_EXPERIMENT_DB_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def resolve_experiment_database_url(url: str | None = None) -> str:
    """Resolve the experiment store URL (dedicated SQLite default, or unified/Postgres)."""
    if url:
        return resolve_database_url(url, async_driver=True)
    if unified_experiment_db_enabled():
        return resolve_database_url(async_driver=True)
    return resolve_database_url(get_experiment_db_url(), async_driver=True)


def _sqlite_path_from_url(url: str) -> Path | None:
    return sqlite_path_from_url(url)


def create_experiment_engine(url: str | None = None):
    """Create an AsyncEngine routed through db_dialect (WAL pragmas, no sqlite_sha256 UDF)."""
    database_url = resolve_experiment_database_url(url)
    return create_bms_async_engine(
        database_url,
        register_sha256=False,
        explicit_begin=True,
    )


experiment_engine = create_experiment_engine()
experiment_session_factory = async_sessionmaker(
    experiment_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)
install_row_size_guard(experiment_session_factory, tables=EXPERIMENT_ROW_BUDGET_TABLES)


def create_experiment_session_factory(engine):
    factory = async_sessionmaker(
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    install_row_size_guard(factory, tables=EXPERIMENT_ROW_BUDGET_TABLES)
    return factory


_EXPERIMENT_PERF_INDEX_STATEMENTS = (
    # Non-manifest performance indexes (ix_perf_* prefix is outside required schema scope).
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
    database_url = resolve_experiment_database_url()
    path = _sqlite_path_from_url(database_url)
    if path is not None:
        await asyncio.to_thread(run_all, path, verify_data=False)
        await ensure_experiment_perf_indexes(experiment_engine)
        return
    async with experiment_engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)


async def get_experiment_session():
    async with experiment_session_factory() as session:
        yield session


__all__ = [
    "EXPERIMENT_ROW_BUDGET_TABLES",
    "ExperimentBase",
    "UNIFIED_EXPERIMENT_DB_ENV",
    "experiment_engine",
    "experiment_session_factory",
    "create_experiment_engine",
    "create_experiment_session_factory",
    "ensure_experiment_perf_indexes",
    "get_experiment_db_path",
    "get_experiment_db_url",
    "get_experiment_session",
    "init_experiment_db",
    "resolve_experiment_database_url",
    "unified_experiment_db_enabled",
]
