"""Add searchable titles to video circles.

Revision ID: 0005_content_title
Revises: 0004_economy_payments
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = "0005_content_title"
down_revision = "0004_economy_payments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "videocircles",
        sa.Column("title", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("videocircles", "title")
