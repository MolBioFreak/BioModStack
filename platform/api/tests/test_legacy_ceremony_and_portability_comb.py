"""Static guardrails and behavioral tests for Lane D legacy-ceremony & SQL portability comb."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql, sqlite as sqlite_dialect
from sqlalchemy.ext.asyncio import async_sessionmaker

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
for _p in (str(API_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import database as db
import db_dialect
import experiment_migrations
import experiment_models
import experiment_operations
import readiness


# ---------------------------------------------------------------------------
# 1. Static Guardrails: Legacy Ceremony, Triggers, Hardcoded Paths & Raw SQL
# ---------------------------------------------------------------------------

def test_no_legacy_sqlite_sha256_import_or_runtime_udf_on_core_engine(tmp_path: Path) -> None:
    db_src = (API_ROOT / "database.py").read_text(encoding="utf-8")
    exp_ops_src = (API_ROOT / "experiment_operations.py").read_text(encoding="utf-8")

    assert "register_sqlite_sha256" not in db_src
    assert "sqlite_sha256" not in db_src
    assert "register_sha256=False" in db_src
    assert "register_sqlite_sha256" not in exp_ops_src
    assert "sqlite_sha256" not in exp_ops_src

    # Verify a core-style engine (register_sha256=False) does not register sha256 UDF
    test_db = tmp_path / "core_no_udf.db"
    eng = db_dialect.create_bms_async_engine(
        f"sqlite+aiosqlite:///{test_db}",
        register_sha256=False,
    )
    import asyncio

    async def _probe() -> None:
        try:
            async with eng.connect() as conn:
                with pytest.raises(Exception):
                    await conn.execute(text("SELECT sha256('abc')"))
        finally:
            await eng.dispose()

    asyncio.run(_probe())


def test_no_sqlite_master_in_portable_core_runtime_modules() -> None:
    portable_files = [
        API_ROOT / "readiness.py",
        API_ROOT / "experiment_operations.py",
        API_ROOT / "routers" / "system.py",
        API_ROOT / "routers" / "job_results.py",
        API_ROOT / "routers" / "_projects_domain_ops.py",
        API_ROOT / "routers" / "job_stages.py",
        API_ROOT / "routers" / "projects.py",
    ]
    for path in portable_files:
        src = path.read_text(encoding="utf-8")
        assert "sqlite_master" not in src, f"Unexpected sqlite_master reference in {path}"


def test_no_sqlite_only_sql_leftovers_in_remediated_core_modules() -> None:
    remediated_files = [
        API_ROOT / "experiment_operations.py",
        API_ROOT / "routers" / "_projects_domain_ops.py",
        API_ROOT / "routers" / "job_results.py",
        API_ROOT / "routers" / "job_stages.py",
        API_ROOT / "routers" / "projects.py",
        API_ROOT / "services" / "binder_navigation_jobs.py",
        API_ROOT / "services" / "global_experiments" / "launch_contexts.py",
        API_ROOT / "services" / "gpu_orchestrator.py",
        API_ROOT / "services" / "job_submission.py",
        API_ROOT / "services" / "ngs_molbio_n5.py",
        API_ROOT / "services" / "ont_raw_signal.py",
        API_ROOT / "services" / "rfd4_proteina_results.py",
        API_ROOT / "services" / "remote_execution" / "executor.py",
        API_ROOT / "services" / "remote_execution" / "prestaging.py",
    ]
    forbidden = (
        "func.json_extract",
        "func.json_type",
        "INSERT OR IGNORE",
        "INSERT OR REPLACE",
    )
    for path in remediated_files:
        src = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in src, f"Found SQLite-only {token!r} in {path}"

    # Also verify database.py ORM listener uses json_text (not func.json_extract)
    db_src = (API_ROOT / "database.py").read_text(encoding="utf-8")
    assert "func.json_extract" not in db_src


def test_no_legacy_parquet_json_envelope_writers_in_active_runtime() -> None:
    for subdir in (API_ROOT / "routers", API_ROOT / "services"):
        for path in sorted(subdir.rglob("*.py")):
            if "scientific_artifacts" in path.parts:
                continue
            src = path.read_text(encoding="utf-8")
            assert "publish_json_payload" not in src, f"Legacy Parquet JSON writer found in {path}"
            assert "bms.cm-json-envelope.v1" not in src, f"Legacy Parquet CM envelope found in {path}"


def test_no_hardcoded_owner_home_or_site_mount_in_remediated_runtime_code() -> None:
    files = [
        API_ROOT / "services" / "storage_paths.py",
        REPO_ROOT / "scripts" / "lib" / "cf_af3_common.py",
        REPO_ROOT / "scripts" / "run_cf_boltz2_adapter.py",
        REPO_ROOT / "scripts" / "run_cf_esmfold2_adapter.py",
    ]
    forbidden_home = "/home/" + "dalab"
    forbidden_mount = "/mnt/" + "BioModStack"
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert forbidden_home not in src, f"Hardcoded owner home path in {path}"
        assert forbidden_mount not in src, f"Hardcoded site mount path in {path}"


def test_all_dropped_core_and_experiment_triggers_are_pure_raise_guards(tmp_path: Path) -> None:
    from migrations import runner as core_runner
    import database_bootstrap

    # Build pre-57 core DB (plus retired landscape trigger) and pre-29 experiments DB
    core_db = tmp_path / "pre57_core.db"
    database_bootstrap._create_base_if_empty(core_db)
    orig = core_runner.MIGRATIONS
    try:
        core_runner.MIGRATIONS = [m for m in orig if m.version <= 56]
        core_runner.run_all(str(core_db))
    finally:
        core_runner.MIGRATIONS = orig

    exp_db = tmp_path / "pre29_exp.db"
    class _StopBeforeV29(Exception):
        pass

    orig_v29 = experiment_migrations._apply_v29_drop_legacy_sqlite_triggers_upgrade
    experiment_migrations._apply_v29_drop_legacy_sqlite_triggers_upgrade = lambda _c: (_ for _ in ()).throw(_StopBeforeV29())
    try:
        try:
            experiment_migrations.run_all(exp_db)
        except _StopBeforeV29:
            pass
    finally:
        experiment_migrations._apply_v29_drop_legacy_sqlite_triggers_upgrade = orig_v29

    all_triggers: list[tuple[str, str, str]] = []
    for label, dbp in (("core", core_db), ("exp", exp_db)):
        with sqlite3.connect(str(dbp)) as conn:
            for name, sql in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' ORDER BY name"
            ).fetchall():
                all_triggers.append((label, str(name), str(sql or "")))

    core_count = sum(1 for lbl, _, _ in all_triggers if lbl == "core")
    exp_count = sum(1 for lbl, _, _ in all_triggers if lbl == "exp")
    assert core_count >= 74
    assert exp_count == 58

    # Every dropped trigger must be a pure RAISE(...) guard with zero DML side-effects
    for label, name, sql in all_triggers:
        upper = sql.upper()
        idx = upper.find("BEGIN")
        body = upper[idx + 5:] if idx != -1 else upper
        tokens = set(re.findall(r"[A-Z0-9_]+", body))
        assert "RAISE" in tokens, f"Dropped trigger {label}:{name} is not a RAISE guard"
        assert not {"INSERT", "UPDATE", "DELETE"}.intersection(tokens), (
            f"Dropped trigger {label}:{name} performed mutating DML: {sql}"
        )

    # Dropped trigger names must not be required by active routers/services
    dropped_names = {name for _, name, _ in all_triggers}
    for subdir in (API_ROOT / "routers", API_ROOT / "services"):
        for path in sorted(subdir.rglob("*.py")):
            src = path.read_text(encoding="utf-8")
            for name in dropped_names:
                assert name not in src, f"Dropped trigger {name} referenced in {path}"


# ---------------------------------------------------------------------------
# 2. Behavioral Tests: Portable Dialect Helpers (SQLite + PostgreSQL)
# ---------------------------------------------------------------------------

def test_db_dialect_portable_helpers_compile_sqlite_and_postgresql() -> None:
    sq = sqlite_dialect.dialect()
    pg = postgresql.dialect()

    # json_text on JSON column vs Text column
    stmt_json_col = select(db.Job.id).where(db_dialect.json_text(db.Job.provenance, "launch_context_id") == "lc-1")
    stmt_text_col = select(experiment_models.ExperimentRevision.resource_id).where(
        db_dialect.json_text(experiment_models.ExperimentRevision.canonical_payload, "project_scope") == "global"
    )
    assert "json_extract(jobs.provenance, '$.launch_context_id')" in str(stmt_json_col.compile(dialect=sq))
    pg_json_sql = str(stmt_json_col.compile(dialect=pg))
    assert "(jobs.provenance ->> 'launch_context_id')" in pg_json_sql
    assert "json_extract" not in pg_json_sql

    pg_text_sql = str(stmt_text_col.compile(dialect=pg))
    assert "((revisions.canonical_payload)::jsonb ->> 'project_scope')" in pg_text_sql
    assert "json_extract" not in pg_text_sql

    # json_type (root and nested key)
    stmt_type_root = select(db_dialect.json_type(db.Job.params))
    stmt_type_key = select(db_dialect.json_type(db.Job.params, "chain_labels"))
    assert "json_type(jobs.params)" in str(stmt_type_root.compile(dialect=sq))
    assert "jsonb_typeof((jobs.params)::jsonb)" in str(stmt_type_root.compile(dialect=pg))
    assert "json_type(jobs.params, '$.chain_labels')" in str(stmt_type_key.compile(dialect=sq))
    assert "jsonb_typeof((jobs.params)::jsonb -> 'chain_labels')" in str(stmt_type_key.compile(dialect=pg))

    # json_int & json_array_length
    stmt_int = select(db_dialect.json_int(db.JobArtifact.provenance, "native_generation_manifest_summary", "record_count"))
    stmt_len = select(db_dialect.json_array_length(db.JobArtifact.provenance, "native_generation_manifest", "records"))
    assert "json_extract(job_artifacts.provenance, '$.native_generation_manifest_summary.record_count')" in str(stmt_int.compile(dialect=sq))
    assert "::bigint" in str(stmt_int.compile(dialect=pg))
    assert "json_array_length(job_artifacts.provenance, '$.native_generation_manifest.records')" in str(stmt_len.compile(dialect=sq))
    assert "jsonb_array_length" in str(stmt_len.compile(dialect=pg))

    # json_bool_is_true preserves exact SQLite partial index syntax (`= 1`)
    stmt_bool_true = select(db.Job.id).where(db_dialect.json_bool_is_true(db.Job.params, "permanent_delete_cleanup"))
    assert "json_extract(jobs.params, '$.permanent_delete_cleanup') = 1" in str(stmt_bool_true.compile(dialect=sq))
    assert "IN ('true', '1')" in str(stmt_bool_true.compile(dialect=pg))

    # json_bool_is_false_or_missing
    stmt_bool_false = select(db.Job.id).where(
        db_dialect.json_bool_is_false_or_missing(db.Job.params, "_mutation_seed_refinement_triggered")
    )
    assert "coalesce(json_extract(jobs.params, '$._mutation_seed_refinement_triggered'), 0) = 0" in str(stmt_bool_false.compile(dialect=sq))
    assert "IN ('false', '0', '')" in str(stmt_bool_false.compile(dialect=pg))

    # insert_ignore compiles to ON CONFLICT DO NOTHING on both SQLite and PostgreSQL
    sample_vals = {
        "receipt_id": "r-1",
        "operation_kind": "payload_audit",
        "workspace_id": None,
        "native_identity": "aud-1",
        "state": "verified",
        "receipt_json": "{}",
        "receipt_sha256": "0" * 64,
        "source_revision": "abc",
        "occurred_at": "2026-01-01T00:00:00Z",
        "verified_at": "2026-01-01T00:00:00Z",
    }
    ins_sq = str(db_dialect.insert_ignore(experiment_models.ExperimentOperationalReceipt.__table__, sample_vals, target="sqlite").compile(dialect=sq))
    ins_pg = str(db_dialect.insert_ignore(experiment_models.ExperimentOperationalReceipt.__table__, sample_vals, target="postgresql").compile(dialect=pg))
    assert "ON CONFLICT DO NOTHING" in ins_sq
    assert "ON CONFLICT DO NOTHING" in ins_pg
    assert "INSERT OR IGNORE" not in ins_pg


@pytest.mark.asyncio
async def test_db_dialect_portable_helpers_execute_and_hit_partial_index_on_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "helpers.db"
    eng = db_dialect.create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}", register_sha256=False)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
            await db._ensure_remote_hotpath_indexes(conn)
        async with sf() as s:
            s.add_all([
                db.Job(
                    id="j-cleanup",
                    name="cleanup",
                    model_id="boltz2",
                    mode="predict",
                    execution_target_id="t-1",
                    params={"permanent_delete_cleanup": True, "chain_labels": {"A": "Target"}},
                    provenance={"remote_diagnostics": {"state": "returning"}},
                ),
                db.Job(
                    id="j-normal",
                    name="normal",
                    model_id="boltz2",
                    mode="predict",
                    execution_target_id="t-1",
                    params={"permanent_delete_cleanup": False, "_mutation_seed_refinement_triggered": True},
                    provenance=None,
                ),
            ])
            await s.commit()

        async with sf() as s:
            cleanup_ids = (await s.scalars(
                select(db.Job.id).where(
                    db.Job.execution_target_id.is_not(None),
                    db_dialect.json_bool_is_true(db.Job.params, "permanent_delete_cleanup"),
                )
            )).all()
            assert cleanup_ids == ["j-cleanup"]

            untriggered = (await s.scalars(
                select(db.Job.id).where(
                    db_dialect.json_bool_is_false_or_missing(db.Job.params, "_mutation_seed_refinement_triggered")
                )
            )).all()
            assert untriggered == ["j-cleanup"]

            null_prov = (await s.scalars(
                select(db.Job.id).where(
                    (db.Job.provenance.is_(None)) | (db_dialect.json_type(db.Job.provenance) == "null")
                )
            )).all()
            assert null_prov == ["j-normal"]

        # Verify EXPLAIN QUERY PLAN uses partial index ix_jobs_permanent_delete_cleanup
        with sqlite3.connect(str(db_file)) as c:
            c.execute("ANALYZE")
            c.execute("INSERT OR REPLACE INTO sqlite_stat1 VALUES (?,?,?)", ("jobs", None, "5000"))
            c.commit()
            stmt = select(db.Job.id).where(
                db.Job.execution_target_id.is_not(None),
                db_dialect.json_bool_is_true(db.Job.params, "permanent_delete_cleanup"),
            )
            compiled = stmt.compile(dialect=eng.dialect, compile_kwargs={"render_postcompile": True})
            sql_text = str(compiled)
            assert "= 1 = 1" not in sql_text, f"Double boolean coercion in SQLite SQL: {sql_text}"
            plan = " | ".join(str(r[3]) for r in c.execute("EXPLAIN QUERY PLAN " + sql_text).fetchall())
            assert "ix_jobs_permanent_delete_cleanup" in plan, f"Expected partial index, got: {plan}"
    finally:
        await eng.dispose()


# ---------------------------------------------------------------------------
# 3. Behavioral Tests: Readiness, System /db-info, Job Search, NGS & Nextflow
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_readiness_core_migration_readiness_portable_on_mock_postgresql(monkeypatch: pytest.MonkeyPatch) -> None:
    from migrations.runner import MIGRATIONS

    executed_sql: list[str] = []

    class _FakeResult:
        def __init__(self, rows: list[tuple[Any, ...]]) -> None:
            self._rows = rows

        def all(self) -> list[tuple[Any, ...]]:
            return self._rows

    class _FakeConn:
        dialect = postgresql.dialect()

        async def execute(self, stmt: Any) -> _FakeResult:
            sql = str(stmt)
            executed_sql.append(sql)
            assert "sqlite_master" not in sql
            return _FakeResult([(m.version, m.name) for m in MIGRATIONS])

        async def run_sync(self, fn: Any) -> set[str]:
            # Simulate SQLAlchemy inspector returning core tables on PostgreSQL
            return {"jobs", "designs", "schema_migrations"}

    class _FakeCtx:
        async def __aenter__(self) -> _FakeConn:
            return _FakeConn()

        async def __aexit__(self, *args: Any) -> None:
            return None

    class _FakeEngine:
        def connect(self) -> _FakeCtx:
            return _FakeCtx()

    monkeypatch.setattr(readiness, "engine", _FakeEngine())
    ready, status, meta = await readiness.core_migration_readiness()
    assert ready is True
    assert status == "at_head"
    assert meta["missing_schema_objects"] == []
    assert executed_sql and all("sqlite_master" not in s for s in executed_sql)


@pytest.mark.asyncio
async def test_system_db_info_handles_postgresql_url_without_sqlite3_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from routers import system as system_router

    monkeypatch.setenv("BMS_DATABASE_URL", "postgresql://bms:topsecret@pg.internal:5432/biomodstack")
    monkeypatch.setattr(system_router, "_require_local_admin", lambda _req: None)

    def _forbid_connect(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("sqlite3.connect must not be called for PostgreSQL URLs")

    monkeypatch.setattr(system_router.sqlite3, "connect", _forbid_connect)
    info = await system_router.get_db_info(SimpleNamespace())
    assert info.exists is True
    assert "topsecret" not in info.path
    assert "pg.internal:5432/biomodstack" in info.path
    assert info.journal_mode is None
    assert info.busy_timeout_ms is None


@pytest.mark.asyncio
async def test_ngs_molbio_n5_persist_payload_audit_receipt_portable_on_v29_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import services.ngs_molbio_n5 as ngs_n5
    from services.ngs_molbio_n5 import persist_payload_audit_operational_receipt
    from experiment_services import ValidationFailure

    monkeypatch.setattr(ngs_n5, "validate_retained_payload_ownership_receipt", lambda r: dict(r))

    exp_db = tmp_path / "exp_v29.db"
    experiment_migrations.run_all(exp_db)
    eng = db_dialect.create_bms_async_engine(f"sqlite+aiosqlite:///{exp_db}", register_sha256=False)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    receipt = {
        "audit_id": "aud-001",
        "source_commit": "a" * 40,
        "retained_at": "2026-12-11T00:00:00Z",
        "findings": 0,
    }
    try:
        async with sf() as s:
            first = await persist_payload_audit_operational_receipt(s, receipt)
            await s.commit()
            # Idempotent retry succeeds cleanly via portable ON CONFLICT DO NOTHING
            second = await persist_payload_audit_operational_receipt(s, receipt)
            assert second.receipt_id == first.receipt_id

            # Divergent body for same audit_id fails closed
            with pytest.raises(ValidationFailure):
                await persist_payload_audit_operational_receipt(
                    s,
                    {**receipt, "findings": 99},
                )
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_nextflow_publish_terminal_job_changes_portable_pg_and_sqlite(tmp_path: Path) -> None:
    from services.nextflow import publish_terminal_job_changes

    # 1. PostgreSQL mock session: verify emitted SQL uses jsonb equality, zero json_tree/json_valid
    captured_sql: list[str] = []
    pg = postgresql.dialect()

    class _FakePgSession:
        bind = SimpleNamespace(dialect=pg)

        async def execute(self, stmt: Any) -> Any:
            sql = str(stmt.compile(dialect=pg))
            captured_sql.append(sql)
            return SimpleNamespace(rowcount=1)

    snapshot = {col.name: None for col in db.Job.__table__.columns}
    snapshot.update({
        "id": "job-pg-1",
        "status": "running",
        "queue_status": "running",
        "paused": False,
        "awaiting_input": False,
        "params": {"a": 1},
        "provenance": {},
    })
    updated = await publish_terminal_job_changes(
        _FakePgSession(),
        job_id="job-pg-1",
        snapshot=snapshot,
        changes={"status": "completed", "queue_status": "completed"},
    )
    assert updated == 1
    assert len(captured_sql) == 1
    pg_sql = captured_sql[0]
    assert "::jsonb" in pg_sql
    assert "json_tree" not in pg_sql
    assert "json_valid" not in pg_sql
    assert "json_type" not in pg_sql

    # 2. Real SQLite execution: exact snapshot updates, mismatched JSON rejects
    db_file = tmp_path / "nf_cas.db"
    eng = db_dialect.create_bms_async_engine(f"sqlite+aiosqlite:///{db_file}", register_sha256=False)
    sf = async_sessionmaker(eng, expire_on_commit=False)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)
        async with sf() as s:
            j = db.Job(
                id="job-sq-1",
                name="nf-job",
                model_id="boltz2",
                mode="predict",
                status="running",
                queue_status="running",
                paused=False,
                awaiting_input=False,
                params={"x": 1, "y": 2},
                provenance={"k": "v"},
            )
            s.add(j)
            await s.commit()
            row = await s.get(db.Job, "job-sq-1")
            snap = {col.name: getattr(row, col.name) for col in db.Job.__table__.columns}
            stale = dict(snap, params={"x": 999})
            assert await publish_terminal_job_changes(s, job_id="job-sq-1", snapshot=stale, changes={"status": "completed"}) == 0
            assert await publish_terminal_job_changes(s, job_id="job-sq-1", snapshot=snap, changes={"status": "completed", "queue_status": "completed"}) == 1
            await s.commit()
    finally:
        await eng.dispose()


def test_binder_navigation_and_rfd4_compile_cleanly_for_postgresql() -> None:
    from services.binder_navigation_jobs import navigation_columns

    pg = postgresql.dialect()
    nav_stmt = select(*navigation_columns())
    nav_pg_sql = str(nav_stmt.compile(dialect=pg))
    assert "jsonb_typeof" in nav_pg_sql
    assert "json_type(" not in nav_pg_sql
    assert "json_extract" not in nav_pg_sql

    # Verify rfd4_proteina_results query expression compiles cleanly on PostgreSQL
    from sqlalchemy import func
    rfd4_stmt = select(
        db.JobArtifact.owner_job_id,
        db.JobArtifact.attempt,
        func.coalesce(
            db_dialect.json_int(db.JobArtifact.provenance, "native_generation_manifest_summary", "record_count"),
            db_dialect.json_array_length(db.JobArtifact.provenance, "native_generation_manifest", "records"),
        ),
    )
    rfd4_pg_sql = str(rfd4_stmt.compile(dialect=pg))
    assert "json_extract" not in rfd4_pg_sql
    assert "json_array_length" not in rfd4_pg_sql
    assert "jsonb_array_length" in rfd4_pg_sql
    assert "::bigint" in rfd4_pg_sql


# ---------------------------------------------------------------------------
# 4. Behavioral Tests: Blob-Ref Hydration for execution_plan_approval
# ---------------------------------------------------------------------------

def test_gpu_orchestrator_and_stage_progress_hydrate_blob_ref_approvals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import storage_blobs
    from services.gpu_orchestrator import _can_rebind_queued_remote_source
    from services.job_stage_progress import stage_evidence

    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    approval_with_expansions = {
        "approval_digest": "a" * 64,
        "declared_expansions": [{"id": "exp-1"}],
        "plan": {"metadata": {"static_components": [{"id": "stage-a", "label": "Stage A"}]}},
    }
    blob_ref = storage_blobs.store_blob_json(approval_with_expansions, data_dir=tmp_path)

    job = SimpleNamespace(
        id="job-blob-1",
        status="queued",
        queue_status="queued",
        started_at=None,
        remote_attempt_id=None,
        nextflow_run_id=None,
        execution_bundle_sha256=None,
        parent_job_id=None,
        execution_source_revision="a" * 40,
        execution_source_tree="b" * 40,
        params={},
        provenance={"execution_plan_approval": blob_ref},
    )
    # Must hydrate blob ref and block source rebind because declared_expansions is non-empty
    assert _can_rebind_queued_remote_source(job) is False
    # Must hydrate blob ref and return planned static_components
    components, _terminals = stage_evidence(job)
    assert components == [{"id": "stage-a", "label": "Stage A"}]

    # Without declared_expansions, rebind is allowed
    plain_ref = storage_blobs.store_blob_json({"approval_digest": "b" * 64, "declared_expansions": []}, data_dir=tmp_path)
    job.provenance = {"execution_plan_approval": plain_ref}
    assert _can_rebind_queued_remote_source(job) is True

    # Missing blob file degrades gracefully in stage_evidence
    missing_ref = {**blob_ref, "sha256": "f" * 64, "rel_path": "blobs/sha256/ff/" + "f" * 64 + ".json.gz"}
    job.provenance = {"execution_plan_approval": missing_ref}
    components_missing, _ = stage_evidence(job)
    assert components_missing == []


# ---------------------------------------------------------------------------
# 5. Behavioral Tests: compact_experiment_run_events.py (v29 trigger-free & legacy)
# ---------------------------------------------------------------------------

def test_compact_experiment_run_events_works_on_v29_trigger_free_and_legacy_v28_dbs(tmp_path: Path) -> None:
    script = REPO_ROOT / "scripts" / "compact_experiment_run_events.py"

    def _seed_duplicate_events(dbp: Path) -> None:
        now = "2026-12-11T00:00:00Z"
        with sqlite3.connect(str(dbp)) as conn:
            conn.execute("PRAGMA foreign_keys = OFF")
            payloads = [
                json.dumps({"status": "running", "progress": 10, "elapsed_seconds": 1}, sort_keys=True),
                json.dumps({"status": "running", "progress": 10, "elapsed_seconds": 5}, sort_keys=True),
                json.dumps({"status": "running", "progress": 20, "elapsed_seconds": 9}, sort_keys=True),
            ]
            for seq, payload in enumerate(payloads, start=1):
                conn.execute(
                    "INSERT INTO run_events "
                    "(workspace_id, workflow_run_id, sequence_number, expected_generation, "
                    "resulting_generation, idempotency_key, event_type, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("ws-1", "run-1", seq, seq - 1, seq, f"idem-{seq}", "core_live_projected", payload, now),
                )
            conn.commit()

    # Case A: Modern migrated v29 experiments.db (0 triggers)
    v29_db = tmp_path / "exp_v29.db"
    experiment_migrations.run_all(v29_db)
    _seed_duplicate_events(v29_db)
    proc = subprocess.run(
        [sys.executable, str(script), str(v29_db), "--apply", "--vacuum"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout} stderr={proc.stderr}"
    report = json.loads(proc.stdout)
    assert report["applied"] is True
    assert report["deleted"] == 1
    assert report["kept"] == 2
    assert report["vacuumed"] is True

    # Case B: Legacy pre-v29 DB with the two immutability triggers still present
    v28_db = tmp_path / "exp_v28.db"
    experiment_migrations.run_all(v28_db)
    _seed_duplicate_events(v28_db)
    with sqlite3.connect(str(v28_db)) as conn:
        conn.execute(
            "CREATE TRIGGER trg_experiment_run_events_immutable_update "
            "BEFORE UPDATE ON run_events BEGIN SELECT RAISE(ABORT, 'immutable'); END"
        )
        conn.execute(
            "CREATE TRIGGER trg_experiment_run_events_immutable_delete "
            "BEFORE DELETE ON run_events BEGIN SELECT RAISE(ABORT, 'immutable'); END"
        )
        conn.commit()
    proc2 = subprocess.run(
        [sys.executable, str(script), str(v28_db), "--apply", "--vacuum"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc2.returncode == 0, f"stdout={proc2.stdout} stderr={proc2.stderr}"
    report2 = json.loads(proc2.stdout)
    assert report2["applied"] is True
    assert report2["deleted"] == 1
    with sqlite3.connect(str(v28_db)) as conn:
        trigs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
        assert {"trg_experiment_run_events_immutable_update", "trg_experiment_run_events_immutable_delete"}.issubset(trigs)


# ---------------------------------------------------------------------------
# 6. Behavioral Tests: Portable Paths & ColabFold-CUDA Weight Resolution
# ---------------------------------------------------------------------------

def test_portable_storage_paths_and_cf_adapters_resolve_via_env_without_hardcoded_host_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services import storage_paths
    from scripts.lib import cf_af3_common
    import scripts.run_cf_boltz2_adapter as cf_boltz2
    import scripts.run_cf_esmfold2_adapter as cf_esmf2

    # storage_paths still rebases any user's legacy home .biomodstack-* prefix via regex
    moved = tmp_path / "moved_root"
    moved.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(moved))
    any_user_legacy = "/home/" + "example_legacy_user/.biomodstack-dev/bms_results/job-9/out.pdb"
    assert storage_paths.to_relative_storage_path(any_user_legacy) == "bms_results/job-9/out.pdb"
    assert storage_paths.rebase_legacy_path(any_user_legacy) == (moved / "bms_results" / "job-9" / "out.pdb").resolve()

    # ColabFold-CUDA adapters resolve CCD and bundles via BMS_WEIGHTS_ROOT without /mnt/BioModStack
    weights_root = tmp_path / "portable_weights"
    ccd_file = weights_root / "protenix" / "common" / "components.cif"
    ccd_file.parent.mkdir(parents=True, exist_ok=True)
    ccd_file.write_text("data_test\n", encoding="utf-8")
    boltz_bundle = weights_root / "colabfold_cuda" / "af3am-boltz2"
    boltz_bundle.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("BMS_WEIGHTS_ROOT", str(weights_root))
    monkeypatch.delenv("BMS_CF_CCD_PATH", raising=False)
    monkeypatch.delenv("BMS_CF_BOLTZ2_BUNDLE", raising=False)
    monkeypatch.delenv("BMS_CF_WEIGHTS_DIR", raising=False)

    assert cf_af3_common.resolve_ccd_path(None, family="protenix2") == ccd_file
    assert cf_boltz2.resolve_ccd_path(None) == ccd_file
    assert cf_boltz2.resolve_bundle_path(None) == boltz_bundle
    assert cf_esmf2.resolve_ccd_path(None) == ccd_file
    assert cf_esmf2.resolve_weights_dir(None) == weights_root / "colabfold_cuda"


@pytest.mark.asyncio
async def test_job_results_list_postgresql_search_avoids_create_function_and_instr() -> None:
    from routers import job_results

    pg = postgresql.dialect()
    compiled_queries: list[str] = []

    class _EmptyResult:
        def mappings(self) -> "_EmptyResult":
            return self

        def all(self) -> list[Any]:
            return []

        def scalar(self) -> int:
            return 0

    class _FakePgSession:
        bind = SimpleNamespace(dialect=pg)

        async def connection(self) -> Any:
            raise AssertionError("PostgreSQL search must not open raw connection for create_function")

        async def execute(self, stmt: Any) -> _EmptyResult:
            compiled_queries.append(str(stmt.compile(dialect=pg)))
            return _EmptyResult()

    # Case A: q_ignore_case_id=True on PostgreSQL uses ILIKE, never create_function/instr
    compiled_queries.clear()
    resp_ci = await job_results.list_jobs(
        q="éPREUVE",
        job_ids=None,
        model_ids=None,
        limit=100,
        offset=0,
        q_ignore_case_id=True,
        summary=True,
        session=_FakePgSession(),
    )
    assert resp_ci.total == 0
    assert compiled_queries
    joined_ci = "\n".join(compiled_queries)
    assert "ILIKE" in joined_ci.upper()
    assert "ngs_lower" not in joined_ci
    assert "instr(" not in joined_ci.lower()

    # Case B: q_ignore_case_id=False on PostgreSQL uses strpos, never instr
    compiled_queries.clear()
    resp_cs = await job_results.list_jobs(
        q="Case-0001",
        job_ids=None,
        model_ids=None,
        limit=100,
        offset=0,
        q_ignore_case_id=False,
        summary=True,
        session=_FakePgSession(),
    )
    assert resp_cs.total == 0
    joined_cs = "\n".join(compiled_queries)
    assert "strpos(" in joined_cs.lower()
    assert "instr(" not in joined_cs.lower()


@pytest.mark.asyncio
async def test_experiment_operations_build_workspace_export_skips_pragma_on_postgresql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pg = postgresql.dialect()
    monkeypatch.setenv("BMS_EXPERIMENT_EXPORT_ROOT", str(tmp_path / "exports"))
    monkeypatch.setenv("BMS_EXPERIMENT_ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    monkeypatch.setattr(experiment_operations, "deployed_source_identity", lambda: ("a" * 40, "b" * 40))

    async def _fake_ids(_session: Any, workspace_id: str) -> set[str]:
        return {workspace_id}

    async def _fake_rows(_session: Any, _model: Any, _scope: str, _ids: set[str]) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(experiment_operations, "_workspace_resource_ids", _fake_ids)
    monkeypatch.setattr(experiment_operations, "_rows_for_scope", _fake_rows)

    class _FakePgSession:
        bind = SimpleNamespace(dialect=pg)

        async def scalar(self, stmt: Any) -> Any:
            raise AssertionError(f"PRAGMA/scalar must not be invoked on PostgreSQL: {stmt}")

        async def execute(self, stmt: Any) -> Any:
            raise AssertionError(f"Unexpected execute: {stmt}")

    result = await experiment_operations.build_workspace_export(_FakePgSession(), "ws-pg-1")
    assert result["workspace_id"] == "ws-pg-1"
    assert len(result["manifest_sha256"]) == 64
    manifest_path = tmp_path / "exports" / result["export_id"] / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["database_sha256"]) == 64
    assert manifest["database_size_bytes"] > 0


def test_remediated_router_and_orchestrator_queries_compile_cleanly_on_postgresql() -> None:
    from sqlalchemy import and_, func, literal_column, or_

    pg = postgresql.dialect()
    stmts = [
        # routers/projects.py scope & search filters over Text canonical_payload
        select(experiment_models.ExperimentAggregateHead.aggregate_id).join(
            experiment_models.ExperimentRevision,
            experiment_models.ExperimentRevision.resource_id == experiment_models.ExperimentAggregateHead.current_revision_id,
        ).where(
            or_(
                db_dialect.json_text(experiment_models.ExperimentRevision.canonical_payload, "project_scope").is_(None),
                db_dialect.json_text(experiment_models.ExperimentRevision.canonical_payload, "project_scope") == "global",
            ),
            db_dialect.json_text(experiment_models.ExperimentRevision.canonical_payload, "research_objective").ilike("%bind%"),
        ),
        # routers/job_stages.py lineage lookup
        select(db.Job.id).where(db_dialect.json_text(db.Job.params, "resume_root_job_id") == "root-1"),
        # experiment_operations.py receipt dedupe lookup over Text acknowledgement_json
        select(experiment_models.ExperimentExternalEntityReceipt.id).where(
            func.coalesce(
                db_dialect.json_text(experiment_models.ExperimentExternalEntityReceipt.acknowledgement_json, "contract_digest"),
                db_dialect.json_text(experiment_models.ExperimentExternalEntityReceipt.acknowledgement_json, "claimed_contract_digest"),
                "",
            ) == "abc"
        ),
        # gpu_orchestrator.py launch-context readiness & remote hot-path filters
        select(db.Job.id).where(
            or_(
                db_dialect.json_text(db.Job.provenance, "launch_context_id").is_(None),
                and_(
                    db_dialect.json_text(db.Job.provenance, db.LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY, "schema")
                    == db.LAUNCH_CONTEXT_BINDING_PROVENANCE_SCHEMA,
                    func.length(db_dialect.json_text(db.Job.provenance, db.LAUNCH_CONTEXT_BINDING_PROVENANCE_KEY, "binding_receipt_sha256")) == 64,
                ),
            ),
            db_dialect.json_bool_is_true(db.Job.params, "permanent_delete_cleanup"),
            db_dialect.json_text(db.Job.provenance, "remote_diagnostics", "state") == literal_column("'returning'"),
        ),
    ]
    for stmt in stmts:
        sql = str(stmt.compile(dialect=pg))
        assert "json_extract" not in sql
        assert "json_type(" not in sql

