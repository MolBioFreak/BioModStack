#!/usr/bin/env python3
"""BioModStack database administration CLI (bms db init|doctor|backup|gc-blobs)."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any

_API_ROOT = Path(__file__).resolve().parent
_REPO_ROOT = _API_ROOT.parent.parent
for _path in (str(_REPO_ROOT), str(_API_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from sqlalchemy.engine.url import make_url  # noqa: E402

from db_dialect import (  # noqa: E402
    HOT_ROW_BUDGET_TABLES,
    ROW_SIZE_ERROR_BYTES,
    ROW_SIZE_WARN_BYTES,
    apply_sqlite_pragmas,
    create_bms_async_engine,
    dialect_name_from_url,
    is_sqlite_url,
    redact_database_url,
    resolve_database_url,
    sqlite_path_from_url,
)
from paths import get_data_root, get_db_path, get_experiment_db_path  # noqa: E402
from services.storage_blobs import (  # noqa: E402
    CORE_DB_BLOB_SCAN_COLUMNS,
    EXPERIMENTS_DB_BLOB_SCAN_COLUMNS,
    collect_sqlite_referenced_blob_digests,
    expand_transitive_blob_references,
)

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_STORAGE_BLOB_FILENAME_RE = re.compile(r"^([0-9a-fA-F]{64})\.([a-z0-9][a-z0-9._-]{0,31})\.gz$")
_HOST_PATH_PREFIX_RE = re.compile(
    r"^(?:/home/[^/]+|/Users/[^/]+|/root(?:/|$)|/mnt/[^/]+|/Volumes/[^/]+)"
)
_SCI_PARQUET_PATH_RE = re.compile(
    r"(?:scientific_artifacts/|(?<![A-Za-z0-9_.-])(?=(?:by-id/)))([A-Za-z0-9_./-]+[.][p]arquet)",
)
_ANALYSIS_RUN_SCI_PREFIXES: dict[str, str] = {
    "cohort_structural_compare_v1": "by-id/cohort-",
    "structural_surface_v1": "by-id/surface-",
    "structural_cross_analysis_v1": "by-id/cross-",
}
_MAX_ANALYSIS_CACHE_JSON_BYTES = 32 * 1024 * 1024


def _extract_sci_artifact_relpaths(text: Any) -> set[str]:
    if not text:
        return set()
    normalized = str(text).replace(chr(92), "/")
    found: set[str] = set()
    for match in _SCI_PARQUET_PATH_RE.findall(normalized):
        rel = match.lstrip("/")
        if rel.startswith("scientific_artifacts/"):
            rel = rel[len("scientific_artifacts/"):]
        if rel:
            found.add(rel)
    return found

_REQUIRED_DESIGN_INDEXES = (
    "ix_designs_job_id_ipsae",
    "ix_designs_job_id_iptm",
    "ix_designs_job_id_plddt_overall",
    "ix_designs_job_id_pae_interaction",
    "ix_designs_job_id_ranking_score",
    "ix_designs_producer_model_passed_screen",
)

_REQUIRED_HOTPATH_INDEXES = (
    "ix_jobs_queue_sched",
    "ix_jobs_status_awaiting",
    "ix_jobs_model_status",
    "ix_execution_targets_active",
    "ix_analysis_runs_dispatch",
)

_PATH_AUDIT_COLUMNS: dict[str, tuple[str, ...]] = {
    "jobs": ("output_dir", "source_selection_manifest_path"),
    "designs": ("pdb_path", "json_path", "source_pdb_path", "aligned_error_path", "antifold_logits_path"),
    "job_artifacts": ("storage_path",),
    "input_files": ("filepath", "file_path", "storage_path"),
}


def _env_data_dir() -> Path | None:
    for key in ("BMS_DATA_DIR", "BMS_DATA_ROOT", "BMS_DATA"):
        val = os.environ.get(key, "").strip()
        if val:
            return Path(val).expanduser().resolve()
    return None


def _resolve_target_url(
    *,
    db_url: str | None = None,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    async_driver: bool = True,
) -> str:
    """Resolve target database URL with strict precedence:

    Explicit CLI/caller args (--db-url > --db-path > --data-dir) ALWAYS win
    over environment variables (BMS_DATABASE_URL/DATABASE_URL > BMS_DB_PATH >
    BMS_DATA_DIR/BMS_DATA_ROOT/BMS_DATA), which in turn ALWAYS win over
    install_profile.json and default paths.
    """
    scheme = "sqlite+aiosqlite" if async_driver else "sqlite"
    if db_url is not None and str(db_url).strip():
        return resolve_database_url(str(db_url).strip(), async_driver=async_driver)
    if db_path is not None:
        resolved = Path(db_path).expanduser().resolve()
        return f"{scheme}:///{resolved}"
    if data_dir is not None:
        resolved = Path(data_dir).expanduser().resolve() / "biomodstack.db"
        return f"{scheme}:///{resolved}"

    env_db_url = (
        os.environ.get("BMS_DATABASE_URL", "").strip()
        or os.environ.get("DATABASE_URL", "").strip()
    )
    if env_db_url:
        return resolve_database_url(env_db_url, async_driver=async_driver)
    env_db_path = os.environ.get("BMS_DB_PATH", "").strip()
    if env_db_path:
        resolved = Path(env_db_path).expanduser().resolve()
        return f"{scheme}:///{resolved}"
    env_data = _env_data_dir()
    if env_data is not None:
        return f"{scheme}:///{env_data / 'biomodstack.db'}"
    return resolve_database_url(None, async_driver=async_driver)


def _resolve_effective_data_root(
    *,
    db_path: Path | None = None,
    data_dir: str | Path | None = None,
) -> Path:
    if data_dir is not None:
        return Path(data_dir).expanduser().resolve()
    if db_path is not None:
        return Path(db_path).expanduser().resolve().parent
    env_data = _env_data_dir()
    if env_data is not None:
        return env_data
    return get_data_root().resolve()


def _resolve_experiment_db_path(
    *,
    db_path: Path | None = None,
    data_dir: str | Path | None = None,
    explicit_db_override: bool = False,
) -> Path:
    if data_dir is not None:
        return Path(data_dir).expanduser().resolve() / "experiments.db"
    if explicit_db_override and db_path is not None:
        return Path(db_path).expanduser().resolve().parent / "experiments.db"
    configured = os.environ.get("BMS_EXPERIMENT_DB_PATH", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if db_path is not None:
        return Path(db_path).expanduser().resolve().parent / "experiments.db"
    env_data = _env_data_dir()
    if env_data is not None:
        return env_data / "experiments.db"
    return get_experiment_db_path().expanduser().resolve()


def _alembic_status() -> dict[str, Any]:
    return {
        "available": importlib.util.find_spec("alembic") is not None,
        "ini_exists": (_API_ROOT / "alembic.ini").is_file(),
        "env_exists": (_API_ROOT / "alembic_env" / "env.py").is_file(),
        "baseline_exists": (_API_ROOT / "alembic_env" / "versions" / "0001_baseline.py").is_file(),
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


async def _init_schema_async(url: str) -> int:
    from sqlalchemy import text
    from database import (
        Base,
        _ensure_design_universal_metric_indexes,
        _ensure_remote_hotpath_indexes,
        ensure_project_job_cards_tables,
    )

    eng = create_bms_async_engine(url, register_sha256=True)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await ensure_project_job_cards_tables(conn)
            await _ensure_design_universal_metric_indexes(conn)
            if eng.dialect.name == "sqlite":
                await _ensure_remote_hotpath_indexes(conn)
        if eng.dialect.name == "sqlite":
            async with eng.connect() as conn:
                row = (await conn.execute(text(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ))).scalar_one()
                return int(row)
        return len(Base.metadata.tables)
    finally:
        await eng.dispose()


def init_database(
    *,
    db_url: str | None = None,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    include_experiments: bool = True,
) -> dict[str, Any]:
    """Initialize and migrate the BioModStack database cleanly."""
    url = _resolve_target_url(db_url=db_url, db_path=db_path, data_dir=data_dir, async_driver=True)
    dialect = dialect_name_from_url(url)
    alembic_info = _alembic_status()

    if dialect == "sqlite":
        resolved_path = sqlite_path_from_url(url)
        if resolved_path is None:
            raise ValueError("bms db init requires a file-backed SQLite path")
        resolved_path.parent.mkdir(parents=True, exist_ok=True)
        used_bootstrap = False
        if resolved_path == get_db_path().expanduser().resolve():
            try:
                from database_bootstrap import migrate_database
                migrate_database(str(resolved_path))
                used_bootstrap = True
            except ValueError:
                used_bootstrap = False
        tables_count = asyncio.run(_init_schema_async(url))
        conn = sqlite3.connect(str(resolved_path), timeout=30)
        try:
            apply_sqlite_pragmas(conn, register_sha256=True)
            journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            synchronous = int(conn.execute("PRAGMA synchronous").fetchone()[0])
            foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            mig_count = 0
            has_mig_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone()
            if has_mig_tbl:
                mig_count = int(conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0])
        finally:
            conn.close()

        experiments_initialized = False
        if include_experiments:
            try:
                from experiment_migrations import run_all as run_experiment_migrations
                exp_path = _resolve_experiment_db_path(
                    db_path=resolved_path,
                    data_dir=data_dir,
                    explicit_db_override=bool(db_path is not None or db_url is not None),
                )
                run_experiment_migrations(exp_path, verify_data=False)
                experiments_initialized = True
            except Exception:
                experiments_initialized = False

        return {
            "ok": True,
            "dialect": "sqlite",
            "target": str(resolved_path),
            "used_bootstrap": used_bootstrap,
            "tables_count": tables_count,
            "migrations_applied": mig_count,
            "journal_mode": journal_mode,
            "synchronous": synchronous,
            "foreign_keys": foreign_keys,
            "experiments_initialized": experiments_initialized,
            "alembic": alembic_info,
        }

    # PostgreSQL initialization
    sync_url = _resolve_target_url(db_url=db_url, db_path=db_path, data_dir=data_dir, async_driver=False)
    if alembic_info["available"] and alembic_info["ini_exists"]:
        from alembic import command as alembic_command
        from alembic.config import Config as AlembicConfig
        cfg = AlembicConfig(str(_API_ROOT / "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", sync_url)
        alembic_command.upgrade(cfg, "head")
        method = "alembic"
        tables_count = 0
    else:
        tables_count = asyncio.run(_init_schema_async(url))
        method = "sqlalchemy_create_all"

    return {
        "ok": True,
        "dialect": dialect,
        "target": redact_database_url(url),
        "method": method,
        "tables_count": tables_count,
        "alembic": alembic_info,
    }


def _sqlite_row_bloat_for_table(
    conn: sqlite3.Connection,
    table: str,
    *,
    warn_bytes: int,
    error_bytes: int,
) -> dict[str, Any]:
    cols_info = conn.execute(f"PRAGMA table_info('{table}')").fetchall()
    if not cols_info:
        return {"present": False}
    col_names = [str(row[1]) for row in cols_info]
    pk_cols = [str(row[1]) for row in cols_info if int(row[5] or 0) > 0]
    pk_expr = f'"{pk_cols[0]}"' if pk_cols else "rowid"
    size_expr = " + ".join(f'COALESCE(LENGTH(CAST("{c}" AS BLOB)), 0)' for c in col_names)
    q = chr(34)
    summary = conn.execute(
        f"SELECT COUNT(*), COALESCE(MAX(sz), 0), "
        f"SUM(CASE WHEN sz > ? THEN 1 ELSE 0 END), "
        f"SUM(CASE WHEN sz > ? THEN 1 ELSE 0 END) "
        f"FROM (SELECT ({size_expr}) AS sz FROM {q}{table}{q})",
        (warn_bytes, error_bytes),
    ).fetchone()
    rows_checked = int(summary[0] or 0)
    max_row_bytes = int(summary[1] or 0)
    warn_count = int(summary[2] or 0)
    error_count = int(summary[3] or 0)
    top_offenders: list[dict[str, Any]] = []
    if warn_count > 0:
        offenders = conn.execute(
            f"SELECT {pk_expr}, ({size_expr}) AS sz FROM {q}{table}{q} "
            f"WHERE ({size_expr}) > ? ORDER BY sz DESC LIMIT 5",
            (warn_bytes,),
        ).fetchall()
        top_offenders = [{"pk": row[0], "bytes": int(row[1])} for row in offenders]
    return {
        "present": True,
        "rows_checked": rows_checked,
        "max_row_bytes": max_row_bytes,
        "warn_count": warn_count,
        "error_count": error_count,
        "top_offenders": top_offenders,
    }


def _audit_sqlite_path_portability(conn: sqlite3.Connection, tables: set[str], data_root: Path) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    total_checked = 0
    non_portable_count = 0
    data_root_str = str(data_root.resolve())
    q = chr(34)
    bs = chr(92)

    for table, candidate_cols in _PATH_AUDIT_COLUMNS.items():
        if table not in tables:
            continue
        existing_cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info('{table}')").fetchall()}
        for col in candidate_cols:
            if col not in existing_cols:
                continue
            rows = conn.execute(
                f"SELECT {q}{col}{q} FROM {q}{table}{q} WHERE {q}{col}{q} IS NOT NULL AND length({q}{col}{q}) > 0"
            ).fetchall()
            col_bad = 0
            prefixes: set[str] = set()
            for (val,) in rows:
                total_checked += 1
                text_val = str(val).strip()
                if not text_val:
                    continue
                is_win_abs = len(text_val) >= 3 and text_val[0].isalpha() and text_val[1] == ":" and text_val[2] in ("/", bs)
                match = bool(_HOST_PATH_PREFIX_RE.match(text_val)) or is_win_abs
                is_abs = text_val.startswith("/") or is_win_abs
                if match or (is_abs and not text_val.startswith(data_root_str)):
                    col_bad += 1
                    non_portable_count += 1
                    if len(prefixes) < 5:
                        parts = [p for p in text_val.replace(bs, "/").split("/") if p]
                        prefix = "/" + "/".join(parts[:2]) if parts else text_val[:24]
                        prefixes.add(prefix)
            if col_bad > 0:
                findings.append({
                    "table": table,
                    "column": col,
                    "count": col_bad,
                    "sample_prefixes": sorted(prefixes),
                })

    return {
        "total_checked": total_checked,
        "non_portable_count": non_portable_count,
        "findings": findings,
    }


def doctor_database(
    *,
    db_url: str | None = None,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    warn_row_bytes: int = ROW_SIZE_WARN_BYTES,
    error_row_bytes: int = ROW_SIZE_ERROR_BYTES,
) -> dict[str, Any]:
    """Run a comprehensive DB health, WAL, bloat, trigger, index, and path-portability audit."""
    url = _resolve_target_url(db_url=db_url, db_path=db_path, data_dir=data_dir, async_driver=False)
    dialect = dialect_name_from_url(url)
    alembic_info = _alembic_status()
    warnings: list[str] = []
    errors: list[str] = []

    if dialect != "sqlite":
        return _doctor_postgresql(url, warnings=warnings, errors=errors, alembic_info=alembic_info)

    resolved = sqlite_path_from_url(url)
    if resolved is None or not resolved.is_file():
        errors.append(f"SQLite database file not found: {resolved}")
        return {
            "ok": False,
            "dialect": "sqlite",
            "target": str(resolved),
            "warnings": warnings,
            "errors": errors,
            "alembic": alembic_info,
        }

    data_root = _resolve_effective_data_root(db_path=resolved, data_dir=data_dir)
    wal_path = resolved.with_name(f"{resolved.name}-wal")
    shm_path = resolved.with_name(f"{resolved.name}-shm")
    db_bytes = resolved.stat().st_size
    wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
    shm_bytes = shm_path.stat().st_size if shm_path.exists() else 0
    q = chr(34)

    conn = sqlite3.connect(str(resolved), timeout=30)
    try:
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
        freelist_count = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        freelist_ratio = (freelist_count / page_count) if page_count > 0 else 0.0

        pragmas = {
            "journal_mode": journal_mode,
            "synchronous": int(conn.execute("PRAGMA synchronous").fetchone()[0]),
            "foreign_keys": int(conn.execute("PRAGMA foreign_keys").fetchone()[0]),
            "busy_timeout": int(conn.execute("PRAGMA busy_timeout").fetchone()[0]),
            "journal_size_limit": int(conn.execute("PRAGMA journal_size_limit").fetchone()[0]),
            "cache_size": int(conn.execute("PRAGMA cache_size").fetchone()[0]),
            "temp_store": int(conn.execute("PRAGMA temp_store").fetchone()[0]),
            "mmap_size": int(conn.execute("PRAGMA mmap_size").fetchone()[0]),
        }

        if journal_mode != "wal":
            warnings.append(f"journal_mode is {journal_mode!r}, expected 'wal'")
        if wal_bytes > 64 * 1024 * 1024:
            warnings.append(f"WAL file exceeds 64 MiB ({wal_bytes} bytes); run checkpoint")
        if freelist_ratio > 0.25 and freelist_count > 100:
            warnings.append(
                f"High SQLite freelist bloat: {freelist_count}/{page_count} pages ({freelist_ratio:.1%})"
            )

        quick_rows = [str(r[0]) for r in conn.execute("PRAGMA quick_check").fetchall()]
        if quick_rows != ["ok"]:
            errors.append(f"PRAGMA quick_check failed: {quick_rows[:5]}")
        fk_violations = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        if fk_violations > 0:
            errors.append(f"PRAGMA foreign_key_check found {fk_violations} violation(s)")

        table_names = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        table_set = set(table_names)

        dbstat_sizes: dict[str, int] = {}
        try:
            for name, total_pgsize in conn.execute(
                "SELECT name, SUM(pgsize) FROM dbstat GROUP BY name"
            ).fetchall():
                dbstat_sizes[str(name)] = int(total_pgsize or 0)
        except sqlite3.OperationalError:
            dbstat_sizes = {}

        tables_report: list[dict[str, Any]] = []
        for tname in table_names:
            row_count = int(conn.execute(f"SELECT COUNT(*) FROM {q}{tname}{q}").fetchone()[0])
            tables_report.append({
                "name": tname,
                "row_count": row_count,
                "bytes": dbstat_sizes.get(tname),
            })

        bloat_tables: dict[str, Any] = {}
        for hot_table in sorted(HOT_ROW_BUDGET_TABLES):
            if hot_table in table_set:
                t_bloat = _sqlite_row_bloat_for_table(
                    conn,
                    hot_table,
                    warn_bytes=warn_row_bytes,
                    error_bytes=error_row_bytes,
                )
                bloat_tables[hot_table] = t_bloat
                if t_bloat.get("error_count", 0) > 0:
                    warnings.append(
                        f"Table {hot_table} has {t_bloat['error_count']} row(s) > {error_row_bytes}B "
                        f"(max={t_bloat['max_row_bytes']}B)"
                    )
                elif t_bloat.get("warn_count", 0) > 0:
                    warnings.append(
                        f"Table {hot_table} has {t_bloat['warn_count']} row(s) > {warn_row_bytes}B "
                        f"(max={t_bloat['max_row_bytes']}B)"
                    )

        exp_db = _resolve_experiment_db_path(
            db_path=resolved,
            data_dir=data_dir,
            explicit_db_override=bool(db_path is not None or db_url is not None),
        )
        if "audit_events" not in bloat_tables and exp_db.is_file():
            try:
                exp_conn = sqlite3.connect(str(exp_db), timeout=10)
                try:
                    exp_tables = {
                        str(r[0])
                        for r in exp_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    }
                    if "audit_events" in exp_tables:
                        bloat_tables["audit_events"] = _sqlite_row_bloat_for_table(
                            exp_conn,
                            "audit_events",
                            warn_bytes=warn_row_bytes,
                            error_bytes=error_row_bytes,
                        )
                finally:
                    exp_conn.close()
            except Exception:
                pass

        trigger_rows = conn.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type='trigger' ORDER BY name"
        ).fetchall()
        trigger_names = [str(r[0]) for r in trigger_rows]
        orphaned_triggers = [str(r[0]) for r in trigger_rows if str(r[1]) not in table_set]
        if orphaned_triggers:
            errors.append(f"Orphaned triggers referencing missing tables: {orphaned_triggers}")

        index_names = [
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        index_set = set(index_names)
        missing_required: list[str] = []
        if "designs" in table_set:
            for idx in _REQUIRED_DESIGN_INDEXES:
                if idx not in index_set:
                    missing_required.append(idx)
        if "jobs" in table_set:
            for idx in _REQUIRED_HOTPATH_INDEXES:
                if idx not in index_set:
                    missing_required.append(idx)
        if missing_required:
            warnings.append(f"Missing recommended indexes: {', '.join(missing_required)}")

        stat1_exists = bool(
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_stat1'").fetchone()
        )
        stat1_rows = int(conn.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0]) if stat1_exists else 0
        if not stat1_exists or stat1_rows == 0:
            warnings.append("sqlite_stat1 is empty or absent; run PRAGMA analysis_limit=400; ANALYZE")

        path_audit = _audit_sqlite_path_portability(conn, table_set, data_root)
        if path_audit["non_portable_count"] > 0:
            warnings.append(
                f"Found {path_audit['non_portable_count']} non-portable host path value(s) across "
                f"{len(path_audit['findings'])} column(s)"
            )
    finally:
        conn.close()

    return {
        "ok": len(errors) == 0,
        "dialect": "sqlite",
        "target": str(resolved),
        "size": {
            "db_bytes": db_bytes,
            "wal_bytes": wal_bytes,
            "shm_bytes": shm_bytes,
            "total_bytes": db_bytes + wal_bytes + shm_bytes,
            "page_size": page_size,
            "page_count": page_count,
            "freelist_count": freelist_count,
            "freelist_ratio": round(freelist_ratio, 4),
        },
        "pragmas": pragmas,
        "integrity": {
            "quick_check": quick_rows[0] if len(quick_rows) == 1 else quick_rows,
            "foreign_key_violations": fk_violations,
        },
        "tables": tables_report,
        "bloat": {
            "warn_threshold_bytes": warn_row_bytes,
            "error_threshold_bytes": error_row_bytes,
            "hot_tables": bloat_tables,
        },
        "triggers": {
            "count": len(trigger_names),
            "names": trigger_names,
            "invalid_or_orphaned": orphaned_triggers,
        },
        "indexes": {
            "count": len(index_names),
            "sqlite_stat1_present": stat1_exists,
            "sqlite_stat1_rows": stat1_rows,
            "missing_required_indexes": missing_required,
            "names": index_names,
        },
        "path_portability": path_audit,
        "alembic": alembic_info,
        "warnings": warnings,
        "errors": errors,
    }


def _doctor_postgresql(
    url: str,
    *,
    warnings: list[str],
    errors: list[str],
    alembic_info: dict[str, Any],
) -> dict[str, Any]:
    try:
        import psycopg
    except ModuleNotFoundError:
        errors.append("PostgreSQL driver 'psycopg' is not installed (install biomodstack-api[postgres])")
        return {
            "ok": False,
            "dialect": "postgresql",
            "target": redact_database_url(url),
            "alembic": alembic_info,
            "warnings": warnings,
            "errors": errors,
        }

    pg_url = url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(pg_url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_database_size(current_database())")
            db_bytes = int(cur.fetchone()[0] or 0)
            cur.execute(
                "SELECT relname, n_live_tup, pg_total_relation_size(relid) "
                "FROM pg_stat_user_tables ORDER BY relname"
            )
            tables_report = [
                {"name": str(r[0]), "row_count": int(r[1] or 0), "bytes": int(r[2] or 0)}
                for r in cur.fetchall()
            ]
            cur.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'public' ORDER BY indexname")
            index_names = [str(r[0]) for r in cur.fetchall()]
            cur.execute("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal ORDER BY tgname")
            trigger_names = [str(r[0]) for r in cur.fetchall()]

    return {
        "ok": len(errors) == 0,
        "dialect": "postgresql",
        "target": redact_database_url(url),
        "size": {"db_bytes": db_bytes, "total_bytes": db_bytes},
        "tables": tables_report,
        "triggers": {"count": len(trigger_names), "names": trigger_names, "invalid_or_orphaned": []},
        "indexes": {"count": len(index_names), "names": index_names, "missing_required_indexes": []},
        "alembic": alembic_info,
        "warnings": warnings,
        "errors": errors,
    }


def backup_database(
    *,
    db_url: str | None = None,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    output_path: str | Path | None = None,
    verify: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create an online backup using SQLite backup API or pg_dump."""
    started = time.perf_counter()
    url = _resolve_target_url(db_url=db_url, db_path=db_path, data_dir=data_dir, async_driver=False)
    dialect = dialect_name_from_url(url)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    if dialect == "sqlite":
        source = sqlite_path_from_url(url)
        if source is None or not source.is_file():
            raise FileNotFoundError(f"SQLite source database not found: {source}")
        if output_path is None:
            dest = _resolve_effective_data_root(db_path=source, data_dir=data_dir) / "backups" / f"{source.stem}-{stamp}.db"
        else:
            candidate = Path(output_path).expanduser().resolve()
            dest = (candidate / f"{source.stem}-{stamp}.db") if candidate.is_dir() else candidate
        if dest.exists() and not overwrite:
            raise FileExistsError(f"Backup destination already exists: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)

        fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            src_conn = sqlite3.connect(str(source), timeout=30.0)
            dst_conn = sqlite3.connect(str(tmp_path), timeout=30.0)
            try:
                src_conn.execute("PRAGMA busy_timeout=30000")
                src_conn.backup(dst_conn, pages=256)
                dst_conn.commit()
            finally:
                dst_conn.close()
                src_conn.close()

            integrity_check = "skipped"
            fk_violations = 0
            if verify:
                vconn = sqlite3.connect(str(tmp_path), timeout=30.0)
                try:
                    rows = [str(r[0]) for r in vconn.execute("PRAGMA integrity_check").fetchall()]
                    if rows != ["ok"]:
                        raise RuntimeError(f"SQLite backup failed integrity_check: {rows[:5]}")
                    integrity_check = rows[0]
                    fk_violations = len(vconn.execute("PRAGMA foreign_key_check").fetchall())
                finally:
                    vconn.close()

            os.chmod(tmp_path, 0o600)
            sha256 = _sha256_file(tmp_path)
            size_bytes = tmp_path.stat().st_size
            if overwrite:
                os.replace(tmp_path, dest)
            else:
                os.link(tmp_path, dest)
                tmp_path.unlink()
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

        return {
            "ok": True,
            "dialect": "sqlite",
            "method": "sqlite_online_backup",
            "source": str(source),
            "destination": str(dest),
            "size_bytes": size_bytes,
            "sha256": sha256,
            "integrity_check": integrity_check,
            "foreign_key_violations": fk_violations,
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
        }

    # PostgreSQL backup via pg_dump
    pg_dump = shutil.which("pg_dump")
    if not pg_dump:
        raise RuntimeError("pg_dump executable not found in PATH; install postgresql client tools")
    parsed = make_url(url)
    if output_path is None:
        dest = _resolve_effective_data_root(data_dir=data_dir) / "backups" / f"biomodstack-{stamp}.pgdump"
    else:
        candidate = Path(output_path).expanduser().resolve()
        dest = (candidate / f"biomodstack-{stamp}.pgdump") if candidate.is_dir() else candidate
    if dest.exists() and not overwrite:
        raise FileExistsError(f"Backup destination already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    env = os.environ.copy()
    if parsed.password:
        env["PGPASSWORD"] = str(parsed.password)
    clean_url = parsed.set(drivername="postgresql", password=None).render_as_string(hide_password=False)
    try:
        proc = subprocess.run(
            [pg_dump, "--format=custom", "--no-owner", "--no-privileges", "--file", str(tmp_path), clean_url],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"pg_dump failed (exit {proc.returncode}): {proc.stderr.strip()}")
        os.chmod(tmp_path, 0o600)
        sha256 = _sha256_file(tmp_path)
        size_bytes = tmp_path.stat().st_size
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        "ok": True,
        "dialect": "postgresql",
        "method": "pg_dump",
        "source": redact_database_url(url),
        "destination": str(dest),
        "size_bytes": size_bytes,
        "sha256": sha256,
        "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
    }


def _collect_core_referenced_blobs(conn: sqlite3.Connection) -> tuple[set[str], set[str], set[str]]:
    combined_catalog: dict[str, tuple[str, ...]] = dict(CORE_DB_BLOB_SCAN_COLUMNS)
    for tbl, cols in EXPERIMENTS_DB_BLOB_SCAN_COLUMNS.items():
        if tbl in combined_catalog:
            combined_catalog[tbl] = tuple(dict.fromkeys((*combined_catalog[tbl], *cols)))
        else:
            combined_catalog[tbl] = cols
    digests = collect_sqlite_referenced_blob_digests(
        conn,
        combined_catalog,
        include_dynamic_fallback=True,
    )
    sci_relpaths: set[str] = set()
    sci_dir_prefixes: set[str] = set()
    tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "scientific_artifact_receipts" in tables:
        for (rel,) in conn.execute("SELECT relative_path FROM scientific_artifact_receipts WHERE relative_path IS NOT NULL"):
            sci_relpaths.add(str(rel).replace(chr(92), "/").lstrip("/"))
    extra_sci_scans = (
        ("analysis_runs", ("summary_json", "result_inline_json", "artifact_manifest")),
        ("jobs", ("provenance",)),
        ("job_artifacts", ("storage_path",)),
    )
    for tbl, cols in extra_sci_scans:
        if tbl not in tables:
            continue
        existing = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        for col in cols:
            if col not in existing:
                continue
            sql = f"SELECT {col} FROM {tbl} WHERE {col} IS NOT NULL AND ({col} LIKE ? OR {col} LIKE ?)"
            for (val,) in conn.execute(sql, ("%scientific_artifacts%", "%by-id/%")):
                sci_relpaths.update(_extract_sci_artifact_relpaths(val))
    if "analysis_runs" in tables:
        ar_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(analysis_runs)").fetchall()}
        if {"analysis_type", "cache_key"}.issubset(ar_cols):
            placeholders = ", ".join("?" for _ in _ANALYSIS_RUN_SCI_PREFIXES)
            for atype, ck in conn.execute(
                f"SELECT analysis_type, cache_key FROM analysis_runs WHERE analysis_type IN ({placeholders}) AND cache_key IS NOT NULL",
                tuple(_ANALYSIS_RUN_SCI_PREFIXES.keys()),
            ):
                pref = _ANALYSIS_RUN_SCI_PREFIXES.get(str(atype))
                if pref and str(ck).strip():
                    sci_dir_prefixes.add(f"{pref}{str(ck).strip()}/")
    return digests, sci_relpaths, sci_dir_prefixes


def _collect_experiment_referenced_blobs(exp_db: Path) -> set[str]:
    if exp_db.is_symlink() and not exp_db.exists():
        raise FileNotFoundError(f"Broken experiments database symlink: {exp_db}")
    if not exp_db.exists():
        return set()
    if not exp_db.is_file():
        raise OSError(f"Experiments database path is not a regular file: {exp_db}")
    conn = sqlite3.connect(str(exp_db), timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        return collect_sqlite_referenced_blob_digests(
            conn,
            EXPERIMENTS_DB_BLOB_SCAN_COLUMNS,
            include_dynamic_fallback=True,
        )
    finally:
        conn.close()


def gc_blobs(
    *,
    db_url: str | None = None,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    apply: bool = False,
    min_age_seconds: int = 3600,
) -> dict[str, Any]:
    """Identify (and with apply=True, delete) unreferenced content-addressed blobs."""
    url = _resolve_target_url(db_url=db_url, db_path=db_path, data_dir=data_dir, async_driver=False)
    if not is_sqlite_url(url):
        raise NotImplementedError("bms db gc-blobs currently supports SQLite-backed blob stores")
    resolved = sqlite_path_from_url(url)
    if resolved is None or not resolved.is_file():
        raise FileNotFoundError(f"SQLite database not found: {resolved}")

    data_root = _resolve_effective_data_root(db_path=resolved, data_dir=data_dir)
    conn = sqlite3.connect(str(resolved), timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        core_digests, sci_relpaths, sci_dir_prefixes = _collect_core_referenced_blobs(conn)
    finally:
        conn.close()
    exp_db = _resolve_experiment_db_path(
        db_path=resolved,
        data_dir=data_dir,
        explicit_db_override=bool(db_path is not None or db_url is not None),
    )
    exp_digests = _collect_experiment_referenced_blobs(exp_db) if exp_db != resolved else set()
    aux_digests: set[str] = set()
    for aux_name in ("molbio.db", "molbio_ngs.db"):
        aux_db = data_root / aux_name
        if aux_db != resolved and aux_db != exp_db and aux_db.exists():
            aux_conn = sqlite3.connect(str(aux_db), timeout=30)
            try:
                aux_conn.execute("PRAGMA busy_timeout=30000")
                aux_digests.update(
                    collect_sqlite_referenced_blob_digests(
                        aux_conn,
                        {},
                        include_dynamic_fallback=True,
                    )
                )
            finally:
                aux_conn.close()

    all_digests = expand_transitive_blob_references(
        core_digests | exp_digests | aux_digests,
        data_dir=data_root,
    )

    now_epoch = time.time()
    grace = max(0, int(min_age_seconds))
    bs = chr(92)
    stores_summary: dict[str, dict[str, int]] = {}
    orphans: list[dict[str, Any]] = []
    scanned_count = 0
    referenced_count = 0
    orphan_count = 0
    orphan_bytes = 0
    skipped_recent_count = 0
    deleted_count = 0
    freed_bytes = 0

    def _process_candidate(store_name: str, file_path: Path, is_referenced: bool) -> None:
        nonlocal scanned_count, referenced_count, orphan_count, orphan_bytes
        nonlocal skipped_recent_count, deleted_count, freed_bytes
        if file_path.is_symlink() or not file_path.is_file():
            return
        try:
            file_path.resolve().relative_to(data_root)
        except ValueError:
            return
        st = stores_summary.setdefault(
            store_name,
            {"scanned": 0, "referenced": 0, "orphans": 0, "deleted": 0, "freed_bytes": 0},
        )
        scanned_count += 1
        st["scanned"] += 1
        if is_referenced:
            referenced_count += 1
            st["referenced"] += 1
            return
        stat_res = file_path.stat()
        if grace > 0 and (now_epoch - stat_res.st_mtime) < grace:
            skipped_recent_count += 1
            return
        orphan_count += 1
        orphan_bytes += stat_res.st_size
        st["orphans"] += 1
        if len(orphans) < 100:
            orphans.append({
                "store": store_name,
                "path": str(file_path.relative_to(data_root)),
                "bytes": stat_res.st_size,
            })
        if apply:
            file_path.unlink()
            deleted_count += 1
            freed_bytes += stat_res.st_size
            st["deleted"] += 1
            st["freed_bytes"] += stat_res.st_size
            parent = file_path.parent
            if len(parent.name) == 2:
                try:
                    parent.rmdir()
                except OSError:
                    pass

    # Tier-2 unified content-addressed gzipped blob store ($BMS_DATA_DIR/blobs/sha256/)
    storage_blobs_root = data_root / "blobs" / "sha256"
    if storage_blobs_root.is_dir():
        for shard_dir in sorted(storage_blobs_root.iterdir()):
            if shard_dir.is_symlink() or not shard_dir.is_dir():
                continue
            for candidate in sorted(shard_dir.iterdir()):
                if candidate.name.startswith(".") or candidate.is_symlink() or not candidate.is_file():
                    continue
                match = _STORAGE_BLOB_FILENAME_RE.fullmatch(candidate.name)
                if match is None:
                    continue
                digest = match.group(1).lower()
                if shard_dir.name.lower() != digest[:2]:
                    continue
                _process_candidate("storage_blobs", candidate, digest in all_digests)

    for ns in ("manifest-store", "provenance-store", "native-generation-manifests"):
        root = data_root / "remote-execution" / ns / "v1"
        if not root.is_dir():
            continue
        for candidate in sorted(root.rglob("*.json")):
            digest = candidate.stem.lower()
            if not _SHA256_RE.fullmatch(digest):
                continue
            _process_candidate(ns, candidate, digest in all_digests)

    exp_blob_root = data_root / "experiment-artifacts" / "sha256"
    if exp_blob_root.is_dir():
        for candidate in sorted(exp_blob_root.rglob("*")):
            if not candidate.is_file() or candidate.is_symlink():
                continue
            digest = candidate.name.lower()
            if not _SHA256_RE.fullmatch(digest):
                continue
            _process_candidate("experiment-artifacts", candidate, digest in all_digests)

    analysis_cache_root = data_root / "analysis_cache"
    if analysis_cache_root.is_dir():
        for cache_json in sorted(analysis_cache_root.rglob("*.json")):
            if cache_json.is_symlink() or not cache_json.is_file():
                continue
            try:
                if cache_json.stat().st_size > _MAX_ANALYSIS_CACHE_JSON_BYTES:
                    continue
                cache_text = cache_json.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "scientific_artifacts" in cache_text or "by-id/" in cache_text:
                sci_relpaths.update(_extract_sci_artifact_relpaths(cache_text))

    sci_root = data_root / "scientific_artifacts"
    if sci_root.is_dir():
        for candidate in sorted(sci_root.rglob("*.parquet")):
            rel = str(candidate.relative_to(sci_root)).replace(bs, "/")
            is_sci_ref = rel in sci_relpaths or any(rel.startswith(p) for p in sci_dir_prefixes)
            _process_candidate("scientific_artifacts", candidate, is_sci_ref)

    return {
        "ok": True,
        "apply": bool(apply),
        "data_root": str(data_root),
        "min_age_seconds": grace,
        "scanned_count": scanned_count,
        "referenced_count": referenced_count,
        "orphan_count": orphan_count,
        "orphan_bytes": orphan_bytes,
        "skipped_recent_count": skipped_recent_count,
        "deleted_count": deleted_count,
        "freed_bytes": freed_bytes,
        "stores": stores_summary,
        "orphans": orphans,
    }


def _print_result(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    for key, value in payload.items():
        if isinstance(value, (dict, list)):
            print(f"{key}: {json.dumps(value, sort_keys=True)}")
        else:
            print(f"{key}: {value}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bms db",
        description="BioModStack database initialization, diagnostics, backup, and blob GC.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def _add_common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--db-url", default=None, help="Override database URL (SQLite or PostgreSQL)")
        sub.add_argument("--db-path", default=None, help="Override SQLite database file path")
        sub.add_argument("--data-dir", default=None, help="Override BioModStack data directory")
        sub.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")

    p_init = subparsers.add_parser("init", help="Initialize and migrate the database")
    _add_common(p_init)
    p_init.add_argument("--skip-experiments", action="store_true", help="Skip experiments.db initialization")

    p_doc = subparsers.add_parser("doctor", help="Audit DB size, WAL, bloat, triggers, indexes, and path portability")
    _add_common(p_doc)
    p_doc.add_argument("--strict", action="store_true", help="Exit non-zero if any warnings are present")
    p_doc.add_argument("--warn-row-bytes", type=int, default=ROW_SIZE_WARN_BYTES)
    p_doc.add_argument("--error-row-bytes", type=int, default=ROW_SIZE_ERROR_BYTES)

    p_bak = subparsers.add_parser("backup", help="Create an online backup (SQLite backup API or pg_dump)")
    _add_common(p_bak)
    p_bak.add_argument("-o", "--output", default=None, help="Destination file or directory")
    p_bak.add_argument("--no-verify", action="store_true", help="Skip post-backup integrity verification")
    p_bak.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing backup file")

    p_gc = subparsers.add_parser("gc-blobs", help="Audit or garbage-collect unreferenced content-addressed blobs")
    _add_common(p_gc)
    p_gc.add_argument("--apply", action="store_true", help="Actually delete unreferenced blobs (default is dry-run)")
    p_gc.add_argument("--min-age-seconds", type=int, default=3600, help="Grace window for recently written blobs")

    return parser


def _apply_cli_env_overrides(args: argparse.Namespace) -> dict[str, str | None]:
    managed_keys = (
        "BMS_DATA_DIR",
        "BMS_DATA_ROOT",
        "BMS_DATA",
        "BMS_DB_PATH",
        "BMS_DATABASE_URL",
        "DATABASE_URL",
    )
    saved = {key: os.environ.get(key) for key in managed_keys}
    if args.data_dir:
        resolved_dir = str(Path(args.data_dir).expanduser().resolve())
        os.environ["BMS_DATA_DIR"] = resolved_dir
        os.environ["BMS_DATA"] = resolved_dir
        os.environ.pop("BMS_DATA_ROOT", None)
        if not args.db_path:
            os.environ.pop("BMS_DB_PATH", None)
        if not args.db_url:
            os.environ.pop("BMS_DATABASE_URL", None)
            os.environ.pop("DATABASE_URL", None)
    if args.db_path:
        os.environ["BMS_DB_PATH"] = str(Path(args.db_path).expanduser().resolve())
        if not args.db_url:
            os.environ.pop("BMS_DATABASE_URL", None)
            os.environ.pop("DATABASE_URL", None)
    if args.db_url:
        os.environ["BMS_DATABASE_URL"] = args.db_url
    return saved


def _restore_cli_env_overrides(saved: dict[str, str | None]) -> None:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    saved_env = _apply_cli_env_overrides(args)
    try:
        return _dispatch_command(args)
    finally:
        _restore_cli_env_overrides(saved_env)


def _dispatch_command(args: argparse.Namespace) -> int:
    if args.command == "init":
        if args.json:
            with redirect_stdout(sys.stderr):
                result = init_database(
                    db_url=args.db_url,
                    db_path=args.db_path,
                    data_dir=args.data_dir,
                    include_experiments=not args.skip_experiments,
                )
        else:
            result = init_database(
                db_url=args.db_url,
                db_path=args.db_path,
                data_dir=args.data_dir,
                include_experiments=not args.skip_experiments,
            )
        _print_result(result, as_json=args.json)
        return 0 if result.get("ok") else 1

    if args.command == "doctor":
        result = doctor_database(
            db_url=args.db_url,
            db_path=args.db_path,
            data_dir=args.data_dir,
            warn_row_bytes=args.warn_row_bytes,
            error_row_bytes=args.error_row_bytes,
        )
        _print_result(result, as_json=args.json)
        if not result.get("ok"):
            return 1
        if args.strict and result.get("warnings"):
            return 1
        return 0

    if args.command == "backup":
        result = backup_database(
            db_url=args.db_url,
            db_path=args.db_path,
            data_dir=args.data_dir,
            output_path=args.output,
            verify=not args.no_verify,
            overwrite=args.overwrite,
        )
        _print_result(result, as_json=args.json)
        return 0 if result.get("ok") else 1

    if args.command == "gc-blobs":
        result = gc_blobs(
            db_url=args.db_url,
            db_path=args.db_path,
            data_dir=args.data_dir,
            apply=args.apply,
            min_age_seconds=args.min_age_seconds,
        )
        _print_result(result, as_json=args.json)
        return 0 if result.get("ok") else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
