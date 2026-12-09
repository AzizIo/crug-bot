"""Keep reactivation reminders enabled for every user.

Revision ID: 0016_reactivation_always_enabled
Revises: 0015_user_reactivation
"""
from alembic import op
import sqlalchemy as sa


revision = "0016_reactivation_always_enabled"
down_revision = "0015_user_reactivation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE users SET disable_reactivation = false "
            "WHERE disable_reactivation IS TRUE"
        )
    )


def downgrade() -> None:
    # Previous opt-out values cannot be reconstructed after the reset.
    pass
