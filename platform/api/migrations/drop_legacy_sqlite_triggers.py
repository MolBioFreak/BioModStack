"""Migration 57: drop all legacy SQLite triggers and ensure normalized metric tables exist.

Removes all legacy SQLite triggers in biomodstack.db (ont_*, ngs_*,
user_template_revisions, scientific_artifact_receipts,
conformational_mapping_landscape_rows, etc.) so the core database is portable
to PostgreSQL and free of brittle trigger/UDF traps, and idempotently creates
design_metrics and job_metrics tables plus indexes on upgraded databases.
"""
from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any

from paths import get_db_path

MIGRATION_VERSION = 57
MIGRATION_NAME = "drop_legacy_sqlite_triggers"


def _ensure_metric_tables_sqlite(conn: sqlite3.Connection) -> list[str]:
    """Idempotently create design_metrics and job_metrics tables + indexes."""
    from sqlalchemy.dialects.sqlite import dialect as sqlite_dialect
    from sqlalchemy.schema import CreateIndex, CreateTable
    from metric_models import METRIC_TABLES

    dialect = sqlite_dialect()
    ensured: list[str] = []
    for table in METRIC_TABLES:
        conn.execute(str(CreateTable(table, if_not_exists=True).compile(dialect=dialect)))
        for index in sorted(table.indexes, key=lambda idx: str(idx.name or "")):
            conn.execute(str(CreateIndex(index, if_not_exists=True).compile(dialect=dialect)))
        ensured.append(str(table.name))
    return ensured


def migrate(db_path: str | Path | None = None) -> dict[str, Any]:
    """Idempotently drop all SQLite triggers in biomodstack.db and ensure metric tables."""
    target = Path(db_path) if db_path is not None else get_db_path()
    conn = sqlite3.connect(str(target), timeout=30)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        trigger_names = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"
            ).fetchall()
            if row and row[0]
        ]
        for trigger_name in trigger_names:
            quoted = '"' + trigger_name.replace('"', '""') + '"'
            conn.execute(f"DROP TRIGGER IF EXISTS {quoted}")
        ensured_tables = _ensure_metric_tables_sqlite(conn)
        conn.commit()
        return {
            "dropped_triggers": trigger_names,
            "dropped_count": len(trigger_names),
            "ensured_tables": ensured_tables,
        }
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    migrate()
