"""Store required sponsor channels.

Revision ID: 0003_sponsor_channels
Revises: 0002_complaint_status
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = "0003_sponsor_channels"
down_revision = "0002_complaint_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sponsor_channels",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chat_id", sa.String(length=128), nullable=False),
        sa.Column("invite_url", sa.String(length=512), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chat_id"),
    )


def downgrade() -> None:
    op.drop_table("sponsor_channels")
