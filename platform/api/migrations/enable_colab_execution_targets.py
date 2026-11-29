"""Migration 53: open execution_targets provider check for Colab and future providers."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from paths import get_db_path

_TABLE = "execution_targets"
_NEW_TABLE = "execution_targets__colab_rebuild"
_COLUMNS = (
    "id",
    "provider",
    "provider_instance_id",
    "name",
    "state",
    "active",
    "host",
    "port",
    "username",
    "remote_root",
    "host_key_sha256",
    "capabilities",
    "pricing",
    "provider_metadata",
    "leased_job_id",
    "lease_acquired_at",
    "last_error",
    "last_seen_at",
    "activated_at",
    "created_at",
    "updated_at",
)


def _table_sql(connection: sqlite3.Connection, table: str) -> str | None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _needs_rebuild(table_sql: str) -> bool:
    normalized = re.sub(r"\s+", " ", table_sql.lower())
    has_open_check = "length(trim(provider)) > 0" in normalized
    has_vast_only = "provider in ('vast')" in normalized
    return not (has_open_check and not has_vast_only)


def _create_staging_table(connection: sqlite3.Connection) -> None:
    connection.execute(f"DROP TABLE IF EXISTS {_NEW_TABLE}")
    connection.execute(
        """
        CREATE TABLE execution_targets__colab_rebuild (
            id VARCHAR(160) PRIMARY KEY,
            provider VARCHAR(32) NOT NULL,
            provider_instance_id VARCHAR(128) NOT NULL,
            name VARCHAR(255),
            state VARCHAR(32) NOT NULL DEFAULT 'discovered',
            active BOOLEAN NOT NULL DEFAULT 0,
            host VARCHAR(255),
            port INTEGER,
            username VARCHAR(64),
            remote_root VARCHAR(500) NOT NULL DEFAULT '/opt/biomodstack',
            host_key_sha256 VARCHAR(64),
            capabilities JSON NOT NULL DEFAULT '{}',
            pricing JSON NOT NULL DEFAULT '{}',
            provider_metadata JSON NOT NULL DEFAULT '{}',
            leased_job_id VARCHAR(64),
            lease_acquired_at DATETIME,
            last_error TEXT,
            last_seen_at DATETIME,
            activated_at DATETIME,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_execution_target_provider_instance UNIQUE(provider, provider_instance_id),
            CONSTRAINT ck_execution_target_provider CHECK(length(trim(provider)) > 0),
            CONSTRAINT ck_execution_target_active CHECK(active IN (0, 1))
        )
        """
    )


def migrate(db_path: str | Path | None = None) -> None:
    path = Path(db_path) if db_path is not None else Path(get_db_path())
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        connection.execute("PRAGMA busy_timeout=30000")
        table_sql = _table_sql(connection, _TABLE)
        if table_sql is None or not _needs_rebuild(table_sql):
            return

        existing_columns = {
            str(row[1]) for row in connection.execute(f"PRAGMA table_info('{_TABLE}')")
        }
        copy_columns = [col for col in _COLUMNS if col in existing_columns]
        if not copy_columns:
            raise RuntimeError("execution_targets table has no recognized columns to migrate")
        column_csv = ", ".join(copy_columns)

        # Follow SQLite's create-new -> copy -> drop-old -> rename-new sequence so
        # foreign keys in referencing tables keep pointing at execution_targets.
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("BEGIN IMMEDIATE")
        _create_staging_table(connection)
        connection.execute(
            f"INSERT INTO {_NEW_TABLE} ({column_csv}) SELECT {column_csv} FROM {_TABLE}"
        )
        old_count = int(
            connection.execute(f"SELECT COUNT(*) FROM {_TABLE}").fetchone()[0]
        )
        new_count = int(
            connection.execute(f"SELECT COUNT(*) FROM {_NEW_TABLE}").fetchone()[0]
        )
        if old_count != new_count:
            raise RuntimeError(
                f"execution_targets migration row count mismatch: {old_count} != {new_count}"
            )
        connection.execute(f"DROP TABLE {_TABLE}")
        connection.execute(f"ALTER TABLE {_NEW_TABLE} RENAME TO {_TABLE}")
        connection.execute(
            "CREATE INDEX ix_execution_targets_provider_state ON execution_targets (provider, state)"
        )
        connection.execute(
            "CREATE INDEX ix_execution_targets_leased_job_id ON execution_targets (leased_job_id)"
        )
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(
                "enable_colab_execution_targets migration produced foreign-key violations: "
                f"{violations!r}"
            )
        connection.execute("COMMIT")
        connection.execute("PRAGMA foreign_keys=ON")
        post_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if post_violations:
            raise RuntimeError(
                "enable_colab_execution_targets post-commit foreign-key check failed: "
                f"{post_violations!r}"
            )
    except Exception:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()


if __name__ == "__main__":
    migrate()
