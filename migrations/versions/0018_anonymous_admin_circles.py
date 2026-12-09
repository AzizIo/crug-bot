"""Persist anonymity for trusted administrator imports.

Revision ID: 0018_anonymous_admin_circles
Revises: 0017_user_anonymity
"""
from alembic import op
import sqlalchemy as sa


revision = "0018_anonymous_admin_circles"
down_revision = "0017_user_anonymity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "videocircles",
        sa.Column(
            "is_anonymous",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.execute(
        sa.text(
            "UPDATE videocircles SET is_anonymous = true "
            "WHERE id IN ("
            "SELECT videocircle_id FROM admin_action_logs "
            "WHERE action = 'trusted_import' AND videocircle_id IS NOT NULL"
            ")"
        )
    )


def downgrade() -> None:
    op.drop_column("videocircles", "is_anonymous")
