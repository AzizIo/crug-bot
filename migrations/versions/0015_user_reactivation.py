"""Track user activity and reactivation notification preferences.

Revision ID: 0015_user_reactivation
Revises: 0014_full_author_bundle
"""
from alembic import op
import sqlalchemy as sa


revision = "0015_user_reactivation"
down_revision = "0014_full_author_bundle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "last_reactivation_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "reactivation_claimed_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "disable_reactivation",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_users_reactivation_candidates",
        "users",
        ["last_activity_at"],
        unique=False,
        postgresql_where=sa.text(
            "is_blocked IS FALSE AND disable_reactivation IS FALSE"
        ),
    )


def downgrade() -> None:
    op.drop_index("ix_users_reactivation_candidates", table_name="users")
    op.drop_column("users", "disable_reactivation")
    op.drop_column("users", "reactivation_claimed_at")
    op.drop_column("users", "last_reactivation_at")
    op.drop_column("users", "last_activity_at")
