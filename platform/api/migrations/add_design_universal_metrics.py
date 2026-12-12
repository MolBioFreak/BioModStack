"""Add universal cross-model Design metric columns and composite indexes (Migration 56)."""
from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Union

from paths import get_db_path

DESIGN_UNIVERSAL_METRIC_COLUMNS = (
    ("ipsae_min", "FLOAT"),
    ("pdockq", "FLOAT"),
    ("pdockq2", "FLOAT"),
    ("lis", "FLOAT"),
    ("ranking_score", "FLOAT"),
    ("buried_sasa", "FLOAT"),
    ("interface_ddg", "FLOAT"),
)

DESIGN_UNIVERSAL_METRIC_INDEXES = (
    ("ix_designs_job_id_ipsae", "(job_id, ipsae)"),
    ("ix_designs_job_id_iptm", "(job_id, iptm)"),
    ("ix_designs_job_id_plddt_overall", "(job_id, plddt_overall)"),
    ("ix_designs_job_id_pae_interaction", "(job_id, pae_interaction)"),
    ("ix_designs_job_id_ranking_score", "(job_id, ranking_score)"),
    ("ix_designs_producer_model_passed_screen", "(producer_model_id, passed_screen)"),
)


def _apply(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info('designs')").fetchall()}
    if not cols:
        return
    missing_cols = [(name, col_type) for name, col_type in DESIGN_UNIVERSAL_METRIC_COLUMNS if name not in cols]
    existing_indexes = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='designs'").fetchall()
    }
    missing_indexes = [(idx, expr) for idx, expr in DESIGN_UNIVERSAL_METRIC_INDEXES if idx not in existing_indexes]
    if not missing_cols and not missing_indexes:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        for col_name, col_type in missing_cols:
            conn.execute(f"ALTER TABLE designs ADD COLUMN {col_name} {col_type}")
        for idx_name, idx_expr in missing_indexes:
            conn.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON designs {idx_expr}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def migrate(db_path: Union[str, Path, sqlite3.Connection, None] = None) -> None:
    """Idempotently add Design universal metric columns and composite indexes."""
    if isinstance(db_path, sqlite3.Connection):
        _apply(db_path)
        return
    resolved = str(Path(db_path or str(get_db_path())).expanduser().resolve())
    conn = sqlite3.connect(resolved, timeout=30)
    try:
        _apply(conn)
    finally:
        conn.close()


migrate_add_design_universal_metrics = migrate
