"""Queue one-time broadcasts for newly created advertising tasks.

Revision ID: 0030_advertising_task_notifications
Revises: 0029_sponsor_rewards
"""
from alembic import op
import sqlalchemy as sa


revision = "0030_advertising_task_notifications"
down_revision = "0029_sponsor_rewards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "advertising_task_notification_campaigns",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "advertising_task_id",
            sa.Integer(),
            sa.ForeignKey("advertising_tasks.id", ondelete="CASCADE"),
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
            "advertising_task_id",
            name="uq_ad_task_notification_campaign_task",
        ),
    )
    op.create_index(
        "ix_ad_task_notification_campaigns_pending",
        "advertising_task_notification_campaigns",
        ["completed_at", "claimed_at", "id"],
    )

    op.create_table(
        "advertising_task_notification_deliveries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column(
            "campaign_id",
            sa.Integer(),
            sa.ForeignKey("advertising_task_notification_campaigns.id", ondelete="CASCADE"),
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
            name="uq_ad_task_notification_delivery_campaign_user",
        ),
    )
    op.create_index(
        "ix_ad_task_notification_deliveries_campaign_user",
        "advertising_task_notification_deliveries",
        ["campaign_id", "user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ad_task_notification_deliveries_campaign_user",
        table_name="advertising_task_notification_deliveries",
    )
    op.drop_table("advertising_task_notification_deliveries")
    op.drop_index(
        "ix_ad_task_notification_campaigns_pending",
        table_name="advertising_task_notification_campaigns",
    )
    op.drop_table("advertising_task_notification_campaigns")
