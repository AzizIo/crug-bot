"""Add randomized reactivation schedule and content engagement campaigns.

Revision ID: 0024_content_engagement
Revises: 0023_coin_check_expiration
"""
from alembic import op
import sqlalchemy as sa


revision = "0024_content_engagement"
down_revision = "0023_coin_check_expiration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("next_reactivation_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "disable_new_circle_notifications",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_users_next_reactivation_candidates",
        "users",
        ["next_reactivation_at", "last_activity_at", "id"],
        postgresql_where=sa.text(
            "is_blocked IS FALSE AND disable_reactivation IS FALSE"
        ),
    )
    # Spread existing reminder recipients over the requested 30-minute to
    # five-hour window instead of notifying all old inactive users at once.
    op.execute(
        """
        UPDATE users
        SET next_reactivation_at = GREATEST(
            COALESCE(last_reactivation_at, last_activity_at),
            last_activity_at
        )
            + INTERVAL '30 minutes'
            + random() * INTERVAL '4 hours 30 minutes'
        """
    )

    op.create_table(
        "content_notification_counters",
        sa.Column("source", sa.String(length=32), primary_key=True),
        sa.Column("pending_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_table(
        "content_notification_campaigns",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("circle_count", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("recipient_max_user_id", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_recipient_user_id", sa.Integer(), server_default="0", nullable=False),
        sa.Column("delivered_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_content_notification_campaign_key"),
    )
    op.create_index(
        "ix_content_notification_campaigns_pending",
        "content_notification_campaigns",
        ["completed_at", "claimed_at", "id"],
    )
    op.create_table(
        "content_notification_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("videocircle_id", sa.Integer(), sa.ForeignKey("videocircles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("campaign_id", sa.Integer(), sa.ForeignKey("content_notification_campaigns.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("videocircle_id", name="uq_content_notification_circle"),
    )
    op.create_index("ix_content_notification_events_source", "content_notification_events", ["source"])
    op.create_index("ix_content_notification_events_campaign_id", "content_notification_events", ["campaign_id"])
    op.create_table(
        "free_view_grants",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("campaign_id", sa.Integer(), sa.ForeignKey("content_notification_campaigns.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), sa.ForeignKey("videocircles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_failed", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("campaign_id", "user_id", name="uq_free_view_campaign_user"),
    )
    op.create_index("ix_free_view_grants_campaign_id", "free_view_grants", ["campaign_id"])
    op.create_index("ix_free_view_grants_user_id", "free_view_grants", ["user_id"])
    op.create_table(
        "circle_category_votes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), sa.ForeignKey("videocircles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("content_categories.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "videocircle_id", name="uq_circle_category_vote_user_circle"),
    )
    op.create_index("ix_circle_category_votes_videocircle_id", "circle_category_votes", ["videocircle_id"])
    op.create_index("ix_circle_category_votes_category_id", "circle_category_votes", ["category_id"])

    op.execute(
        "INSERT INTO content_notification_counters (source, pending_count) "
        "VALUES ('community', 0), ('admin_import', 0)"
    )


def downgrade() -> None:
    op.drop_index("ix_circle_category_votes_category_id", table_name="circle_category_votes")
    op.drop_index("ix_circle_category_votes_videocircle_id", table_name="circle_category_votes")
    op.drop_table("circle_category_votes")
    op.drop_index("ix_free_view_grants_user_id", table_name="free_view_grants")
    op.drop_index("ix_free_view_grants_campaign_id", table_name="free_view_grants")
    op.drop_table("free_view_grants")
    op.drop_index("ix_content_notification_events_campaign_id", table_name="content_notification_events")
    op.drop_index("ix_content_notification_events_source", table_name="content_notification_events")
    op.drop_table("content_notification_events")
    op.drop_index("ix_content_notification_campaigns_pending", table_name="content_notification_campaigns")
    op.drop_table("content_notification_campaigns")
    op.drop_table("content_notification_counters")
    op.drop_index("ix_users_next_reactivation_candidates", table_name="users")
    op.drop_column("users", "disable_new_circle_notifications")
    op.drop_column("users", "next_reactivation_at")
