"""Add public anonymity preference to users.

Revision ID: 0017_user_anonymity
Revises: 0016_reactivation_always_enabled
"""
from alembic import op
import sqlalchemy as sa


revision = "0017_user_anonymity"
down_revision = "0016_reactivation_always_enabled"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "is_anonymous",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "is_anonymous")
