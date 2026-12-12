"""Baseline schema for BioModStack core database (SQLite WAL + PostgreSQL).

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-10 00:00:00
"""
from __future__ import annotations

from typing import Sequence, Union

try:
    from alembic import op
except ModuleNotFoundError:  # pragma: no cover - optional until alembic is installed
    op = None  # type: ignore[assignment]

# revision identifiers, used by Alembic.
revision: str = "0001_baseline"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create all BioModStack core ORM tables and portable indexes."""
    if op is None:
        raise RuntimeError("alembic is required to execute migrations")
    from database import Base
    import metric_models  # noqa: F401 - guarantee metric tables are registered on Base.metadata

    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    """Drop all BioModStack core ORM tables."""
    if op is None:
        raise RuntimeError("alembic is required to execute migrations")
    from database import Base
    import metric_models  # noqa: F401 - guarantee metric tables are registered on Base.metadata

    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, checkfirst=True)
