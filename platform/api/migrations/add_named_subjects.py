"""58: names, curated relationships and a disposable exact-participant index."""
import sqlite3
from contextlib import closing


def migrate(db_path: str):
    with closing(sqlite3.connect(db_path, timeout=30)) as db, db:
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS subject_revisions (
            id VARCHAR(36) NOT NULL, revision INTEGER NOT NULL, owner VARCHAR(255) NOT NULL,
            creation_key VARCHAR(255), kind VARCHAR(24) NOT NULL, name VARCHAR(255) NOT NULL,
            details JSON NOT NULL, search_key TEXT NOT NULL, archived BOOLEAN NOT NULL,
            created_at DATETIME NOT NULL, PRIMARY KEY(id,revision), UNIQUE(owner,creation_key));
        CREATE INDEX IF NOT EXISTS ix_subject_owner ON subject_revisions(owner,id,revision);
        CREATE TABLE IF NOT EXISTS subject_sequence_snapshots (
            owner VARCHAR(255) NOT NULL, ref VARCHAR(255) NOT NULL, name VARCHAR(255) NOT NULL,
            sequence TEXT NOT NULL, PRIMARY KEY(owner,ref));
        CREATE TABLE IF NOT EXISTS subject_links (
            id VARCHAR(36) PRIMARY KEY NOT NULL, owner VARCHAR(255) NOT NULL,
            subject_id VARCHAR(128) NOT NULL, ref VARCHAR(255) NOT NULL, role VARCHAR(64) NOT NULL,
            scope VARCHAR(255) NOT NULL, latest VARCHAR(64) UNIQUE, withdrawn BOOLEAN NOT NULL,
            created_at DATETIME NOT NULL);
        CREATE INDEX IF NOT EXISTS ix_subject_links_out ON subject_links(owner,subject_id,latest);
        CREATE INDEX IF NOT EXISTS ix_subject_links_in ON subject_links(owner,ref,latest);
        CREATE TABLE IF NOT EXISTS structure_participants (
            run_id VARCHAR(36) NOT NULL REFERENCES analysis_runs(id) ON DELETE CASCADE,
            design_id VARCHAR(36) NOT NULL REFERENCES designs(id) ON DELETE CASCADE,
            role VARCHAR(32) NOT NULL, scope VARCHAR(255) NOT NULL,
            PRIMARY KEY(run_id,design_id,role,scope));
        CREATE INDEX IF NOT EXISTS ix_structure_participants_design_id ON structure_participants(design_id);
        """)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone():
            db.execute(
                "CREATE INDEX IF NOT EXISTS ix_frustration_source ON jobs "
                "(json_extract(params, '$.source_design_id'), json_extract(params, '$.source_job_id')) "
                "WHERE model_id = 'pytorch_frustratometer'"
            )
