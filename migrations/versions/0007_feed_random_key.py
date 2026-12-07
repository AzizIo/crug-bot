"""Add indexed random keys for scalable feed selection.

Revision ID: 0007_feed_random_key
Revises: 0006_admin_action_log
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = "0007_feed_random_key"
down_revision = "0006_admin_action_log"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "videocircles",
        sa.Column("random_key", sa.Float(), nullable=True),
    )
    op.execute("UPDATE videocircles SET random_key = random()")
    op.alter_column(
        "videocircles",
        "random_key",
        existing_type=sa.Float(),
        nullable=False,
        server_default=sa.text("random()"),
    )
    op.create_index(
        "ix_videocircles_random_pick",
        "videocircles",
        ["status", "is_moderated", "random_key", "id"],
    )
    op.create_index(
        "ix_videocircles_popular_feed",
        "videocircles",
        ["status", "is_moderated", "views", "likes", "id"],
    )
    op.create_index(
        "ix_videocircles_recent_feed",
        "videocircles",
        ["status", "is_moderated", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_videocircles_recent_feed", table_name="videocircles")
    op.drop_index("ix_videocircles_popular_feed", table_name="videocircles")
    op.drop_index("ix_videocircles_random_pick", table_name="videocircles")
    op.drop_column("videocircles", "random_key")
