"""Add an audit log for admin publication review actions.

Revision ID: 0006_admin_action_log
Revises: 0005_content_title
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = "0006_admin_action_log"
down_revision = "0005_content_title"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_action_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("admin_telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_admin_action_logs_admin_telegram_id",
        "admin_action_logs",
        ["admin_telegram_id"],
    )
    op.create_index(
        "ix_admin_action_logs_videocircle_id",
        "admin_action_logs",
        ["videocircle_id"],
    )
    op.create_index(
        "ix_admin_action_logs_created_at",
        "admin_action_logs",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_admin_action_logs_created_at", table_name="admin_action_logs")
    op.drop_index("ix_admin_action_logs_videocircle_id", table_name="admin_action_logs")
    op.drop_index(
        "ix_admin_action_logs_admin_telegram_id",
        table_name="admin_action_logs",
    )
    op.drop_table("admin_action_logs")
