"""Notify users about new sponsor channels and award one CC per subscription.

Revision ID: 0029_sponsor_notification_rewards
Revises: 0028_immediate_creator_earnings
"""
from alembic import op
import sqlalchemy as sa


revision = "0029_sponsor_notification_rewards"
down_revision = "0028_immediate_creator_earnings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sponsor_notification_campaigns",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "sponsor_channel_id",
            sa.Integer(),
            sa.ForeignKey("sponsor_channels.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("recipient_max_user_id", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_recipient_user_id", sa.Integer(), server_default="0", nullable=False),
        sa.Column("delivered_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failed_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "sponsor_channel_id",
            name="uq_sponsor_notification_campaign_channel",
        ),
    )
    op.create_index(
        "ix_sponsor_notification_campaigns_pending",
        "sponsor_notification_campaigns",
        ["completed_at", "claimed_at", "id"],
    )

    op.create_table(
        "sponsor_notification_deliveries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "campaign_id",
            sa.Integer(),
            sa.ForeignKey("sponsor_notification_campaigns.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("delivery_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivery_failed", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "campaign_id",
            "user_id",
            name="uq_sponsor_notification_delivery_campaign_user",
        ),
    )
    op.create_index(
        "ix_sponsor_notification_deliveries_campaign_user",
        "sponsor_notification_deliveries",
        ["campaign_id", "user_id"],
    )

    op.create_table(
        "sponsor_subscription_rewards",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sponsor_chat_id", sa.String(length=128), nullable=False),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reward_amount", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "reward_amount > 0",
            name="ck_sponsor_subscription_reward_positive",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "sponsor_chat_id",
            "user_id",
            name="uq_sponsor_subscription_reward_channel_user",
        ),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_sponsor_subscription_reward_idempotency",
        ),
    )
    op.create_index(
        "ix_sponsor_subscription_rewards_user",
        "sponsor_subscription_rewards",
        ["user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sponsor_subscription_rewards_user",
        table_name="sponsor_subscription_rewards",
    )
    op.drop_table("sponsor_subscription_rewards")
    op.drop_index(
        "ix_sponsor_notification_deliveries_campaign_user",
        table_name="sponsor_notification_deliveries",
    )
    op.drop_table("sponsor_notification_deliveries")
    op.drop_index(
        "ix_sponsor_notification_campaigns_pending",
        table_name="sponsor_notification_campaigns",
    )
    op.drop_table("sponsor_notification_campaigns")
