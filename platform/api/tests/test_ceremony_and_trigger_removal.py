"""Comprehensive verification for Lane 4: SQLite trigger removal, portable
schema attestation, 9-table experiment compaction, and backfill CLI.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any

import pytest
from sqlalchemy import select, text

import database
import db_dialect
import experiment_database
import experiment_migrations
import experiment_models
from experiment_models import (
    ExperimentAggregateHead,
    ExperimentIdempotencyClaim,
    ExperimentResource,
    ExperimentRevision,
    ExperimentRunAttempt,
    ExperimentRunEvent,
    ExperimentValidation,
    ExperimentWorkflowDraft,
    ExperimentWorkflowPlanAuthority,
    ExperimentWorkflowPreparation,
    ExperimentWorkflowSetupContext,
)
import experiment_services
from experiment_services import (
    canonical_json,
    create_project,
    create_run_group,
    dump_compact_experiment_json,
    load_experiment_json,
    load_workflow_plan_authority,
    prune_expired_idempotency_claims,
    public_preparation_scheduler,
    public_workflow_payload,
    sha256_text,
    validate_preparation_authority,
    verify_experiment_json_digest,
)
import metric_models
from migrations import runner as core_runner
import molbio_ngs_migrations
from services.global_experiments import workflow_setups
from services.sqlite_schema_attestation import list_sqlite_triggers
from services.storage_blobs import BLOB_REF_KEY

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKFILL_SCRIPT = REPO_ROOT / "scripts" / "backfill_experiments_repair.py"


def _sqlite_triggers(db_path: Path) -> list[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        return list_sqlite_triggers(conn)
    finally:
        conn.close()


def _build_giant_family_msa_roster(num_rows: int = 1200, seq_len: int = 450) -> tuple[dict[str, Any], str]:
    alphabet = "ACDEFGHIKLMNPQRSTVWY"
    rows = []
    fasta_lines = []
    for i in range(num_rows):
        # Vary sequence deterministically so it is realistic and ~1.7 MB total with source_text
        shift = i % len(alphabet)
        unit = alphabet[shift:] + alphabet[:shift]
        seq = (unit * ((seq_len // len(unit)) + 1))[:seq_len]
        header = f"seq_{i:05d}_family_member"
        rows.append({"row_id": f"row_{i + 1:08d}", "header": header, "sequence": seq})
        fasta_lines.append(f">seq_{i:05d}_family_member\n{seq}\n")
    fasta = "".join(fasta_lines)
    roster = {
        "molecule": "protein",
        "rows": rows,
        "source_format": "fasta",
        "source_text": fasta,
    }
    return roster, fasta


def _create_legacy_v28_experiments_db(db_path: Path) -> None:
    """Create a genuine legacy v28 experiments.db (with all 58 triggers intact)."""
    class _StopBeforeV29(Exception):
        pass

    orig_v29 = experiment_migrations._apply_v29_drop_legacy_sqlite_triggers_upgrade

    def _stop(conn: sqlite3.Connection) -> None:
        raise _StopBeforeV29()

    experiment_migrations._apply_v29_drop_legacy_sqlite_triggers_upgrade = _stop
    try:
        try:
            experiment_migrations.run_all(db_path)
        except _StopBeforeV29:
            pass
    finally:
        experiment_migrations._apply_v29_drop_legacy_sqlite_triggers_upgrade = orig_v29


# ---------------------------------------------------------------------------
# 1. Core DB (biomodstack.db) Migration 57: drop all triggers + ensure metrics
# ---------------------------------------------------------------------------

def test_core_migration_57_drops_all_triggers_and_ensures_metric_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "biomodstack.db"
    # Apply migrations up to 56 first to simulate an existing production DB with legacy triggers
    pre_57 = [m for m in core_runner.MIGRATIONS if m.version <= 56]
    import database_bootstrap
    database_bootstrap._create_base_if_empty(db_path)

    # Run all migrations through 56 (creates legacy triggers), then add a synthetic extra trigger
    orig_migrations = core_runner.MIGRATIONS
    try:
        core_runner.MIGRATIONS = pre_57
        core_runner.run_all(str(db_path))
    finally:
        core_runner.MIGRATIONS = orig_migrations

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DROP TABLE IF EXISTS design_metrics")
        conn.execute("DROP TABLE IF EXISTS job_metrics")
        conn.execute("CREATE TRIGGER IF NOT EXISTS trg_synthetic_legacy BEFORE DELETE ON jobs BEGIN SELECT 1; END")
        conn.commit()
        triggers_before = list_sqlite_triggers(conn)
    finally:
        conn.close()
    assert len(triggers_before) >= 1

    # Now run full migrations including Migration 57
    core_runner.run_all(str(db_path))
    assert _sqlite_triggers(db_path) == []
    with sqlite3.connect(str(db_path)) as c57:
        versions = {int(r[0]) for r in c57.execute("SELECT version FROM schema_migrations").fetchall()}
        assert 57 in versions

    # Verify metric tables + all 6 indexes exist
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert {"design_metrics", "job_metrics"}.issubset(tables)
        expected_indexes = {idx.name for tbl in metric_models.METRIC_TABLES for idx in tbl.indexes}
        assert expected_indexes.issubset(indexes)
        # Startup attestation must pass cleanly with 0 triggers and without sqlite_sha256 UDF
        database._attest_sqlite_startup(str(db_path))
    finally:
        conn.close()

    # Idempotent second run
    core_runner.run_all(str(db_path))
    assert _sqlite_triggers(db_path) == []


@pytest.mark.asyncio
async def test_core_init_db_fresh_has_zero_triggers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "fresh_core.db"
    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    test_engine = db_dialect.create_bms_async_engine(f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setattr(database, "engine", test_engine)
    import database_bootstrap
    database_bootstrap._create_base_if_empty(db_path)
    core_runner.run_all(str(db_path))
    try:
        await database.init_db()
        assert _sqlite_triggers(db_path) == []
        conn = sqlite3.connect(str(db_path))
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            assert {"design_metrics", "job_metrics", "jobs", "designs"}.issubset(tables)
        finally:
            conn.close()
    finally:
        await test_engine.dispose()


# ---------------------------------------------------------------------------
# 2. Experiments DB Migration 29, portable attestation, pragmas & unified DB
# ---------------------------------------------------------------------------

def test_experiments_migration_29_drops_all_58_triggers_and_attests_without_sha256(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v28_experiments.db"
    _create_legacy_v28_experiments_db(db_path)
    triggers_before = _sqlite_triggers(db_path)
    assert len(triggers_before) == 58

    # Upgrade to v29 via run_all
    experiment_migrations.run_all(db_path)
    assert _sqlite_triggers(db_path) == []

    # Plain sqlite3 connection (NO register_sqlite_sha256!) must pass attest_schema
    conn = sqlite3.connect(str(db_path))
    try:
        max_ver = conn.execute("SELECT MAX(version) FROM experiment_schema_migrations").fetchone()[0]
        assert max_ver == 29
        report = experiment_migrations.attest_schema(conn, verify_data=True, verify_definitions=True)
        assert report["ok"] is True
        assert report["trigger_count"] == 0
        assert report["missing_tables"] == []
        assert report["missing_columns"] == {}
        assert report["missing_indexes"] == []

        # Drift detection still works portably: adding an unexpected table is caught
        conn.execute("CREATE TABLE rogue_drift_table (id TEXT PRIMARY KEY)")
        drift = experiment_migrations.attest_schema(conn, verify_data=False, verify_definitions=True)
        assert drift["ok"] is False
        assert any("rogue_drift_table" in err for err in drift["definition_errors"])
        conn.execute("DROP TABLE rogue_drift_table")

        # Co-located core tables (unified DB mode) are automatically allowed
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY)")
        unified_report = experiment_migrations.attest_schema(conn, verify_data=False, verify_definitions=True)
        assert unified_report["ok"] is True
    finally:
        conn.close()


def test_molbio_ngs_attest_schema_is_portable_without_sha256_or_trigger_checks(tmp_path: Path) -> None:
    ngs_path = tmp_path / "ngs.db"
    molbio_ngs_migrations.run_all(ngs_path)
    # Drop every trigger manually and verify portable attestation still succeeds without sqlite_sha256
    conn = sqlite3.connect(str(ngs_path))
    try:
        for trig in list_sqlite_triggers(conn):
            conn.execute(f'DROP TRIGGER IF EXISTS "{trig}"')
        conn.commit()
        assert list_sqlite_triggers(conn) == []
        report = molbio_ngs_migrations.attest_schema(conn, verify_data=True, verify_definitions=True)
        assert report["ok"] is True
        assert report["missing_objects"] == []
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_experiment_database_applies_db_dialect_pragmas_and_unified_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "exp_pragmas.db"
    experiment_migrations.run_all(db_path)
    engine = experiment_database.create_experiment_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.connect() as conn:
            jm = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
            sync = (await conn.execute(text("PRAGMA synchronous"))).scalar_one()
            ts = (await conn.execute(text("PRAGMA temp_store"))).scalar_one()
            jsl = (await conn.execute(text("PRAGMA journal_size_limit"))).scalar_one()
            assert str(jm).lower() == "wal"
            assert int(sync) == 1  # NORMAL
            assert int(ts) == 2    # MEMORY
            assert int(jsl) > 0
            # Runtime connections do NOT register sqlite_sha256 UDF
            with pytest.raises(Exception):
                await conn.execute(text("SELECT sha256('abc')"))
    finally:
        await engine.dispose()

    # Unified experiment DB flag routes to BMS_DATABASE_URL
    unified_path = tmp_path / "unified.db"
    monkeypatch.setenv("BMS_UNIFIED_EXPERIMENT_DB", "1")
    monkeypatch.setenv("BMS_DATABASE_URL", f"sqlite+aiosqlite:///{unified_path}")
    assert experiment_database.unified_experiment_db_enabled() is True
    assert experiment_database.resolve_experiment_database_url() == f"sqlite+aiosqlite:///{unified_path}"


# ---------------------------------------------------------------------------
# 3. 9-table compaction under BMS_STRICT_ROW_BUDGET=1 & lossless hydration
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_giant_1_7mb_roster_lifecycle_stays_under_64kb_per_row_and_hydrates_losslessly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BMS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "1")

    db_path = tmp_path / "experiments.db"
    experiment_migrations.run_all(db_path)
    engine = experiment_database.create_experiment_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = experiment_database.create_experiment_session_factory(engine)

    roster, fasta = _build_giant_family_msa_roster(num_rows=1600, seq_len=520)
    roster_bytes = len(canonical_json(roster).encode("utf-8"))
    assert roster_bytes > 1_600_000, f"expected >1.6MB roster, got {roster_bytes}"

    native_request = {
        "name": "Giant Family MSA",
        "model_id": "family_msa_protein",
        "mode": "family_msa",
        "params": {
            "roster": roster,
            "settings": {"engine": "mafft", "threads": 1, "strategy": "fft_ns_2", "treeout": False},
        },
    }
    draft_payload = {
        "native_job_request": native_request,
        "editor_state": {"molecule": "protein", "engine": "mafft", "fasta": fasta},
    }

    try:
        async with session_factory() as session:
            project = await create_project(
                session,
                {
                    "schema": "bms.project.v1",
                    "name": "Giant Roster Project",
                    "description": "Compaction verification",
                    "research_objective": "Verify 9-table compaction under strict 64KB row budget",
                    "status": "active",
                    "needs_metadata_review": False,
                },
            )
            setup = await workflow_setups.create_workflow_setup(
                session,
                project_id=project.id,
                relationship_kind="primary",
                global_experiment_id=None,
                experiment_name="Family Experiment",
                experiment_objective="Giant alignment",
                domain_kind="protein_in_silico",
                capability_id="family_msa_protein",
                idempotency_key="setup-create-1",
            )
            saved = await workflow_setups.save_workflow_setup_draft(
                session,
                project_id=project.id,
                setup_context_id=setup["setup_context_id"],
                draft=draft_payload,
                expected_generation=0,
                idempotency_key="setup-save-1",
            )
            assert saved["draft"]["native_job_request"]["params"]["roster"] == roster

            prepared = await workflow_setups.prepare_workflow_setup_launch(
                session,
                project_id=project.id,
                setup_context_id=setup["setup_context_id"],
                expected_generation=1,
                idempotency_key="setup-prepare-1",
            )
            group = await create_run_group(
                session,
                project.id,
                [prepared["preparation_id"]],
                idempotency_key="run-group-1",
                launch_context_ids={prepared["preparation_id"]: prepared["launch_context_id"]},
            )
            # Also exercise oversized run_attempts + run_events + validations writes
            attempt = await session.scalar(
                select(ExperimentRunAttempt).where(
                    ExperimentRunAttempt.preparation_id == prepared["preparation_id"]
                )
            )
            assert attempt is not None
            big_receipt = {"schema": "bms.test.receipt.v1", "roster_copy": roster, "status": "ok"}
            attempt.runtime_identity_json = dump_compact_experiment_json(big_receipt)
            attempt.terminal_receipt_json = dump_compact_experiment_json(big_receipt)
            attempt.terminal_receipt_sha256 = sha256_text(attempt.terminal_receipt_json)
            session.add(
                ExperimentRunEvent(
                    workspace_id=project.id,
                    workflow_run_id=attempt.workflow_run_id,
                    sequence_number=99,
                    expected_generation=0,
                    resulting_generation=1,
                    idempotency_key="giant-event-1",
                    event_type="giant_test_event",
                    payload_json=dump_compact_experiment_json(big_receipt),
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
            )
            await session.commit()

            # Verify lossless hydration through public read paths
            reopened_setup = await workflow_setups.get_workflow_setup(
                session, project_id=project.id, setup_context_id=setup["setup_context_id"]
            )
            assert reopened_setup["draft"]["native_job_request"]["params"]["roster"] == roster
            assert reopened_setup["draft"]["fasta"] == fasta

            # Idempotency replay of giant response must hydrate losslessly
            replayed_save = await workflow_setups.save_workflow_setup_draft(
                session,
                project_id=project.id,
                setup_context_id=setup["setup_context_id"],
                draft=draft_payload,
                expected_generation=0,
                idempotency_key="setup-save-1",
            )
            assert replayed_save["draft"]["native_job_request"]["params"]["roster"] == roster

            authority_row, hydrated_contract = await load_workflow_plan_authority(
                session, (await session.get(ExperimentWorkflowSetupContext, setup["setup_context_id"])).workflow_id
            )
            normalized_roster = hydrated_contract["capability"]["normalized_job_request"]["params"]["roster"]
            assert normalized_roster["source_text"] == fasta
            assert len(normalized_roster["rows"]) == len(roster["rows"])
            assert [(r["row_id"], r["header"], r["sequence"]) for r in normalized_roster["rows"]] == [
                (r["row_id"], r["header"], r["sequence"]) for r in roster["rows"]
            ]

            prep_row = await session.get(ExperimentWorkflowPreparation, prepared["preparation_id"])
            assert prep_row is not None
            await validate_preparation_authority(session, prep_row)
            sched = public_preparation_scheduler(json.loads(prep_row.scheduler_payload_json))
            assert sched["params"]["roster"] == normalized_roster

            rev_row = await session.get(ExperimentRevision, prep_row.workflow_revision_id)
            assert rev_row is not None
            wf_pub = public_workflow_payload(json.loads(rev_row.canonical_payload))
            assert wf_pub["scheduler"]["params"]["roster"] == normalized_roster
            assert load_experiment_json(attempt.terminal_receipt_json)["roster_copy"] == roster
            assert group.resource_id
    finally:
        await engine.dispose()

    # Inspect raw SQLite storage across all 9 tables: EVERY single row < 64 KB!
    conn = sqlite3.connect(str(db_path))
    try:
        table_cols = {
            "workflow_setup_contexts": ("capability_contract_json", "draft_json"),
            "idempotency_claims": ("response_json",),
            "workflow_drafts": ("canonical_payload",),
            "revisions": ("canonical_payload", "provenance_json"),
            "workflow_plan_authority": ("capability_contract_json",),
            "workflow_preparations": ("normalized_request_json", "scheduler_payload_json", "validation_receipt_json"),
            "run_events": ("payload_json",),
            "run_attempts": ("external_binding_receipt_json", "runtime_identity_json", "terminal_receipt_json"),
            "validations": ("receipt_json",),
        }
        blob_ref_tables = set()
        for tbl, cols in table_cols.items():
            rows = conn.execute(f"SELECT {', '.join(cols)} FROM {tbl}").fetchall()
            assert len(rows) >= 1, f"expected at least 1 row in {tbl}"
            for row in rows:
                row_total = sum(len(v.encode("utf-8")) for v in row if isinstance(v, str))
                assert row_total < 65_536, f"{tbl} row exceeded 64KB: {row_total} bytes"
                if any(isinstance(v, str) and BLOB_REF_KEY in v for v in row):
                    blob_ref_tables.add(tbl)
        # Oversized roster was stored in Tier-2 blobs across the hot cloning tables
        assert {
            "workflow_setup_contexts",
            "idempotency_claims",
            "workflow_drafts",
            "revisions",
            "workflow_plan_authority",
            "workflow_preparations",
            "run_events",
            "run_attempts",
        }.issubset(blob_ref_tables)
        blob_files = list((tmp_path / "blobs" / "sha256").rglob("*.gz"))
        assert len(blob_files) >= 1
        # DB file itself remains tiny despite ~15MB+ of logical cloned payloads!
        assert db_path.stat().st_size < 1_000_000
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_prune_expired_idempotency_claims_preserves_recent_and_cancel_scopes(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ttl.db"
    experiment_migrations.run_all(db_path)
    engine = experiment_database.create_experiment_engine(f"sqlite+aiosqlite:///{db_path}")
    session_factory = experiment_database.create_experiment_session_factory(engine)
    now_dt = datetime(2026, 12, 11, 0, 0, 0, tzinfo=timezone.utc)
    old_ts = (now_dt - timedelta(days=30)).isoformat()
    fresh_ts = (now_dt - timedelta(hours=2)).isoformat()
    try:
        async with session_factory() as session:
            session.add_all([
                ExperimentResource(id="ws-ttl", kind="workspace", workspace_id=None, lifecycle_owner_id=None, created_at=old_ts),
                ExperimentResource(id="res-1", kind="workflow_setup_context", workspace_id="ws-ttl", lifecycle_owner_id="ws-ttl", created_at=old_ts),
                ExperimentResource(id="res-2", kind="workflow_setup_context", workspace_id="ws-ttl", lifecycle_owner_id="ws-ttl", created_at=fresh_ts),
                ExperimentResource(id="res-3", kind="run_group", workspace_id="ws-ttl", lifecycle_owner_id="ws-ttl", created_at=old_ts),
            ])
            await session.flush()
            session.add_all([
                ExperimentIdempotencyClaim(
                    scope="workflow-setup:old",
                    idempotency_key="k1",
                    request_sha256="a" * 64,
                    result_resource_id="res-1",
                    response_json=canonical_json({"ok": True}),
                    created_at=old_ts,
                ),
                ExperimentIdempotencyClaim(
                    scope="workflow-setup:fresh",
                    idempotency_key="k2",
                    request_sha256="b" * 64,
                    result_resource_id="res-2",
                    response_json=canonical_json({"ok": True}),
                    created_at=fresh_ts,
                ),
                ExperimentIdempotencyClaim(
                    scope="run-group-cancel:" + "c" * 64,
                    idempotency_key="k3",
                    request_sha256="c" * 64,
                    result_resource_id="res-3",
                    response_json=canonical_json({"cancelled": True}),
                    created_at=old_ts,
                ),
            ])
            await session.commit()

            deleted = await prune_expired_idempotency_claims(
                session, max_age_seconds=7 * 86400, now_dt=now_dt
            )
            await session.commit()
            assert deleted == 1

            remaining = {
                row.scope
                for row in (await session.scalars(select(ExperimentIdempotencyClaim))).all()
            }
            assert remaining == {"workflow-setup:fresh", "run-group-cancel:" + "c" * 64}
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 4. scripts/backfill_experiments_repair.py: dry-run, apply, idempotency, restore
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_backfill_experiments_repair_cli_dry_run_apply_idempotent_and_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    db_path = data_dir / "experiments.db"
    backup_path = tmp_path / "experiments.pre-repair.bak"

    # Create a genuine legacy v28 DB with all 58 triggers intact
    _create_legacy_v28_experiments_db(db_path)
    assert len(_sqlite_triggers(db_path)) == 58

    # Populate genuine bloated inline rows across all 9 target tables on the v28 DB
    # (bypassing compaction temporarily to simulate pre-repair historical bloat)
    roster, fasta = _build_giant_family_msa_roster(num_rows=900, seq_len=450)
    big_receipt = {"schema": "bms.legacy-terminal.v1", "roster_copy": roster, "status": "ok"}
    native_request = {
        "name": "Legacy Giant MSA",
        "model_id": "family_msa_protein",
        "mode": "family_msa",
        "params": {
            "roster": roster,
            "settings": {"engine": "mafft", "threads": 1, "strategy": "fft_ns_2", "treeout": False},
        },
    }
    draft_payload = {
        "native_job_request": native_request,
        "editor_state": {"molecule": "protein", "engine": "mafft", "fasta": fasta},
    }

    with monkeypatch.context() as mp:
        mp.setenv("BMS_STRICT_ROW_BUDGET", "0")
        mp.setattr(experiment_services, "compact_experiment_payload", lambda value, **kw: value)
        engine = experiment_database.create_experiment_engine(f"sqlite+aiosqlite:///{db_path}")
        try:
            async with experiment_database.create_experiment_session_factory(engine)() as session:
                project = await create_project(
                    session,
                    {
                        "schema": "bms.project.v1",
                        "name": "Legacy Bloated Project",
                        "description": "Pre-repair v28 bloat fixture",
                        "research_objective": "Verify backfill CLI repair",
                        "status": "active",
                        "needs_metadata_review": False,
                    },
                )
                project_id = project.id
                setup = await workflow_setups.create_workflow_setup(
                    session,
                    project_id=project_id,
                    relationship_kind="primary",
                    global_experiment_id=None,
                    experiment_name="Legacy Family",
                    experiment_objective="Bloated alignment",
                    domain_kind="protein_in_silico",
                    capability_id="family_msa_protein",
                    idempotency_key="legacy-create-1",
                )
                setup_id = setup["setup_context_id"]
                await workflow_setups.save_workflow_setup_draft(
                    session,
                    project_id=project_id,
                    setup_context_id=setup_id,
                    draft=draft_payload,
                    expected_generation=0,
                    idempotency_key="legacy-save-1",
                )
                prepared = await workflow_setups.prepare_workflow_setup_launch(
                    session,
                    project_id=project_id,
                    setup_context_id=setup_id,
                    expected_generation=1,
                    idempotency_key="legacy-prepare-1",
                )
                prep_id = prepared["preparation_id"]
                await create_run_group(
                    session,
                    project_id,
                    [prep_id],
                    idempotency_key="legacy-rg-1",
                    launch_context_ids={prep_id: prepared["launch_context_id"]},
                )
                attempt = await session.scalar(
                    select(ExperimentRunAttempt).where(ExperimentRunAttempt.preparation_id == prep_id)
                )
                assert attempt is not None
                big_receipt_json = canonical_json(big_receipt)
                attempt.runtime_identity_json = big_receipt_json
                attempt.terminal_receipt_json = big_receipt_json
                attempt.terminal_receipt_sha256 = sha256_text(big_receipt_json)
                session.add(
                    ExperimentRunEvent(
                        workspace_id=project_id,
                        workflow_run_id=attempt.workflow_run_id,
                        sequence_number=99,
                        expected_generation=0,
                        resulting_generation=1,
                        idempotency_key="legacy-big-event-1",
                        event_type="legacy_terminal_projected",
                        payload_json=big_receipt_json,
                        created_at=datetime.now(timezone.utc).isoformat(),
                    )
                )
                val_res = ExperimentResource(
                    id="val-legacy-big",
                    kind="validation",
                    workspace_id=project_id,
                    lifecycle_owner_id=attempt.resource_id,
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
                session.add(val_res)
                await session.flush()
                session.add(
                    ExperimentValidation(
                        resource_id=val_res.id,
                        subject_resource_id=attempt.resource_id,
                        validator_name="legacy-big-validator",
                        validator_version="1",
                        outcome="valid",
                        input_graph_sha256=sha256_text("[]"),
                        receipt_json=big_receipt_json,
                        receipt_sha256=sha256_text(big_receipt_json),
                        created_at=datetime.now(timezone.utc).isoformat(),
                    )
                )
                wf_id = (await session.get(ExperimentWorkflowSetupContext, setup_id)).workflow_id
                await session.commit()
        finally:
            await engine.dispose()

    # Force WAL checkpoint so db_path.stat().st_size reflects full bloated inline storage
    c_chk = sqlite3.connect(str(db_path))
    try:
        c_chk.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        c_chk.close()

    size_before = db_path.stat().st_size
    assert size_before > 8_000_000, f"expected >8MB bloated DB, got {size_before}"
    assert not (data_dir / "blobs").exists()

    # 1. Dry-run (default): strictly read-only, no blobs written, 58 triggers untouched
    dry_proc = subprocess.run(
        [sys.executable, str(BACKFILL_SCRIPT), "--db", str(db_path), "--data-dir", str(data_dir), "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    dry_report = json.loads(dry_proc.stdout)
    assert dry_report["mode"] == "dry_run"
    assert dry_report["triggers_before"] == 58
    assert dry_report["triggers_after"] == 58
    assert dry_report["triggers_planned_drop"] == 58
    assert dry_report["rows_updated"] >= 9
    assert dry_report["estimated_bytes_reclaimed"] > 8_000_000
    assert not (data_dir / "blobs").exists()
    assert len(_sqlite_triggers(db_path)) == 58

    # 2. --apply without --backup must fail cleanly
    bad_proc = subprocess.run(
        [sys.executable, str(BACKFILL_SCRIPT), "--db", str(db_path), "--data-dir", str(data_dir), "--apply"],
        capture_output=True,
        text=True,
    )
    assert bad_proc.returncode == 2

    # 3. --apply --backup <path> --vacuum --json
    apply_proc = subprocess.run(
        [
            sys.executable,
            str(BACKFILL_SCRIPT),
            "--db",
            str(db_path),
            "--data-dir",
            str(data_dir),
            "--apply",
            "--backup",
            str(backup_path),
            "--vacuum",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    apply_report = json.loads(apply_proc.stdout)
    assert apply_report["mode"] == "apply"
    assert apply_report["triggers_before"] == 58
    assert apply_report["triggers_after"] == 0
    assert apply_report["rows_updated"] >= 9
    assert apply_report["unique_blobs"] >= 1
    assert apply_report["integrity_check"] == "ok"
    assert apply_report["schema_attestation_ok"] is True
    assert backup_path.is_file()
    assert db_path.stat().st_size < size_before * 0.15
    assert _sqlite_triggers(db_path) == []

    # Verify lossless hydration, ORM reconstructors, and cross-table authority checks AFTER backfill!
    engine = experiment_database.create_experiment_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with experiment_database.create_experiment_session_factory(engine)() as session:
            # Every idempotency_claim loads cleanly through ExperimentIdempotencyClaim reconstructor
            claims = (await session.scalars(select(ExperimentIdempotencyClaim))).all()
            assert len(claims) >= 2
            for claim in claims:
                assert claim.response_sha256 == sha256_text(claim.response_json)

            # Reopen setup, plan authority, and validate preparation authority on backfilled rows
            reopened = await workflow_setups.get_workflow_setup(
                session, project_id=project_id, setup_context_id=setup_id
            )
            assert reopened["draft"]["native_job_request"]["params"]["roster"] == roster
            assert reopened["draft"]["fasta"] == fasta

            _auth, contract = await load_workflow_plan_authority(session, wf_id)
            assert contract["capability"]["normalized_job_request"]["params"]["roster"]["source_text"] == fasta

            prep_row = await session.get(ExperimentWorkflowPreparation, prep_id)
            assert prep_row is not None
            await validate_preparation_authority(session, prep_row)

            val_row = await session.get(ExperimentValidation, "val-legacy-big")
            assert val_row is not None
            assert verify_experiment_json_digest(val_row.receipt_json, val_row.receipt_sha256) is True
            assert load_experiment_json(val_row.receipt_json) == big_receipt
    finally:
        await engine.dispose()

    # 4. Idempotent second --apply updates 0 rows and drops 0 triggers
    backup_path_2 = tmp_path / "experiments.pre-repair-2.bak"
    second_proc = subprocess.run(
        [
            sys.executable,
            str(BACKFILL_SCRIPT),
            "--db",
            str(db_path),
            "--data-dir",
            str(data_dir),
            "--apply",
            "--backup",
            str(backup_path_2),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    second_report = json.loads(second_proc.stdout)
    assert second_report["triggers_before"] == 0
    assert second_report["triggers_after"] == 0
    assert second_report["rows_updated"] == 0
    assert second_report["schema_attestation_ok"] is True

    # 5. --restore restores original v28 DB with 58 triggers intact
    restore_proc = subprocess.run(
        [
            sys.executable,
            str(BACKFILL_SCRIPT),
            "--db",
            str(db_path),
            "--restore",
            str(backup_path),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    restore_report = json.loads(restore_proc.stdout)
    assert restore_report["integrity_check"] == "ok"
    assert len(_sqlite_triggers(db_path)) == 58
    assert db_path.stat().st_size >= 8_000_000
