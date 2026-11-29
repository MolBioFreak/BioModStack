"""Drop all retired legacy FrustraMPNN relational tables and indexes (Migration 53)."""
from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Union

from paths import get_db_path

# Dropped in strict FK-safe order (children before parents).
_FRUSTRAMPNN_TABLES: tuple[str, ...] = (
    "frustrampnn_review_artifacts",
    "frustrampnn_exports",
    "frustrampnn_reviews",
    "frustrampnn_statistics_analyses",
    "frustrampnn_artifacts",
    "frustrampnn_landscape_rows",
    "frustrampnn_comparison_rows",
    "frustrampnn_comparisons",
    "frustrampnn_guidance_plans",
    "frustrampnn_results",
)


def _apply(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("BEGIN IMMEDIATE")
    try:
        for table_name in _FRUSTRAMPNN_TABLES:
            conn.execute(f'DROP TABLE IF EXISTS "{table_name}"')

        leftover_triggers = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND lower(name) LIKE '%frustrampnn%'"
            ).fetchall()
        ]
        for trigger_name in leftover_triggers:
            conn.execute(f'DROP TRIGGER IF EXISTS "{trigger_name}"')

        leftover_indexes = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND lower(name) LIKE '%frustrampnn%' AND name NOT LIKE 'sqlite_autoindex_%'"
            ).fetchall()
        ]
        for index_name in leftover_indexes:
            conn.execute(f'DROP INDEX IF EXISTS "{index_name}"')

        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            raise RuntimeError(
                f"Migration 53 FrustraMPNN table drop left foreign key violations: {fk_violations[:5]}"
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def migrate(db_path: Union[str, Path, sqlite3.Connection, None] = None) -> None:
    """Drop all retired legacy FrustraMPNN tables and leftover indexes idempotently."""
    if isinstance(db_path, sqlite3.Connection):
        _apply(db_path)
        return
    resolved = str(Path(db_path or str(get_db_path())).expanduser().resolve())
    conn = sqlite3.connect(resolved, timeout=30)
    try:
        _apply(conn)
    finally:
        conn.close()


migrate_drop_frustrampnn_tables = migrate
