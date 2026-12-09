"""Add withdrawable creator currency.

Revision ID: 0019_withdrawable_creator_balance
Revises: 0018_anonymous_admin_circles
"""
from alembic import op
import sqlalchemy as sa


revision = "0019_withdrawable_creator_balance"
down_revision = "0018_anonymous_admin_circles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "withdrawable_balance",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "withdrawable_balance")
