"""Tests for Lane 3: DB dialect abstraction, SQLite WAL hygiene, row-size & query-plan guardrails,
Design universal metric columns/indexes, Alembic foundation, worker maintenance, and bms db CLI.
"""
from __future__ import annotations

import ast
import asyncio
import configparser
from datetime import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib

import pytest
from sqlalchemy import JSON, func, literal_column, select, text
from sqlalchemy.dialects import postgresql, sqlite as sqlite_dialect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

import cli_db
import database as db
import db_dialect
from db_dialect import (
    HOT_ROW_BUDGET_TABLES,
    ROW_SIZE_ERROR_BYTES,
    ROW_SIZE_WARN_BYTES,
    RowPayloadBudgetError,
    SQLITE_BUSY_TIMEOUT_MS,
    SQLITE_CACHE_SIZE_KIB,
    SQLITE_JOURNAL_SIZE_LIMIT_BYTES,
    SQLITE_MMAP_SIZE_BYTES,
    create_bms_async_engine,
    dialect_name_from_url,
    install_row_size_guard,
    is_postgresql_url,
    is_sqlite_url,
    json_text,
    redact_database_url,
    resolve_database_url,
    resolve_sqlite_synchronous,
    resolve_sync_database_url,
    run_sqlite_maintenance,
    sqlite_path_from_url,
    write_transaction,
)
import experiment_models as emod
from migrations.add_design_universal_metrics import (
    DESIGN_UNIVERSAL_METRIC_COLUMNS,
    DESIGN_UNIVERSAL_METRIC_INDEXES,
    migrate as migrate_design_universal_metrics,
)
import worker as bms_worker

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]


# ---------------------------------------------------------------------------
# 1. URL & Dialect Resolution
# ---------------------------------------------------------------------------

def test_url_resolution_default_sqlite_and_postgres_env_override(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("BMS_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    default_async = resolve_database_url(data_dir=tmp_path)
    default_sync = resolve_sync_database_url(data_dir=tmp_path)
    assert default_async == f"sqlite+aiosqlite:///{tmp_path.resolve() / 'biomodstack.db'}"
    assert default_sync == f"sqlite:///{tmp_path.resolve() / 'biomodstack.db'}"
    assert is_sqlite_url(default_async) is True
    assert is_postgresql_url(default_async) is False
    assert sqlite_path_from_url(default_async) == (tmp_path / "biomodstack.db").resolve()

    monkeypatch.setenv("DATABASE_URL", "sqlite:////tmp/legacy.db")
    monkeypatch.setenv("BMS_DATABASE_URL", "postgresql://bms:supersecret@db.internal:5432/biomodstack")
    pg_async = resolve_database_url()
    pg_sync = resolve_sync_database_url()
    assert pg_async == "postgresql+asyncpg://bms:supersecret@db.internal:5432/biomodstack"
    assert pg_sync == "postgresql+psycopg://bms:supersecret@db.internal:5432/biomodstack"
    assert dialect_name_from_url(pg_async) == "postgresql"
    assert is_postgresql_url(pg_async) is True
    assert sqlite_path_from_url(pg_async) is None
    redacted = redact_database_url(pg_async)
    assert "supersecret" not in redacted
    assert "db.internal:5432/biomodstack" in redacted

    assert resolve_database_url("postgres://user:pw@localhost/bms") == "postgresql+asyncpg://user:pw@localhost/bms"


# ---------------------------------------------------------------------------
# 2. SQLite WAL Pragmas & Portable Write Transactions
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sqlite_wal_pragmas_applied_on_every_connection(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("BMS_SQLITE_SYNCHRONOUS", raising=False)
    db_file = tmp_path / "pragmas.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        async with eng.connect() as conn:
            jm = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
            sync_mode = int((await conn.execute(text("PRAGMA synchronous"))).scalar_one())
            fk = int((await conn.execute(text("PRAGMA foreign_keys"))).scalar_one())
            bt = int((await conn.execute(text("PRAGMA busy_timeout"))).scalar_one())
            jsl = int((await conn.execute(text("PRAGMA journal_size_limit"))).scalar_one())
            cs = int((await conn.execute(text("PRAGMA cache_size"))).scalar_one())
            ts = int((await conn.execute(text("PRAGMA temp_store"))).scalar_one())
            mm = int((await conn.execute(text("PRAGMA mmap_size"))).scalar_one())
            sha = (await conn.execute(text("SELECT sha256('hello')"))).scalar_one()

        assert str(jm).lower() == "wal"
        assert sync_mode == 1  # NORMAL
        assert fk == 1
        assert bt == SQLITE_BUSY_TIMEOUT_MS
        assert jsl == SQLITE_JOURNAL_SIZE_LIMIT_BYTES
        assert cs == SQLITE_CACHE_SIZE_KIB
        assert ts == 2  # MEMORY
        assert mm == SQLITE_MMAP_SIZE_BYTES
        assert sha == hashlib.sha256(b"hello").hexdigest()
    finally:
        await eng.dispose()

    # Configurable BMS_SQLITE_SYNCHRONOUS=FULL
    monkeypatch.setenv("BMS_SQLITE_SYNCHRONOUS", "FULL")
    assert resolve_sqlite_synchronous() == "FULL"
    eng_full = create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}")
    try:
        async with eng_full.connect() as conn:
            sync_mode_full = int((await conn.execute(text("PRAGMA synchronous"))).scalar_one())
        assert sync_mode_full == 2  # FULL
    finally:
        await eng_full.dispose()

    monkeypatch.setenv("BMS_SQLITE_SYNCHRONOUS", "BOGUS")
    with pytest.raises(ValueError, match="Invalid BMS_SQLITE_SYNCHRONOUS"):
        resolve_sqlite_synchronous()


@pytest.mark.asyncio
async def test_write_transaction_uses_begin_immediate_and_rolls_back_on_error(tmp_path: Path):
    from sqlalchemy import event

    db_file = tmp_path / "tx.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}")
    statements: list[str] = []
    event.listen(
        eng.sync_engine,
        "before_cursor_execute",
        lambda _c, _cur, stmt, _p, _ctx, _many: statements.append(stmt),
    )
    sf = async_sessionmaker(eng, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)

        statements.clear()
        async with sf() as session:
            async with write_transaction(session):
                session.add(db.Job(id="job-ok", name="ok", model_id="boltz2", mode="predict", params={}))
        assert any(s.strip().upper() == "BEGIN IMMEDIATE" for s in statements)

        async with sf() as session:
            with pytest.raises(RuntimeError, match="boom"):
                async with write_transaction(session):
                    session.add(db.Job(id="job-fail", name="fail", model_id="boltz2", mode="predict", params={}))
                    await session.flush()
                    raise RuntimeError("boom")

        async with sf() as session:
            assert await session.get(db.Job, "job-ok") is not None
            assert await session.get(db.Job, "job-fail") is None
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# 3. Portable json_text() & PostgreSQL SQL / DDL Compilation
# ---------------------------------------------------------------------------

def test_json_text_compiles_cleanly_for_sqlite_and_postgresql():
    sq = sqlite_dialect.dialect()
    pg = postgresql.dialect()

    nested_expr = json_text(db.Job.provenance, "remote_execution_assignment", "policy")
    single_expr = json_text(db.Job.params, "permanent_delete_cleanup")
    dotted_expr = json_text(db.Job.provenance, "$.remote_diagnostics.state")

    stmt_nested = select(db.Job.id).where(nested_expr == "vram_packing")
    stmt_single = select(db.Job.id).where(single_expr == "1")
    stmt_dotted = select(db.Job.id).where(dotted_expr == "returning")

    sq_nested = str(stmt_nested.compile(dialect=sq))
    pg_nested = str(stmt_nested.compile(dialect=pg))
    assert "json_extract(jobs.provenance, '$.remote_execution_assignment.policy')" in sq_nested
    assert "(jobs.provenance -> 'remote_execution_assignment' ->> 'policy')" in pg_nested
    assert "json_extract" not in pg_nested

    sq_single = str(stmt_single.compile(dialect=sq))
    pg_single = str(stmt_single.compile(dialect=pg))
    assert "json_extract(jobs.params, '$.permanent_delete_cleanup')" in sq_single
    assert "(jobs.params ->> 'permanent_delete_cleanup')" in pg_single

    sq_dotted = str(stmt_dotted.compile(dialect=sq))
    pg_dotted = str(stmt_dotted.compile(dialect=pg))
    assert "json_extract(jobs.provenance, '$.remote_diagnostics.state')" in sq_dotted
    assert "(jobs.provenance -> 'remote_diagnostics' ->> 'state')" in pg_dotted

    with pytest.raises(ValueError):
        json_text(db.Job.params)


@pytest.mark.asyncio
async def test_json_text_executes_against_real_sqlite_rows(tmp_path: Path):
    db_file = tmp_path / "json_text.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with sf() as s:
            s.add(db.Job(
                id="j1",
                name="j1",
                model_id="boltz2",
                mode="predict",
                params={"tag": "alpha"},
                provenance={"remote_execution_assignment": {"policy": "vram_packing"}},
            ))
            await s.commit()
        async with sf() as s:
            found = (await s.execute(
                select(db.Job.id).where(
                    json_text(db.Job.provenance, "remote_execution_assignment", "policy") == "vram_packing",
                    json_text(db.Job.params, "tag") == "alpha",
                )
            )).scalars().all()
            assert found == ["j1"]
    finally:
        await eng.dispose()


def test_all_core_metadata_and_hot_queries_compile_to_postgresql_ddl():
    pg = postgresql.dialect()
    compiled_tables: dict[str, str] = {}
    compiled_indexes: dict[str, str] = {}
    for name, table in db.Base.metadata.tables.items():
        compiled_tables[name] = str(CreateTable(table).compile(dialect=pg))
        for idx in table.indexes:
            compiled_indexes[idx.name] = str(CreateIndex(idx).compile(dialect=pg))

    designs_ddl = compiled_tables["designs"]
    for col_name, _ in DESIGN_UNIVERSAL_METRIC_COLUMNS:
        assert col_name in designs_ddl, f"Missing {col_name} in PostgreSQL designs DDL"
    for idx_name, _ in DESIGN_UNIVERSAL_METRIC_INDEXES:
        assert idx_name in compiled_indexes, f"Missing {idx_name} in PostgreSQL indexes"

    # Representative hot queries compile cleanly on PostgreSQL dialect
    hot_pg_queries = [
        select(db.Design.id, db.Design.ranking_score)
        .where(db.Design.job_id == "j1", db.Design.ranking_score >= 0.7)
        .order_by(db.Design.ranking_score.desc()),
        select(db.Design.id)
        .where(db.Design.producer_model_id == "boltz2", db.Design.passed_screen.is_(True)),
        select(db.Job.id)
        .where(
            db.Job.execution_target_id.is_not(None),
            json_text(db.Job.provenance, "remote_execution_assignment", "policy") == "vram_packing",
        ),
    ]
    for stmt in hot_pg_queries:
        sql = str(stmt.compile(dialect=pg))
        assert "SELECT " in sql
        assert "json_extract" not in sql


# ---------------------------------------------------------------------------
# 4. Row-Size Budget Guardrail (Warn > 64KB, Reject > 256KB in Strict Mode)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_row_size_guard_warns_above_64kb_and_rejects_above_256kb_in_strict_mode(
    monkeypatch, caplog, tmp_path: Path
):
    db_file = tmp_path / "budget.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}")
    sf = sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    install_row_size_guard(sf)
    # Idempotent re-installation must not duplicate warnings
    install_row_size_guard(sf)

    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)

        caplog.set_level(logging.WARNING, logger="bms.db.row_budget")

        # Small row (<64KB): zero warnings even in strict mode
        monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "1")
        async with sf() as session:
            session.add(db.Job(id="j-small", name="small", model_id="boltz2", mode="predict", params={"x": "ok"}))
            await session.commit()
        assert not any("ROW-BUDGET" in r.message for r in caplog.records)

        # Medium row (>64KB, <256KB): emits exactly one warning and succeeds in strict mode
        caplog.clear()
        async with sf() as session:
            session.add(db.Job(
                id="j-warn",
                name="warn",
                model_id="boltz2",
                mode="predict",
                params={"blob": "A" * (80 * 1024)},
            ))
            await session.commit()
        warn_msgs = [r.message for r in caplog.records if "ROW-BUDGET" in r.message]
        assert len(warn_msgs) == 1
        assert "jobs" in warn_msgs[0]

        # Oversized row (>256KB) in strict mode: raises RowPayloadBudgetError across hot tables
        async with sf() as session:
            session.add(db.Job(
                id="j-huge",
                name="huge",
                model_id="boltz2",
                mode="predict",
                params={"blob": "B" * (270 * 1024)},
            ))
            with pytest.raises(RowPayloadBudgetError) as exc_info:
                await session.flush()
            assert exc_info.value.table_name == "jobs"
            assert exc_info.value.row_bytes > ROW_SIZE_ERROR_BYTES
            assert exc_info.value.limit_bytes == ROW_SIZE_ERROR_BYTES
            await session.rollback()

        # Oversized Design row (>256KB) in strict mode
        async with sf() as session:
            session.add(db.Design(
                id="d-huge",
                job_id="j-small",
                name="d-huge",
                pdb_path="results/d.pdb",
                confidence_metrics={"huge": "C" * (270 * 1024)},
            ))
            with pytest.raises(RowPayloadBudgetError) as exc_info:
                await session.flush()
            assert exc_info.value.table_name == "designs"
            await session.rollback()

        # Oversized ExecutionTarget row (>256KB) in strict mode
        async with sf() as session:
            session.add(db.ExecutionTarget(
                id="vast:oversized",
                provider="vast",
                provider_instance_id="oversized",
                provider_metadata={"dump": "D" * (270 * 1024)},
            ))
            with pytest.raises(RowPayloadBudgetError) as exc_info:
                await session.flush()
            assert exc_info.value.table_name == "execution_targets"
            await session.rollback()

        # Oversized JobArtifact row (>256KB) in strict mode
        async with sf() as session:
            session.add(db.JobArtifact(
                id="ja-huge",
                owner_job_id="j-small",
                attempt=0,
                logical_path="out.json",
                storage_path="bms_results/out.json",
                sha256="a" * 64,
                bytes=10,
                media_type="application/json",
                provenance={"dump": "E" * (270 * 1024)},
            ))
            with pytest.raises(RowPayloadBudgetError) as exc_info:
                await session.flush()
            assert exc_info.value.table_name == "job_artifacts"
            await session.rollback()

        # Non-strict mode (BMS_STRICT_ROW_BUDGET=0): logs warning but allows flush
        monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "0")
        caplog.clear()
        async with sf() as session:
            session.add(db.Job(
                id="j-nonstrict",
                name="nonstrict",
                model_id="boltz2",
                mode="predict",
                params={"blob": "F" * (270 * 1024)},
            ))
            await session.commit()
        assert any("Oversized row in jobs" in r.message for r in caplog.records)
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_row_size_guard_covers_audit_events_table(monkeypatch, tmp_path: Path):
    import experiment_database as edb
    import experiment_migrations as em

    exp_path = tmp_path / "exp_budget.db"
    em.run_all(exp_path, verify_data=False)
    eng = edb.create_experiment_engine(f"sqlite+aiosqlite:///{exp_path}")
    sf = edb.create_experiment_session_factory(eng)
    try:
        monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "1")
        async with sf() as session:
            session.add(emod.ExperimentAuditEvent(
                id="ev-huge",
                workspace_id="ws-1",
                resource_id="res-1",
                event_type="test",
                generation=1,
                payload_json=json.dumps({"dump": "Z" * (270 * 1024)}),
            ))
            with pytest.raises(RowPayloadBudgetError) as exc_info:
                await session.flush()
            assert exc_info.value.table_name == "audit_events"
            await session.rollback()
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# 5. Design Universal Metrics, Migration 56 & ScientificArtifactJSON Alias
# ---------------------------------------------------------------------------

def test_scientific_artifact_json_is_plain_json_alias():
    assert db.ScientificArtifactJSON is JSON


def test_migration_56_adds_design_universal_metrics_and_indexes_idempotently(tmp_path: Path):
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    try:
        conn.execute(
            "CREATE TABLE designs ("
            "id TEXT PRIMARY KEY, job_id TEXT NOT NULL, name TEXT NOT NULL, "
            "producer_model_id TEXT, pdb_path TEXT NOT NULL, "
            "ipsae REAL, iptm REAL, plddt_overall REAL, pae_interaction REAL, passed_screen BOOLEAN)"
        )
        conn.commit()
    finally:
        conn.close()

    # Apply twice to guarantee idempotency
    migrate_design_universal_metrics(legacy_db)
    migrate_design_universal_metrics(legacy_db)

    conn = sqlite3.connect(str(legacy_db))
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info('designs')").fetchall()}
        idxs = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='designs'").fetchall()}
    finally:
        conn.close()

    for col_name, _ in DESIGN_UNIVERSAL_METRIC_COLUMNS:
        assert col_name in cols
    for idx_name, _ in DESIGN_UNIVERSAL_METRIC_INDEXES:
        assert idx_name in idxs


@pytest.mark.asyncio
async def test_design_universal_metric_columns_round_trip(tmp_path: Path):
    db_file = tmp_path / "designs_metrics.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}")
    sf = async_sessionmaker(eng, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with sf() as s:
            s.add(db.Job(id="j-metrics", name="m", model_id="boltz2", mode="binder", params={}))
            s.add(db.Design(
                id="d-metrics",
                job_id="j-metrics",
                name="design_0",
                producer_model_id="boltz2",
                pdb_path="bms_results/d0.pdb",
                ipsae=0.72,
                ipsae_min=0.61,
                pdockq=0.58,
                pdockq2=0.64,
                lis=0.49,
                ranking_score=0.88,
                buried_sasa=1420.5,
                interface_ddg=-9.4,
                passed_screen=True,
            ))
            await s.commit()
        async with sf() as s:
            loaded = await s.get(db.Design, "d-metrics")
            assert loaded is not None
            assert loaded.ipsae_min == pytest.approx(0.61)
            assert loaded.pdockq == pytest.approx(0.58)
            assert loaded.pdockq2 == pytest.approx(0.64)
            assert loaded.lis == pytest.approx(0.49)
            assert loaded.ranking_score == pytest.approx(0.88)
            assert loaded.buried_sasa == pytest.approx(1420.5)
            assert loaded.interface_ddg == pytest.approx(-9.4)
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# 6. SQLite Maintenance & Worker Periodic Maintenance Loop
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_run_sqlite_maintenance_and_worker_periodic_modes(tmp_path: Path):
    core_path = tmp_path / "core_maint.db"
    exp_path = tmp_path / "exp_maint.db"
    core_eng = create_bms_async_engine(f"sqlite+aiosqlite:///{core_path}")
    exp_eng = create_bms_async_engine(f"sqlite+aiosqlite:///{exp_path}")
    sf = async_sessionmaker(core_eng, expire_on_commit=False)
    try:
        async with core_eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with exp_eng.begin() as conn:
            await conn.execute(text("CREATE TABLE t (id INTEGER PRIMARY KEY)"))

        # Direct maintenance calls
        passive = await run_sqlite_maintenance(core_eng, idle=False)
        assert passive["skipped"] is False
        assert passive["checkpoint_mode"] == "PASSIVE"
        assert passive["optimized"] is True
        assert passive["analysis_limit"] == 400

        trunc = await run_sqlite_maintenance(core_eng, idle=True)
        assert trunc["checkpoint_mode"] == "TRUNCATE"
        assert trunc["optimized"] is True

        # Worker maintenance with NO active jobs -> idle=True (TRUNCATE)
        rep_idle, ts1 = await bms_worker.run_sqlite_maintenance_once(
            db_engine=core_eng,
            exp_engine=exp_eng,
            session_factory=sf,
            last_optimize_mono=None,
            now_mono=1000.0,
        )
        assert rep_idle["idle"] is True
        assert rep_idle["optimized"] is True
        assert rep_idle["core"]["checkpoint_mode"] == "TRUNCATE"
        assert ts1 == 1000.0

        # Insert an active running job -> idle=False (PASSIVE), optimize skipped within 24h
        async with sf() as s:
            s.add(db.Job(id="j-active", name="active", model_id="boltz2", mode="predict", queue_status="running", params={}))
            await s.commit()

        rep_busy, ts2 = await bms_worker.run_sqlite_maintenance_once(
            db_engine=core_eng,
            exp_engine=exp_eng,
            session_factory=sf,
            last_optimize_mono=ts1,
            now_mono=1300.0,
        )
        assert rep_busy["idle"] is False
        assert rep_busy["optimized"] is False
        assert rep_busy["core"]["checkpoint_mode"] == "PASSIVE"
        assert rep_busy["core"]["optimized"] is False
        assert ts2 == 1000.0

        # After 24h elapsed -> optimize runs again
        rep_daily, ts3 = await bms_worker.run_sqlite_maintenance_once(
            db_engine=core_eng,
            exp_engine=exp_eng,
            session_factory=sf,
            last_optimize_mono=ts2,
            now_mono=1000.0 + 86_400.0,
        )
        assert rep_daily["optimized"] is True
        assert rep_daily["core"]["optimized"] is True
        assert ts3 == 1000.0 + 86_400.0
    finally:
        await core_eng.dispose()
        await exp_eng.dispose()


# ---------------------------------------------------------------------------
# 7. CI EXPLAIN QUERY PLAN No-Full-Table-SCAN Guardrail
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_explain_query_plan_no_full_table_scan_on_hot_worker_and_design_queries(tmp_path: Path):
    from services.remote_execution.claims import shared_claim_clause
    from services.remote_execution.targets import status_query

    bms_path = tmp_path / "qp.db"
    eng = create_bms_async_engine(f"sqlite+aiosqlite:///{bms_path}")
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
            await db._ensure_design_universal_metric_indexes(conn)
            await db._ensure_remote_hotpath_indexes(conn)

        conn_sync = sqlite3.connect(str(bms_path))
        try:
            conn_sync.execute("ANALYZE")
            conn_sync.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("jobs", None, "4323"))
            conn_sync.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("designs", None, "50000"))
            conn_sync.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("execution_targets", None, "125"))
            conn_sync.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("analysis_runs", None, "14342"))
            conn_sync.commit()

            Job = db.Job
            Design = db.Design
            ExecutionTarget = db.ExecutionTarget
            AnalysisRun = db.AnalysisRun

            queries = {
                # Hot worker queries
                "worker_active_jobs_check": select(Job.id).where(Job.queue_status.in_(("running", "cancelling", "preparing", "queued", "pending_msa"))).limit(1),
                "worker_queue_dispatch": select(Job.id).where(Job.queue_status.in_(("queued", "pending_msa")), Job.paused.is_(False)).order_by(Job.priority.desc(), Job.created_at),
                "worker_review_gate": select(Job.id).where(Job.status == "awaiting_input", Job.awaiting_input.is_(True)),
                "worker_remote_shared_claim": select(Job.id).where(Job.execution_target_id.is_not(None), shared_claim_clause()),
                "worker_remote_returning": select(Job.id).where(Job.execution_target_id.is_not(None), Job.remote_state.in_((literal_column("'results_available'"), literal_column("'returning'")))),
                "worker_boltz_api": select(Job.id).where(Job.model_id == "boltz_api", Job.status.in_(("queued", "running"))),
                "worker_telemetry_targets": status_query(include_observations=False).where(ExecutionTarget.active.is_(True)),
                "worker_analysis_dispatch": select(AnalysisRun).where(AnalysisRun.status == "queued", AnalysisRun.resource_class == "cpu_heavy").order_by(AnalysisRun.queued_at.asc(), AnalysisRun.id.asc()).limit(4),
                # Hot design universal-metric composite index queries
                "designs_by_job_ipsae": select(Design.id, Design.ipsae).where(Design.job_id == "j-1", Design.ipsae >= 0.6).order_by(Design.ipsae.desc()),
                "designs_by_job_iptm": select(Design.id, Design.iptm).where(Design.job_id == "j-1", Design.iptm >= 0.7).order_by(Design.iptm.desc()),
                "designs_by_job_plddt": select(Design.id, Design.plddt_overall).where(Design.job_id == "j-1", Design.plddt_overall >= 80.0).order_by(Design.plddt_overall.desc()),
                "designs_by_job_pae": select(Design.id, Design.pae_interaction).where(Design.job_id == "j-1", Design.pae_interaction <= 10.0).order_by(Design.pae_interaction.asc()),
                "designs_by_job_ranking": select(Design.id, Design.ranking_score).where(Design.job_id == "j-1", Design.ranking_score >= 0.5).order_by(Design.ranking_score.desc()),
                "designs_by_producer_passed": select(Design.id).where(Design.producer_model_id == "boltz2", Design.passed_screen.is_(True)),
            }

            expected_design_indexes = {
                "designs_by_job_ipsae": "ix_designs_job_id_ipsae",
                "designs_by_job_iptm": "ix_designs_job_id_iptm",
                "designs_by_job_plddt": "ix_designs_job_id_plddt_overall",
                "designs_by_job_pae": "ix_designs_job_id_pae_interaction",
                "designs_by_job_ranking": "ix_designs_job_id_ranking_score",
                "designs_by_producer_passed": "ix_designs_producer_model_passed_screen",
            }

            for name, stmt in queries.items():
                compiled = stmt.compile(dialect=eng.dialect, compile_kwargs={"render_postcompile": True})
                params = [compiled.params[k] for k in compiled.positiontup]
                rows = conn_sync.execute("EXPLAIN QUERY PLAN " + str(compiled), params).fetchall()
                plan = " | ".join(str(r[3]) for r in rows)
                for forbidden_tbl in ("jobs", "designs", "execution_targets", "analysis_runs"):
                    assert f"SCAN {forbidden_tbl}" not in plan, f"{name} full table scan: {plan}"
                if name in expected_design_indexes:
                    assert expected_design_indexes[name] in plan, f"{name} did not use expected index: {plan}"
        finally:
            conn_sync.close()
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# 8. Alembic Foundation & pyproject.toml Packaging
# ---------------------------------------------------------------------------

def test_alembic_foundation_files_and_pyproject_dependencies():
    ini_path = API_ROOT / "alembic.ini"
    env_path = API_ROOT / "alembic_env" / "env.py"
    mako_path = API_ROOT / "alembic_env" / "script.py.mako"
    baseline_path = API_ROOT / "alembic_env" / "versions" / "0001_baseline.py"
    pyproject_path = API_ROOT / "pyproject.toml"

    for p in (ini_path, env_path, mako_path, baseline_path, pyproject_path):
        assert p.is_file(), f"Missing expected file: {p}"

    cfg = configparser.ConfigParser()
    cfg.read(ini_path, encoding="utf-8")
    assert cfg["alembic"]["script_location"] == "alembic_env"

    # Both env.py and 0001_baseline.py must parse cleanly as valid Python
    env_src = env_path.read_text(encoding="utf-8")
    baseline_src = baseline_path.read_text(encoding="utf-8")
    ast.parse(env_src)
    ast.parse(baseline_src)
    assert "render_as_batch=" in env_src
    assert "Base.metadata" in env_src
    assert 'revision: str = "0001_baseline"' in baseline_src

    # Importing env.py must not crash even when alembic is not installed
    import importlib.util
    spec = importlib.util.spec_from_file_location("_test_alembic_env", env_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.target_metadata is db.Base.metadata

    req_pg = API_ROOT / "requirements-postgres.txt"
    assert req_pg.is_file(), f"Missing optional PostgreSQL/Alembic requirements: {req_pg}"
    req_lines = [l.strip() for l in req_pg.read_text(encoding="utf-8").splitlines() if l.strip() and not l.strip().startswith("#")]
    assert "alembic>=1.14.0" in req_lines
    assert "asyncpg>=0.30.0" in req_lines
    assert "psycopg[binary]>=3.2.0" in req_lines


# ---------------------------------------------------------------------------
# 9. cli_db (init, doctor, backup, gc-blobs) & scripts/bms Smoke Tests
# ---------------------------------------------------------------------------

def test_cli_db_init_doctor_backup_and_gc_blobs_smoke(tmp_path: Path, capsys):
    data_dir = tmp_path / "bms_data"
    db_file = data_dir / "biomodstack.db"

    # 1. init
    init_res = cli_db.init_database(db_path=db_file, data_dir=data_dir, include_experiments=True)
    assert init_res["ok"] is True
    assert init_res["dialect"] == "sqlite"
    assert init_res["journal_mode"] == "wal"
    assert init_res["tables_count"] >= 10
    assert init_res["experiments_initialized"] is True
    assert db_file.is_file()
    assert (data_dir / "experiments.db").is_file()

    # 2. doctor on clean initialized DB
    doc_clean = cli_db.doctor_database(db_path=db_file, data_dir=data_dir)
    assert doc_clean["ok"] is True
    assert doc_clean["pragmas"]["journal_mode"] == "wal"
    assert doc_clean["integrity"]["quick_check"] == "ok"
    assert doc_clean["integrity"]["foreign_key_violations"] == 0
    assert doc_clean["indexes"]["missing_required_indexes"] == []
    assert doc_clean["indexes"]["sqlite_stat1_present"] is True
    assert doc_clean["path_portability"]["non_portable_count"] == 0
    assert doc_clean["alembic"]["ini_exists"] is True

    # Insert rows triggering bloat & path portability findings + blob references
    ref_digest = hashlib.sha256(b"referenced-blob").hexdigest()
    orphan_digest = hashlib.sha256(b"orphan-blob").hexdigest()
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute(
            "INSERT INTO jobs (id, name, status, model_id, mode, params, provenance, output_dir, queue_status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "j-doc-1",
                "bloat-test",
                "completed",
                "boltz2",
                "predict",
                json.dumps({"big": "X" * (90 * 1024), "ref": ref_digest}),
                json.dumps({}),
                "/home/example/nonportable/out",
                "completed",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    doc_findings = cli_db.doctor_database(db_path=db_file, data_dir=data_dir)
    assert doc_findings["ok"] is True
    assert doc_findings["bloat"]["hot_tables"]["jobs"]["warn_count"] == 1
    assert doc_findings["path_portability"]["non_portable_count"] == 1
    assert any("non-portable" in w for w in doc_findings["warnings"])

    # 3. online backup while another WAL connection is open
    backup_dest = tmp_path / "backup_copy.db"
    live_conn = sqlite3.connect(str(db_file))
    try:
        live_conn.execute("SELECT COUNT(*) FROM jobs").fetchone()
        bak_res = cli_db.backup_database(db_path=db_file, output_path=backup_dest, verify=True)
    finally:
        live_conn.close()
    assert bak_res["ok"] is True
    assert bak_res["method"] == "sqlite_online_backup"
    assert bak_res["integrity_check"] == "ok"
    assert bak_res["foreign_key_violations"] == 0
    assert backup_dest.is_file()
    bconn = sqlite3.connect(str(backup_dest))
    try:
        assert bconn.execute("SELECT COUNT(*) FROM jobs WHERE id='j-doc-1'").fetchone()[0] == 1
    finally:
        bconn.close()

    # 4. gc-blobs dry-run vs --apply
    ms_root = data_dir / "remote-execution" / "manifest-store" / "v1"
    ref_file = ms_root / ref_digest[:2] / f"{ref_digest}.json"
    orphan_file = ms_root / orphan_digest[:2] / f"{orphan_digest}.json"
    ref_file.parent.mkdir(parents=True, exist_ok=True)
    orphan_file.parent.mkdir(parents=True, exist_ok=True)
    ref_file.write_text("{}", encoding="utf-8")
    orphan_file.write_text("{}", encoding="utf-8")

    gc_dry = cli_db.gc_blobs(db_path=db_file, data_dir=data_dir, apply=False, min_age_seconds=0)
    assert gc_dry["ok"] is True
    assert gc_dry["referenced_count"] == 1
    assert gc_dry["orphan_count"] == 1
    assert gc_dry["deleted_count"] == 0
    assert orphan_file.is_file()

    gc_apply = cli_db.gc_blobs(db_path=db_file, data_dir=data_dir, apply=True, min_age_seconds=0)
    assert gc_apply["deleted_count"] == 1
    assert ref_file.is_file()
    assert not orphan_file.exists()

    # 5. CLI entrypoint main() JSON output
    rc = cli_db.main(["doctor", "--db-path", str(db_file), "--data-dir", str(data_dir), "--json"])
    assert rc == 0
    parsed_cli = json.loads(capsys.readouterr().out)
    assert parsed_cli["ok"] is True
    assert parsed_cli["dialect"] == "sqlite"


def test_strict_row_budget_is_enabled_by_default_in_tests():
    assert db_dialect.strict_row_budget_enabled() is True


def test_scripts_bms_wires_db_subcommands_and_preserves_api_image():
    bms_script = (REPO_ROOT / "scripts" / "bms").read_text(encoding="utf-8")
    for token in (
        "bms api-image preflight",
        "bms api-image plan",
        "bms db init",
        "bms db doctor",
        "bms db backup",
        "bms db gc-blobs",
        "cli_db.py",
    ):
        assert token in bms_script
