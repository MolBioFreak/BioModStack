"""Add JSON assigned_gpus column to jobs table for generalized multi-GPU sharding (Migration 55)."""
from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Union

from paths import get_db_path


def _apply(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info('jobs')").fetchall()}
    if not cols or "assigned_gpus" in cols:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("ALTER TABLE jobs ADD COLUMN assigned_gpus JSON")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def migrate(db_path: Union[str, Path, sqlite3.Connection, None] = None) -> None:
    """Add jobs.assigned_gpus JSON column idempotently."""
    if isinstance(db_path, sqlite3.Connection):
        _apply(db_path)
        return
    resolved = str(Path(db_path or str(get_db_path())).expanduser().resolve())
    conn = sqlite3.connect(resolved, timeout=30)
    try:
        _apply(conn)
    finally:
        conn.close()


migrate_add_jobs_assigned_gpus = migrate
