"""Add pending creator bundle price for profile review.

Revision ID: 0020_pending_bundle_price
Revises: 0019_creator_withdrawal
"""
from alembic import op
import sqlalchemy as sa


revision = "0020_pending_bundle_price"
down_revision = "0019_creator_withdrawal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "creator_profiles",
        sa.Column("pending_collection_price", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("creator_profiles", "pending_collection_price")
