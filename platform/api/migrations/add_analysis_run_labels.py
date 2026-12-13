"""60: persistent run titles and captions for analysis runs and project hub items."""
from contextlib import closing
import sqlite3


def migrate(db_path: str):
    with closing(sqlite3.connect(db_path, timeout=30)) as db, db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(analysis_runs)")}
        if "title" not in cols:
            db.execute("ALTER TABLE analysis_runs ADD COLUMN title VARCHAR(255)")
        if "caption" not in cols:
            db.execute("ALTER TABLE analysis_runs ADD COLUMN caption TEXT")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS project_run_labels (
            project_id VARCHAR(128) NOT NULL,
            entity_kind VARCHAR(64) NOT NULL,
            run_id VARCHAR(255) NOT NULL,
            title VARCHAR(255),
            caption TEXT,
            updated_at DATETIME NOT NULL,
            PRIMARY KEY (project_id, entity_kind, run_id)
        );
        CREATE INDEX IF NOT EXISTS ix_project_run_labels_project
            ON project_run_labels(project_id);
        """)
