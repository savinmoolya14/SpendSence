"""Create missing SpendSense tables and adopt existing installations.

Revision ID: 0001_adopt_existing_schema
Revises:
Create Date: 2026-11-28
"""
from __future__ import annotations

from alembic import op

from backend.app import Base

revision = "0001_adopt_existing_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # This first revision is an adoption baseline: checkfirst preserves all
    # tables and rows created by older app versions while filling missing ones.
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    raise RuntimeError("The adoption baseline is intentionally irreversible; restore a database backup to roll back.")
