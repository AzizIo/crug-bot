"""Track complaint review status.

Revision ID: 0002_complaint_status
Revises: 0001_initial
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = "0002_complaint_status"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "complaints",
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
    )
    op.create_index("ix_complaints_status", "complaints", ["status"])


def downgrade() -> None:
    op.drop_index("ix_complaints_status", table_name="complaints")
    op.drop_column("complaints", "status")
