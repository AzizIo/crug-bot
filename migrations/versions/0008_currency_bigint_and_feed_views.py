"""Expand currency storage to BIGINT for large admin adjustments.

Revision ID: 0008_currency_bigint_and_feed_views
Revises: 0007_feed_random_key
Create Date: 2026-12-08
"""
from alembic import op
import sqlalchemy as sa


revision = "0008_currency_bigint_and_feed_views"
down_revision = "0007_feed_random_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "users",
        "balance",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )
    op.alter_column(
        "transactions",
        "amount",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "transactions",
        "amount",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )
    op.alter_column(
        "users",
        "balance",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )
