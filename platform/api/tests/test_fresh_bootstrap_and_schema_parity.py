"""Clean-room fresh-install bootstrap, schema parity, PostgreSQL DDL, and E2E smoke tests.

Verifies:
- Fresh-install bootstrap from a completely empty BMS_DATA_DIR via migrate_database(),
  init_db(), init_experiment_db(), and cli_db init + doctor (0 triggers, WAL + tuned
  pragmas, required indexes, experiment_migrations.attest_schema ok).
- Schema parity across Base.metadata (database.py + metric_models.py), migrate+init_db,
  Alembic 0001_baseline, and ExperimentBase.metadata vs init_experiment_db.
- PostgreSQL DDL compilation of every table and index in Base.metadata and
  ExperimentBase.metadata (zero SQLite-only constructs, native TIMESTAMP for
  LenientSQLiteDateTime, portable CheckConstraints, matching postgresql_where clauses).
- Full fresh-DB synthetic lifecycle under BMS_STRICT_ROW_BUDGET=1 (project creation,
  large inline MSA submission, Protenix/Boltz2/RFAntibody ingestion, ipsae_interface
  AnalysisRun writeback, lazy residue_plddt hydration, 100% blob checksum verification,
  and healthy cli_db doctor exit 0).
- Backfill storage repair coverage for residual hot-table bloat and path columns.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.dialects import postgresql, sqlite as sqlite_dialect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for _p in (str(API_ROOT), str(REPO_ROOT), str(SCRIPTS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import database as db  # noqa: E402
from database import AnalysisRun, Base, Design, Job, LenientSQLiteDateTime, OntSignalMappingProfile, get_session  # noqa: E402
from db_dialect import (  # noqa: E402
    HOT_ROW_BUDGET_TABLES,
    create_bms_async_engine,
    install_row_size_guard,
)
import experiment_database  # noqa: E402
import experiment_migrations  # noqa: E402
from experiment_models import ExperimentBase  # noqa: E402
import experiment_services  # noqa: E402
import metric_models  # noqa: E402
from metric_models import (  # noqa: E402
    query_design_metrics_grouped,
    query_job_metrics_grouped,
)
from routers import designs as designs_router  # noqa: E402
from routers import jobs as jobs_router  # noqa: E402
from services import job_submission, storage_blobs  # noqa: E402
from services.analysis_runs import complete_analysis_run  # noqa: E402
from services.metric_extractors import heavy_arrays  # noqa: E402
from services.result_ingester import ingest_job_results  # noqa: E402

_BLOB_REL_RE = re.compile(r"blobs/sha256/([0-9a-f]{2})/([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,31})\.gz")

# Legacy FrustraMPNN design columns retained in SQLite migration history (Migration 23/53)
# after relational FrustraMPNN tables were retired from the ORM.
_RETIRED_SQLITE_DESIGN_COLUMNS = frozenset({
    "frustrampnn_contract_version",
    "frustrampnn_failure_class",
    "frustrampnn_failure_detail",
    "frustrampnn_landscape_relpath",
    "frustrampnn_manifest_relpath",
    "frustrampnn_runtime_sha256",
    "frustrampnn_source_sha256",
    "frustrampnn_status",
    "frustrampnn_summary_relpath",
})


def _isolated_env(tmp_path: Path, data_dir: Path, *, use_bms_data_dir_only: bool = True) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("BMS_") and k != "DATABASE_URL"
    }
    home = tmp_path / f"home_{data_dir.name}"
    home.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_STATE_HOME"] = str(home / ".local" / "state")
    env["BMS_HOME"] = str(REPO_ROOT)
    env["PYTHONPATH"] = f"{API_ROOT}:{REPO_ROOT}"
    env["BMS_DATA_DIR"] = str(data_dir)
    if not use_bms_data_dir_only:
        env["BMS_DATA"] = str(data_dir)
    return env


def _introspect_sqlite(db_path: Path) -> tuple[dict[str, dict[str, Any]], list[str]]:
    conn = sqlite3.connect(str(db_path))
    try:
        tables: dict[str, dict[str, Any]] = {}
        for (tname,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall():
            cols = {
                str(r[1]): str(r[2] or "").upper()
                for r in conn.execute(f'PRAGMA table_info("{tname}")').fetchall()
            }
            idxs = {
                str(r[0]): str(r[1] or "")
                for r in conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND name NOT LIKE 'sqlite_%'",
                    (tname,),
                ).fetchall()
            }
            tables[str(tname)] = {"cols": cols, "idxs": idxs}
        triggers = [
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' ORDER BY name").fetchall()
        ]
        return tables, triggers
    finally:
        conn.close()


def _walk_blob_refs(obj: Any, out: set[tuple[str, str]]) -> None:
    if isinstance(obj, dict):
        if obj.get("__bms_blob_ref__") is True and isinstance(obj.get("sha256"), str):
            out.add((obj["sha256"].lower(), str(obj.get("ext") or "json").lower()))
        for v in obj.values():
            _walk_blob_refs(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _walk_blob_refs(item, out)


def _collect_and_verify_db_blobs(db_paths: list[Path], data_dir: Path) -> int:
    refs: set[tuple[str, str]] = set()
    for db_path in db_paths:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.execute("PRAGMA query_only = ON")
        try:
            tables = [
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            for tbl in tables:
                for row in conn.execute(f'SELECT * FROM "{tbl}"'):
                    for val in row:
                        if not isinstance(val, str):
                            continue
                        if "__bms_blob_ref__" in val:
                            _walk_blob_refs(json.loads(val), refs)
                        if "blobs/sha256/" in val:
                            for m in _BLOB_REL_RE.finditer(val):
                                assert m.group(1) == m.group(2)[:2]
                                refs.add((m.group(2), m.group(3)))
        finally:
            conn.close()

    blob_root = data_dir / "blobs" / "sha256"
    for sha, ext in sorted(refs):
        blob_file = blob_root / sha[:2] / f"{sha}.{ext}.gz"
        assert blob_file.is_file() and not blob_file.is_symlink(), f"Missing blob {blob_file}"
        raw = gzip.decompress(blob_file.read_bytes())
        assert hashlib.sha256(raw).hexdigest() == sha, f"SHA-256 mismatch for {blob_file}"
    return len(refs)


def _write_two_chain_pdb(path: Path, bfactors: tuple[float, ...] = (91.4, 88.2, 84.6, 92.8)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    chains = ("A", "A", "B", "B")
    resseqs = (1, 2, 1, 2)
    lines = [
        f"ATOM  {idx:5d}  CA  ALA {chain}{resseq:4d}    "
        f"{idx * 2.0:8.3f}{0.0:8.3f}{0.0:8.3f}  1.00{bf:6.2f}           C"
        for idx, (chain, resseq, bf) in enumerate(zip(chains, resseqs, bfactors), start=1)
    ]
    lines.append("END")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_two_chain_cif(path: Path, bfactors: tuple[float, ...] = (94.0, 91.5, 86.0, 89.5)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "data_model",
        "loop_",
        "_atom_site.group_PDB",
        "_atom_site.id",
        "_atom_site.type_symbol",
        "_atom_site.label_atom_id",
        "_atom_site.label_comp_id",
        "_atom_site.label_asym_id",
        "_atom_site.label_seq_id",
        "_atom_site.Cartn_x",
        "_atom_site.Cartn_y",
        "_atom_site.Cartn_z",
        "_atom_site.occupancy",
        "_atom_site.B_iso_or_equiv",
        "_atom_site.auth_seq_id",
        "_atom_site.auth_asym_id",
        "_atom_site.pdbx_PDB_model_num",
    ]
    chains = ("A", "A", "B", "B")
    seqs = (1, 2, 1, 2)
    for idx, (chain, seq, bf) in enumerate(zip(chains, seqs, bfactors), start=1):
        lines.append(
            f"ATOM {idx} C CA ALA {chain} {seq} {idx * 2.0:.3f} 0.000 0.000 1.00 {bf:.2f} {seq} {chain} 1"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 2(a). Clean-room fresh-install bootstrap (empty BMS_DATA_DIR)
# ---------------------------------------------------------------------------


def test_fresh_install_bootstrap_with_bms_data_dir_only_and_cli_db_doctor(tmp_path: Path) -> None:
    # Part 1: Boot empty BMS_DATA_DIR via migrate_database() + init_db() + init_experiment_db()
    data_init = tmp_path / "fresh_init"
    data_init.mkdir()
    env_init = _isolated_env(tmp_path, data_init, use_bms_data_dir_only=True)

    bootstrap_script = """
import asyncio, json, sqlite3
from pathlib import Path
from sqlalchemy import text
import database, database_bootstrap, experiment_database, experiment_migrations, paths

data_root = paths.get_data_root()
core_path = paths.get_db_path()
exp_path = paths.get_experiment_db_path()
database_bootstrap.migrate_database(str(core_path))

async def _run():
    await database.init_db()
    await experiment_database.init_experiment_db()
    async with database.engine.connect() as conn:
        core_pragmas = {
            k: (await conn.execute(text(f"PRAGMA {k}"))).scalar()
            for k in ("journal_mode", "synchronous", "foreign_keys", "busy_timeout", "journal_size_limit", "cache_size", "temp_store", "mmap_size")
        }
    async with experiment_database.experiment_engine.connect() as conn:
        exp_pragmas = {
            k: (await conn.execute(text(f"PRAGMA {k}"))).scalar()
            for k in ("journal_mode", "synchronous", "foreign_keys", "busy_timeout")
        }
    await database.engine.dispose()
    await experiment_database.experiment_engine.dispose()
    return core_pragmas, exp_pragmas

core_pragmas, exp_pragmas = asyncio.run(_run())
with sqlite3.connect(str(exp_path)) as econ:
    attest = experiment_migrations.attest_schema(econ, verify_data=True, verify_definitions=True)
print(json.dumps({
    "data_root": str(data_root),
    "core_path": str(core_path),
    "exp_path": str(exp_path),
    "core_pragmas": core_pragmas,
    "exp_pragmas": exp_pragmas,
    "attest": {
        "ok": attest["ok"],
        "trigger_count": attest["trigger_count"],
        "missing_tables": attest["missing_tables"],
        "missing_columns": attest["missing_columns"],
        "missing_indexes": attest["missing_indexes"],
        "foreign_key_errors": attest["foreign_key_errors"],
        "migration_ledger_valid": attest["migration_ledger_valid"],
        "definition_errors": attest["definition_errors"],
    },
}))
"""
    proc = subprocess.run(
        [sys.executable, "-c", bootstrap_script],
        cwd=API_ROOT,
        env=env_init,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f"Fresh bootstrap failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])

    assert Path(payload["data_root"]).resolve() == data_init.resolve()
    assert Path(payload["core_path"]).resolve() == (data_init / "biomodstack.db").resolve()
    assert Path(payload["exp_path"]).resolve() == (data_init / "experiments.db").resolve()

    cp = payload["core_pragmas"]
    assert str(cp["journal_mode"]).lower() == "wal"
    assert int(cp["synchronous"]) == 1
    assert int(cp["foreign_keys"]) == 1
    assert int(cp["busy_timeout"]) >= 30000
    assert int(cp["journal_size_limit"]) == 67_108_864
    assert int(cp["cache_size"]) == -64_000
    assert int(cp["temp_store"]) == 2
    assert int(cp["mmap_size"]) == 268_435_456

    ep = payload["exp_pragmas"]
    assert str(ep["journal_mode"]).lower() == "wal"
    assert int(ep["synchronous"]) == 1
    assert int(ep["foreign_keys"]) == 1
    assert int(ep["busy_timeout"]) >= 30000

    att = payload["attest"]
    assert att["ok"] is True
    assert att["trigger_count"] == 0
    assert att["missing_tables"] == []
    assert att["missing_columns"] == {}
    assert att["missing_indexes"] == []
    assert att["foreign_key_errors"] == []
    assert att["migration_ledger_valid"] is True
    assert att["definition_errors"] == []

    # Check 0 triggers, integrity_check ok, foreign_key_check clean on both DBs
    for db_file in (data_init / "biomodstack.db", data_init / "experiments.db"):
        _, triggers = _introspect_sqlite(db_file)
        assert triggers == [], f"Expected 0 triggers in {db_file.name}, got {triggers}"
        with sqlite3.connect(str(db_file)) as con:
            assert con.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert con.execute("PRAGMA foreign_key_check").fetchall() == []

    # Part 2: Boot a second completely empty BMS_DATA_DIR via bms db init + bms db doctor
    data_cli = tmp_path / "fresh_cli"
    data_cli.mkdir()
    env_cli = _isolated_env(tmp_path, data_cli, use_bms_data_dir_only=True)

    r_init = subprocess.run(
        [sys.executable, str(API_ROOT / "cli_db.py"), "init", "--json"],
        cwd=API_ROOT,
        env=env_cli,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r_init.returncode == 0, f"cli_db init failed: {r_init.stderr}\n{r_init.stdout}"
    init_json = json.loads(r_init.stdout)
    assert init_json["ok"] is True
    assert Path(init_json["target"]).resolve() == (data_cli / "biomodstack.db").resolve()
    assert init_json["used_bootstrap"] is True
    assert init_json["experiments_initialized"] is True
    assert init_json["journal_mode"] == "wal"
    assert init_json["foreign_keys"] == 1

    r_doc = subprocess.run(
        [sys.executable, str(API_ROOT / "cli_db.py"), "doctor", "--json"],
        cwd=API_ROOT,
        env=env_cli,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r_doc.returncode == 0, f"cli_db doctor failed: {r_doc.stderr}\n{r_doc.stdout}"
    doc_json = json.loads(r_doc.stdout)
    assert doc_json["ok"] is True
    assert doc_json["errors"] == []
    assert doc_json["indexes"]["missing_required_indexes"] == []
    _, cli_core_triggers = _introspect_sqlite(data_cli / "biomodstack.db")
    _, cli_exp_triggers = _introspect_sqlite(data_cli / "experiments.db")
    assert cli_core_triggers == []
    assert cli_exp_triggers == []


# ---------------------------------------------------------------------------
# 2(b). Schema Parity: Base.metadata vs migrate+init_db vs Alembic 0001_baseline
#       and ExperimentBase.metadata vs init_experiment_db
# ---------------------------------------------------------------------------


def test_core_orm_vs_migrations_vs_alembic_baseline_schema_parity(tmp_path: Path) -> None:
    # 1. Pure ORM Base.metadata.create_all
    orm_db = tmp_path / "orm_core.db"
    eng_orm = create_engine(f"sqlite:///{orm_db}")
    Base.metadata.create_all(bind=eng_orm)
    eng_orm.dispose()

    # 2. Alembic 0001_baseline standalone execution + env.py target_metadata check
    env_spec = importlib.util.spec_from_file_location("_parity_alembic_env", API_ROOT / "alembic_env" / "env.py")
    assert env_spec and env_spec.loader
    env_mod = importlib.util.module_from_spec(env_spec)
    env_spec.loader.exec_module(env_mod)
    assert env_mod.target_metadata is Base.metadata

    alembic_db = tmp_path / "alembic_core.db"
    eng_alb = create_engine(f"sqlite:///{alembic_db}")
    base_spec = importlib.util.spec_from_file_location(
        "_parity_alembic_0001",
        API_ROOT / "alembic_env" / "versions" / "0001_baseline.py",
    )
    assert base_spec and base_spec.loader
    base_mod = importlib.util.module_from_spec(base_spec)
    base_spec.loader.exec_module(base_mod)

    class _FakeOp:
        def __init__(self, conn):
            self._conn = conn

        def get_bind(self):
            return self._conn

    with eng_alb.begin() as conn:
        base_mod.op = _FakeOp(conn)
        base_mod.upgrade()
    eng_alb.dispose()

    # 3. Real migrate_database() + init_db() in fresh BMS_DATA_DIR
    mig_dir = tmp_path / "mig_core"
    mig_dir.mkdir()
    env_mig = _isolated_env(tmp_path, mig_dir, use_bms_data_dir_only=True)
    r_mig = subprocess.run(
        [
            sys.executable,
            "-c",
            "import asyncio, database, database_bootstrap, paths; "
            "database_bootstrap.migrate_database(str(paths.get_db_path())); "
            "asyncio.run(database.init_db())",
        ],
        cwd=API_ROOT,
        env=env_mig,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r_mig.returncode == 0, f"migrate+init_db failed: {r_mig.stderr}"

    t_orm, trig_orm = _introspect_sqlite(orm_db)
    t_alb, trig_alb = _introspect_sqlite(alembic_db)
    t_mig, trig_mig = _introspect_sqlite(mig_dir / "biomodstack.db")

    assert trig_orm == [] and trig_alb == [] and trig_mig == []

    # Base.metadata and Alembic 0001_baseline must be 100% identical (including metric tables)
    assert "design_metrics" in t_alb and "job_metrics" in t_alb
    assert set(t_orm) == set(t_alb)
    for tname in t_orm:
        assert t_orm[tname]["cols"] == t_alb[tname]["cols"], f"Alembic column drift on {tname}"
        assert set(t_orm[tname]["idxs"]) == set(t_alb[tname]["idxs"]), f"Alembic index drift on {tname}"

    # Base.metadata and migrate+init_db must have identical application table set
    app_tables_mig = set(t_mig) - {"schema_migrations"}
    assert set(t_orm) == app_tables_mig, (
        f"Table drift: ORM-only={sorted(set(t_orm) - app_tables_mig)}, "
        f"mig-only={sorted(app_tables_mig - set(t_orm))}"
    )

    # Column parity across all 61 application tables
    for tname in sorted(t_orm):
        orm_cols = set(t_orm[tname]["cols"])
        mig_cols = set(t_mig[tname]["cols"])
        assert orm_cols - mig_cols == set(), f"ORM-only columns on {tname}: {orm_cols - mig_cols}"
        extra_mig = mig_cols - orm_cols
        if tname == "designs":
            extra_mig = extra_mig - _RETIRED_SQLITE_DESIGN_COLUMNS
        assert extra_mig == set(), f"Migration-only columns on {tname}: {extra_mig}"

    # Every portable hotpath, metric, and uniqueness index must exist in BOTH ORM and migrate+init_db
    required_portable_indexes = {
        "jobs": {
            "ix_jobs_queue_status",
            "ix_jobs_model_status",
            "ix_jobs_queue_sched",
            "ix_jobs_status_awaiting",
            "ix_jobs_awaiting_true",
            "ix_jobs_remote_state_active",
            "ix_jobs_target_started_at",
        },
        "execution_targets": {
            "ix_execution_targets_provider_state",
            "ix_execution_targets_active",
            "ix_execution_targets_leased_nonnull",
        },
        "analysis_runs": {"ix_analysis_runs_dispatch"},
        "designs": {
            "ix_designs_job_id_ipsae",
            "ix_designs_job_id_iptm",
            "ix_designs_job_id_plddt_overall",
            "ix_designs_job_id_pae_interaction",
            "ix_designs_job_id_ranking_score",
            "ix_designs_producer_model_passed_screen",
        },
        "design_metrics": {
            "ix_design_metrics_analysis_run_id",
            "ix_design_metrics_design_ns",
            "ix_design_metrics_ns_key_val",
        },
        "job_metrics": {
            "ix_job_metrics_analysis_run_id",
            "ix_job_metrics_job_ns",
            "ix_job_metrics_ns_key_val",
        },
        "ont_instrument_runs": {"uq_ont_run_external_registration_key"},
    }
    for tname, expected_idxs in required_portable_indexes.items():
        assert expected_idxs.issubset(set(t_orm[tname]["idxs"])), (
            f"ORM missing portable indexes on {tname}: {expected_idxs - set(t_orm[tname]['idxs'])}"
        )
        assert expected_idxs.issubset(set(t_mig[tname]["idxs"])), (
            f"migrate+init_db missing portable indexes on {tname}: {expected_idxs - set(t_mig[tname]['idxs'])}"
        )


@pytest.mark.asyncio
async def test_experiment_orm_vs_migrations_schema_parity(tmp_path: Path) -> None:
    orm_exp = tmp_path / "orm_exp.db"
    eng_orm = create_engine(f"sqlite:///{orm_exp}")
    ExperimentBase.metadata.create_all(bind=eng_orm)
    eng_orm.dispose()

    mig_exp = tmp_path / "mig_exp.db"
    experiment_migrations.run_all(mig_exp, verify_data=True)
    eng_mig = create_bms_async_engine(f"sqlite+aiosqlite:///{mig_exp}", register_sha256=False)
    try:
        await experiment_database.ensure_experiment_perf_indexes(eng_mig)
    finally:
        await eng_mig.dispose()

    te_orm, tr_orm = _introspect_sqlite(orm_exp)
    te_mig, tr_mig = _introspect_sqlite(mig_exp)
    assert tr_orm == [] and tr_mig == []

    app_tables_mig = set(te_mig) - {"experiment_schema_migrations"}
    assert set(te_orm) == app_tables_mig

    for tname in sorted(te_orm):
        assert set(te_orm[tname]["cols"]) == set(te_mig[tname]["cols"]), f"Experiment col drift on {tname}"
        orm_idxs = set(te_orm[tname]["idxs"])
        mig_idxs = set(te_mig[tname]["idxs"])
        if tname == "run_attempts":
            # SQLite-only json_extract partial perf index
            mig_idxs = mig_idxs - {"ix_perf_run_attempts_late_output"}
        assert orm_idxs == mig_idxs, f"Experiment index drift on {tname}: orm={orm_idxs}, mig={mig_idxs}"


# ---------------------------------------------------------------------------
# 2(c). PostgreSQL DDL compilation & dialect hygiene
# ---------------------------------------------------------------------------


def test_postgresql_ddl_compilation_all_core_metric_and_experiment_metadata(tmp_path: Path) -> None:
    pg = postgresql.dialect()
    sq = sqlite_dialect.dialect()

    expected_pg_partial_indexes = {
        "uq_md_replica_active": "active IS TRUE",
        "uq_ont_signal_manual_review_root": "predecessor_review_id IS NULL",
        "ux_project_job_cards_setup_context": "source_setup_context_id IS NOT NULL",
        "ix_jobs_awaiting_true": "awaiting_input IS TRUE",
        "ix_jobs_remote_state_active": "remote_state IN ('results_available', 'returning')",
        "ix_jobs_target_started_at": "execution_target_id IS NOT NULL",
        "ix_execution_targets_leased_nonnull": "leased_job_id IS NOT NULL",
        "ux_experiment_launch_context_attempt": "run_attempt_id IS NOT NULL",
        "ux_experiment_domain_parent_global_revision": "role = 'parent_global_revision'",
    }
    seen_pg_partials: dict[str, str] = {}
    lenient_dt_cols_checked = 0

    for label, meta, min_tables, min_indexes in (
        ("core+metric", Base.metadata, 60, 170),
        ("experiment", ExperimentBase.metadata, 28, 28),
    ):
        table_count = 0
        index_count = 0
        for tname, table in sorted(meta.tables.items()):
            table_ddl = str(CreateTable(table).compile(dialect=pg))
            table_count += 1
            low = table_ddl.lower()
            for forbidden in (
                "autoincrement",
                "json_extract",
                "json_valid",
                "sqlite_",
                "strftime",
                "include_supplementary = 0",
            ):
                assert forbidden not in low, f"SQLite-only token {forbidden!r} in PG DDL for {label}.{tname}"

            for col in table.columns:
                if isinstance(col.type, LenientSQLiteDateTime):
                    pg_type = str(col.type.compile(dialect=pg)).upper()
                    assert "TIMESTAMP" in pg_type, (
                        f"{tname}.{col.name} LenientSQLiteDateTime compiled to {pg_type!r} on PG"
                    )
                    lenient_dt_cols_checked += 1

            for idx in sorted(table.indexes, key=lambda i: i.name or ""):
                pg_iddl = str(CreateIndex(idx).compile(dialect=pg))
                sq_iddl = str(CreateIndex(idx).compile(dialect=sq))
                assert "CREATE " in pg_iddl and "CREATE " in sq_iddl
                assert "json_extract" not in pg_iddl.lower()
                index_count += 1
                if idx.dialect_options.get("sqlite", {}).get("where") is not None:
                    assert " WHERE " in pg_iddl.upper(), (
                        f"Partial index {tname}.{idx.name} lost WHERE clause on PostgreSQL: {pg_iddl}"
                    )
                    seen_pg_partials[idx.name] = pg_iddl

        assert table_count >= min_tables
        assert index_count >= min_indexes

    assert lenient_dt_cols_checked >= 20
    for idx_name, predicate in expected_pg_partial_indexes.items():
        assert idx_name in seen_pg_partials, f"Missing PG partial index {idx_name}"
        assert predicate in seen_pg_partials[idx_name], (
            f"PG partial index {idx_name} missing {predicate!r}: {seen_pg_partials[idx_name]}"
        )

    # Verify LenientSQLiteDateTime bind/result behavior across SQLite and PostgreSQL dialects
    dt_type = LenientSQLiteDateTime()
    sample_dt = datetime(2026, 12, 11, 1, 2, 3, tzinfo=timezone.utc)
    assert dt_type.process_bind_param(sample_dt, sq) == "2026-12-11 01:02:03+00:00"
    pg_bound_dt = dt_type.process_bind_param(sample_dt, pg)
    assert isinstance(pg_bound_dt, datetime) and pg_bound_dt.tzinfo is None
    pg_bound_str = dt_type.process_bind_param("2026-12-11T01:02:03Z", pg)
    assert pg_bound_str == datetime(2026, 12, 11, 1, 2, 3)

    # Verify OntSignalMappingProfile portable CHECK constraint (NOT include_supplementary) on SQLite
    profile_ddl_pg = str(CreateTable(OntSignalMappingProfile.__table__).compile(dialect=pg))
    assert "NOT include_supplementary" in profile_ddl_pg
    check_db = tmp_path / "check_bool.db"
    eng = create_engine(f"sqlite:///{check_db}")
    Base.metadata.create_all(bind=eng)
    eng.dispose()
    with sqlite3.connect(str(check_db)) as con:
        con.execute("PRAGMA foreign_keys = OFF")
        con.execute(
            "INSERT INTO ont_signal_mapping_profiles "
            "(id, name, molecule_type, basecall_model_id, kmer_length, signal_move_offset, "
            "parameter_source, calibration_artifact_id, primary_alignment_policy, minimum_mapq, "
            "include_supplementary, read_set_selection, approval_receipt, approved_at, created_at) "
            "VALUES ('p1','n','dna','m',5,0,'approved_calibration','c1','primary_only',0,0,'immutable_full_set','{}','2026-12-11','2026-12-11')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(
                "INSERT INTO ont_signal_mapping_profiles "
                "(id, name, molecule_type, basecall_model_id, kmer_length, signal_move_offset, "
                "parameter_source, calibration_artifact_id, primary_alignment_policy, minimum_mapq, "
                "include_supplementary, read_set_selection, approval_receipt, approved_at, created_at) "
                "VALUES ('p2','n','dna','m',5,1,'approved_calibration','c1','primary_only',0,1,'immutable_full_set','{}','2026-12-11','2026-12-11')"
            )


# ---------------------------------------------------------------------------
# 2(d). Full fresh-DB synthetic lifecycle under BMS_STRICT_ROW_BUDGET=1
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fresh_db_synthetic_lifecycle_under_strict_row_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "lifecycle_data"
    data_dir.mkdir()
    results_dir = data_dir / "bms_results"
    results_dir.mkdir(parents=True)
    core_db = data_dir / "biomodstack.db"
    exp_db = data_dir / "experiments.db"

    # 1. Boot completely empty BMS_DATA_DIR from scratch via real bootstrap & migrations
    env_boot = _isolated_env(tmp_path, data_dir, use_bms_data_dir_only=True)
    r_boot = subprocess.run(
        [
            sys.executable,
            "-c",
            "import asyncio, database, database_bootstrap, experiment_database, paths; "
            "database_bootstrap.migrate_database(str(paths.get_db_path())); "
            "asyncio.run(database.init_db()); "
            "asyncio.run(experiment_database.init_experiment_db())",
        ],
        cwd=API_ROOT,
        env=env_boot,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r_boot.returncode == 0, f"Fresh lifecycle boot failed: {r_boot.stderr}"
    assert core_db.is_file() and exp_db.is_file()

    # Activate strict row budget & point active process to fresh BMS_DATA_DIR
    for k in list(os.environ):
        if k.startswith("BMS_") or k == "DATABASE_URL":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_STRICT_ROW_BUDGET", "1")
    monkeypatch.setattr(job_submission, "get_results_dir", lambda: results_dir)
    monkeypatch.setattr(job_submission, "_raise_if_workflow_launches_disabled", lambda *_: None)
    monkeypatch.setattr("paths.get_allowed_roots", lambda: {"bms_results": results_dir, "data": data_dir})

    core_engine = create_bms_async_engine(f"sqlite+aiosqlite:///{core_db}", register_sha256=True)
    exp_engine = create_bms_async_engine(f"sqlite+aiosqlite:///{exp_db}", register_sha256=False, explicit_begin=True)
    CoreSession = async_sessionmaker(core_engine, class_=AsyncSession, expire_on_commit=False)
    ExpSession = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)
    install_row_size_guard(CoreSession, tables=HOT_ROW_BUDGET_TABLES)
    install_row_size_guard(ExpSession, tables=experiment_database.EXPERIMENT_ROW_BUDGET_TABLES)

    try:
        # 2. Create project in fresh experiments.db
        async with ExpSession() as exp_session:
            project_head = await experiment_services.create_project(
                exp_session,
                {
                    "schema": "bms.project.v1",
                    "name": "Fresh Lifecycle Smoke Project",
                    "description": "Clean-room E2E validation project",
                    "research_objective": "Verify fresh-install strict row budget lifecycle",
                    "status": "active",
                },
            )
            await exp_session.commit()
            assert project_head.aggregate_id

        # 3. Submit job with large (>300KB) inline MSA under BMS_STRICT_ROW_BUDGET=1
        app = FastAPI()
        app.include_router(jobs_router.router, prefix="/jobs")

        async def _override_core_session():
            async with CoreSession() as s:
                yield s

        app.dependency_overrides[get_session] = _override_core_session

        msa_seq = "ACDEFGHIKLMNPQRSTVWY" * 5
        large_msa = ">query\n" + msa_seq + "\n" + "".join(
            f">hit_{i:04d}\n{msa_seq}\n" for i in range(3200)
        )
        assert len(large_msa.encode("utf-8")) > 320_000

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/jobs",
                json={
                    "name": "fresh_large_msa_boltz2",
                    "model_id": "boltz2",
                    "mode": "predict",
                    "params": {
                        "sequence": "ACDEFGHIKLMNPQRSTVWY",
                        "boltz_use_msa": False,
                        "run_frustratometer": False,
                        "unpairedMsa": large_msa,
                    },
                },
                headers={"X-BMS-Skip-Launch-Context": "1"},
            )
            assert resp.status_code == 201, resp.text
            submitted_job_id = resp.json()["id"]

        async with CoreSession() as session:
            sub_job = await session.get(Job, submitted_job_id)
            assert sub_job is not None
            assert "unpairedMsa" not in (sub_job.params or {})
            msa_rel = sub_job.params["unpairedMsaPath"]
            assert msa_rel.startswith("blobs/sha256/")
            assert storage_blobs.load_blob_text(msa_rel, data_dir=data_dir) == large_msa

        # 4. Prepare synthetic Protenix, Boltz2, and RFAntibody outputs & ingest them
        ptx_dir = results_dir / "job-fresh-ptx"
        ptx_preds = ptx_dir / "pdb_files" / "predictions"
        _write_two_chain_cif(ptx_preds / "ptx_smoke_sample_0.cif", (94.0, 91.5, 86.0, 89.5))
        (ptx_preds / "ptx_smoke_summary_confidence_sample_0.json").write_text(
            json.dumps({
                "mean_plddt": 90.25,
                "ptm": 0.88,
                "iptm": 0.81,
                "ranking_score": 0.845,
                "chain_ids": ["A", "B"],
                "chain_pair_pae_min": [[0.9, 4.1], [4.5, 1.0]],
                "pdockq": 0.67,
                "pdockq2": 0.61,
                "lis": 0.54,
            }),
            encoding="utf-8",
        )

        b2_dir = results_dir / "job-fresh-b2"
        b2_preds = b2_dir / "pdb_files" / "predictions"
        _write_two_chain_pdb(b2_preds / "boltz_smoke_0.pdb", (92.0, 87.5, 83.0, 90.0))
        (b2_preds / "confidence_boltz_smoke_0.json").write_text(
            json.dumps({
                "complex_plddt": 0.881,
                "ptm": 0.86,
                "iptm": 0.79,
                "complex_ipae": 5.2,
                "confidence_score": 0.83,
                "ranking_score": 0.83,
                "pdockq": 0.63,
                "pdockq2": 0.58,
                "lis": 0.49,
                "ipsae": 0.71,
                "ipsae_min": 0.68,
            }),
            encoding="utf-8",
        )

        rfa_dir = results_dir / "job-fresh-rfa"
        _write_two_chain_pdb(rfa_dir / "pdb_files" / "rfa_smoke_0.pdb", (88.0, 89.0, 90.0, 91.0))
        rfa_csv = rfa_dir / "results" / "all_designs.csv"
        rfa_csv.parent.mkdir(parents=True, exist_ok=True)
        with rfa_csv.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=["description", "pr_plddt", "pr_pae_interaction", "pr_pae", "rfd_RoG", "ptm", "conf_score"],
            )
            writer.writeheader()
            writer.writerow({
                "description": "rfa_smoke_0",
                "pr_plddt": "89.5",
                "pr_pae_interaction": "6.15",
                "pr_pae": "7.2",
                "rfd_RoG": "15.4",
                "ptm": "0.82",
                "conf_score": "0.78",
            })

        async with CoreSession() as session:
            session.add_all([
                Job(
                    id="job-fresh-ptx", name="ptx_smoke", model_id="protenix", mode="complex",
                    status="completed", params={}, output_dir="bms_results/job-fresh-ptx",
                ),
                Job(
                    id="job-fresh-b2", name="b2_smoke", model_id="boltz2", mode="predict",
                    status="completed", params={}, output_dir="bms_results/job-fresh-b2",
                ),
                Job(
                    id="job-fresh-rfa", name="rfa_smoke", model_id="template_antibody_denovo", mode="design",
                    status="completed", params={}, output_dir="bms_results/job-fresh-rfa",
                ),
            ])
            await session.commit()

            assert await ingest_job_results("job-fresh-ptx", str(ptx_dir), session) == 1
            assert await ingest_job_results("job-fresh-b2", str(b2_dir), session) == 1
            assert await ingest_job_results("job-fresh-rfa", str(rfa_dir), session) == 1

        # 5. Record completed ipsae_interface AnalysisRun on Protenix design
        async with CoreSession() as session:
            ptx_design = (await session.execute(select(Design).where(Design.job_id == "job-fresh-ptx"))).scalar_one()
            b2_design = (await session.execute(select(Design).where(Design.job_id == "job-fresh-b2"))).scalar_one()
            rfa_design = (await session.execute(select(Design).where(Design.job_id == "job-fresh-rfa"))).scalar_one()

            # Also exercise blob-ref residue_plddt lazy hydration on RFAntibody design
            rfa_design.residue_plddt = storage_blobs.store_blob_json(
                [88.0, 89.0, 90.0, 91.0],
                data_dir=data_dir,
                summary={"length": 4},
            )

            ipsae_run = AnalysisRun(
                id="run-fresh-ipsae",
                subject_kind="design",
                subject_id=ptx_design.id,
                analysis_type="ipsae_interface",
                status="running",
                params_json={},
                params_hash="ph1",
                input_signature="sig1",
                code_version="v1",
                cache_key="ck1",
            )
            session.add(ipsae_run)
            await session.flush()
            await complete_analysis_run(
                session,
                ipsae_run,
                summary_record={"summary": {"ipsae": 0.77, "pair_count": 1}},
                result_payload={
                    "ipsae": 0.77,
                    "ipsae_binder_to_target": 0.72,
                    "ipsae_target_to_binder": 0.77,
                    "ipsae_d0chn": 0.70,
                    "ipsae_d0dom": 0.74,
                    "ipsae_chain_pair": "B-A",
                },
                commit=True,
            )

        # 6. Verify universal columns, design_metrics, job_metrics, lazy residue hydration
        async with CoreSession() as session:
            ptx_d = (await session.execute(select(Design).where(Design.job_id == "job-fresh-ptx"))).scalar_one()
            b2_d = (await session.execute(select(Design).where(Design.job_id == "job-fresh-b2"))).scalar_one()
            rfa_d = (await session.execute(select(Design).where(Design.job_id == "job-fresh-rfa"))).scalar_one()

            assert ptx_d.plddt_overall == pytest.approx(90.25)
            assert ptx_d.ptm == pytest.approx(0.88)
            assert ptx_d.iptm == pytest.approx(0.81)
            assert ptx_d.pae_interaction == pytest.approx(4.1)
            assert ptx_d.ranking_score == pytest.approx(0.845)
            assert ptx_d.pdockq == pytest.approx(0.67)
            assert ptx_d.pdockq2 == pytest.approx(0.61)
            assert ptx_d.lis == pytest.approx(0.54)
            assert ptx_d.ipsae == pytest.approx(0.77)
            assert ptx_d.ipsae_min == pytest.approx(0.72)
            assert ptx_d.residue_plddt is None
            assert heavy_arrays.load_residue_plddt(ptx_d) == [94.0, 91.5, 86.0, 89.5]
            res_resp = await designs_router.get_residue_metrics(ptx_d.id, session=session)
            assert res_resp.plddt == [94.0, 91.5, 86.0, 89.5]

            assert b2_d.iptm == pytest.approx(0.79)
            assert b2_d.pae_interaction == pytest.approx(5.2)
            assert b2_d.ipsae == pytest.approx(0.71)
            assert b2_d.ipsae_min == pytest.approx(0.68)
            assert heavy_arrays.load_residue_plddt(b2_d) == [92.0, 87.5, 83.0, 90.0]

            assert rfa_d.plddt_overall == pytest.approx(89.5)
            assert rfa_d.pae_interaction == pytest.approx(6.15)
            assert storage_blobs.is_blob_ref(rfa_d.residue_plddt)
            assert heavy_arrays.load_residue_plddt(rfa_d) == [88.0, 89.0, 90.0, 91.0]

            for d in (ptx_d, b2_d, rfa_d):
                assert not Path(d.pdb_path).is_absolute()

            dm = await query_design_metrics_grouped(session, [ptx_d.id, b2_d.id, rfa_d.id])
            assert dm[ptx_d.id]["protenix"]["ranking_score"] == pytest.approx(0.845)
            assert dm[ptx_d.id]["ipsae_interface"]["ipsae"] == pytest.approx(0.77)
            assert dm[ptx_d.id]["ipsae_interface"]["ipsae_min"] == pytest.approx(0.72)
            assert dm[b2_d.id]["boltz2"]["pdockq"] == pytest.approx(0.63)
            assert dm[rfa_d.id]["rfantibody"]["rfd_rog"] == pytest.approx(15.4)

            jm = await query_job_metrics_grouped(session, ["job-fresh-ptx", "job-fresh-b2", "job-fresh-rfa"])
            assert "protenix" in jm.get("job-fresh-ptx", {})
            assert "boltz2" in jm.get("job-fresh-b2", {})
            assert "template_antibody_denovo" in jm.get("job-fresh-rfa", {})
    finally:
        await core_engine.dispose()
        await exp_engine.dispose()

    # 7. Verify 100% of referenced blobs exist, decompress cleanly, and match SHA-256
    verified_blobs = _collect_and_verify_db_blobs([core_db, exp_db], data_dir)
    assert verified_blobs >= 2

    # 8. Verify bms db doctor exits 0 on populated fresh DB
    r_doc = subprocess.run(
        [sys.executable, str(API_ROOT / "cli_db.py"), "doctor", "--json"],
        cwd=API_ROOT,
        env=env_boot,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r_doc.returncode == 0, f"doctor failed on populated fresh DB: {r_doc.stderr}\n{r_doc.stdout}"
    doc = json.loads(r_doc.stdout)
    assert doc["ok"] is True
    assert doc["errors"] == []
    assert doc["indexes"]["missing_required_indexes"] == []
    for tname, info in doc["bloat"]["hot_tables"].items():
        assert info["error_count"] == 0, f"Row budget error in {tname}: {info}"
        assert info["warn_count"] == 0, f"Row budget warn in {tname}: {info}"


# ---------------------------------------------------------------------------
# 3. Backfill storage repair coverage for residual bloat & path columns
# ---------------------------------------------------------------------------


def test_backfill_storage_repair_closes_residual_bloat_and_path_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import backfill_storage_repair as backfill

    data_dir = tmp_path / "repair_data"
    data_dir.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    db_path = data_dir / "biomodstack.db"
    backup_path = tmp_path / "pre_repair.bak"

    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE jobs (
            id TEXT PRIMARY KEY,
            params TEXT,
            provenance TEXT,
            stage_outputs TEXT,
            output_dir TEXT
        );
        CREATE TABLE job_artifacts (
            id TEXT PRIMARY KEY,
            storage_path TEXT,
            provenance TEXT
        );
        CREATE TABLE designs (
            id TEXT PRIMARY KEY,
            job_id TEXT,
            pdb_path TEXT,
            aligned_error_path TEXT,
            frustration_csv_path TEXT,
            antifold_logits_path TEXT,
            provenance TEXT
        );
        CREATE TABLE molbio_ngs_receipts (
            id TEXT PRIMARY KEY,
            reference_snapshot_path TEXT
        );
        CREATE TABLE ngs_reference_set_manifests (
            id TEXT PRIMARY KEY,
            manifest_path TEXT
        );
        CREATE TABLE ont_signal_mapping_artifacts (
            id TEXT PRIMARY KEY,
            managed_relative_path TEXT
        );
        """
    )
    big_frust = {"entries": [{"id": i, "payload": "F" * 400} for i in range(120)]}
    big_pub = {"candidates": [{"id": i, "blob": "C" * 400} for i in range(120)]}
    big_stage = {"proteinbase_import": {"rows": [{"id": i, "seq": "A" * 400} for i in range(150)]}}
    big_nseq = [{"id": i, "sequence": "M" * 400} for i in range(120)]
    big_ppiflow = {"steps": [{"step": i, "coords": "X" * 400} for i in range(120)]}

    conn.execute(
        "INSERT INTO jobs VALUES (?, ?, ?, ?, ?)",
        (
            "j1",
            json.dumps({"_frustrampnn_child_v1": big_frust}),
            json.dumps({"core_protein_candidate_publication": big_pub}),
            json.dumps(big_stage),
            f"{data_dir}/bms_results/j1",
        ),
    )
    conn.execute(
        "INSERT INTO job_artifacts VALUES (?, ?, ?)",
        ("ja1", f"{data_dir}/bms_results/j1/a.json", json.dumps({"native_sequences": big_nseq})),
    )
    conn.execute(
        "INSERT INTO designs VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "d1",
            "j1",
            f"{data_dir}/bms_results/j1/d1.pdb",
            f"{data_dir}/bms_results/j1/pae.npz",
            "/mnt/BioModStack/bms_results/j1/frust.csv",
            f"{data_dir}/bms_results/j1/logits.pt",
            json.dumps({"ppiflow": big_ppiflow}),
        ),
    )
    conn.execute(
        "INSERT INTO molbio_ngs_receipts VALUES (?, ?)",
        ("r1", f"{data_dir}/inputs/molbio_ngs_receipts/r1/ref.fa"),
    )
    conn.execute(
        "INSERT INTO ngs_reference_set_manifests VALUES (?, ?)",
        ("m1", f"{data_dir}/inputs/ngs_reference_sets/m1/set.json"),
    )
    conn.execute(
        "INSERT INTO ont_signal_mapping_artifacts VALUES (?, ?)",
        ("o1", f"{data_dir}/bms_results/ont_signal_workbench/o1/reform.paf"),
    )
    conn.commit()
    conn.close()

    # Dry-run must work on a read-only file (mode=ro) without touching disk
    os.chmod(db_path, 0o444)
    try:
        dry = backfill.run_backfill(db_path=db_path, data_dir=data_dir, apply=False)
        assert dry["dry_run"] is True
        assert dry["stage_outputs_externalized"] == 1
        assert dry["rosters_externalized"] == 4
        assert dry["paths_relativized"] == 9
        assert dry["other_rows_updated"] == 3
        assert not (data_dir / "blobs").exists()
    finally:
        os.chmod(db_path, 0o600)

    # Apply with backup
    applied = backfill.run_backfill(db_path=db_path, data_dir=data_dir, apply=True, backup_path=backup_path)
    assert applied["dry_run"] is False
    assert applied["stage_outputs_externalized"] == 1
    assert applied["rosters_externalized"] == 4
    assert applied["paths_relativized"] == 9
    assert backup_path.is_file()

    # Verify every blob ref decompresses and matches original data + all paths are relative
    verified = _collect_and_verify_db_blobs([db_path], data_dir)
    assert verified == 5

    with sqlite3.connect(str(db_path)) as check:
        p_raw, pv_raw, so_raw, out_dir = check.execute("SELECT params, provenance, stage_outputs, output_dir FROM jobs WHERE id='j1'").fetchone()
        assert len(p_raw) < 4096 and len(pv_raw) < 4096 and len(so_raw) < 4096
        assert out_dir == "bms_results/j1"
        assert storage_blobs.hydrate_if_blob_ref(json.loads(p_raw)["_frustrampnn_child_v1"], data_dir=data_dir) == big_frust
        assert storage_blobs.hydrate_if_blob_ref(json.loads(pv_raw)["core_protein_candidate_publication"], data_dir=data_dir) == big_pub
        assert storage_blobs.hydrate_if_blob_ref(json.loads(so_raw)["proteinbase_import"], data_dir=data_dir) == big_stage["proteinbase_import"]

        ja_prov = json.loads(check.execute("SELECT provenance FROM job_artifacts WHERE id='ja1'").fetchone()[0])
        assert storage_blobs.hydrate_if_blob_ref(ja_prov["native_sequences"], data_dir=data_dir) == big_nseq

        aep, fcp, alp, dp_raw = check.execute("SELECT aligned_error_path, frustration_csv_path, antifold_logits_path, provenance FROM designs WHERE id='d1'").fetchone()
        assert aep == "bms_results/j1/pae.npz"
        assert fcp == "bms_results/j1/frust.csv"
        assert alp == "bms_results/j1/logits.pt"
        assert storage_blobs.hydrate_if_blob_ref(json.loads(dp_raw)["ppiflow"], data_dir=data_dir) == big_ppiflow

        assert check.execute("SELECT reference_snapshot_path FROM molbio_ngs_receipts WHERE id='r1'").fetchone()[0] == "inputs/molbio_ngs_receipts/r1/ref.fa"
        assert check.execute("SELECT manifest_path FROM ngs_reference_set_manifests WHERE id='m1'").fetchone()[0] == "inputs/ngs_reference_sets/m1/set.json"
        assert check.execute("SELECT managed_relative_path FROM ont_signal_mapping_artifacts WHERE id='o1'").fetchone()[0] == "bms_results/ont_signal_workbench/o1/reform.paf"
