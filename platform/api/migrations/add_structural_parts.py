"""59: immutable structural selection membership, including cache hits."""
from contextlib import closing
import sqlite3


def migrate(db_path: str):
    with closing(sqlite3.connect(db_path, timeout=30)) as db, db:
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS structural_parts (
            batch_id VARCHAR(36) NOT NULL, ordinal INTEGER NOT NULL,
            run_id VARCHAR(36) NOT NULL, selection JSON NOT NULL,
            PRIMARY KEY(batch_id, ordinal));
        CREATE INDEX IF NOT EXISTS ix_structural_parts_run_id ON structural_parts(run_id);
        """)
