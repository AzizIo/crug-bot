"""Complete creator profiles and platform retention models.

Revision ID: 0010_profile_platform
Revises: 0009_merge_currency_marketplace
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_profile_platform"
down_revision = "0009_merge_currency_marketplace"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("disable_ads", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    op.add_column("users", sa.Column("referral_rewarded_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE users AS referred "
        "SET referral_rewarded_at = referred.created_at "
        "WHERE referred.referrer_id IS NOT NULL AND EXISTS ("
        "SELECT 1 FROM transactions AS reward "
        "WHERE reward.user_id = referred.referrer_id "
        "AND reward.idempotency_key = 'referral:' || referred.id::text"
        ")"
    )
    op.create_table(
        "first_purchase_campaigns",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("percent", sa.Integer(), nullable=False),
        sa.Column("duration_hours", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("percent BETWEEN 1 AND 1000", name="ck_first_purchase_campaign_percent"),
        sa.CheckConstraint("duration_hours BETWEEN 1 AND 720", name="ck_first_purchase_campaign_duration"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_first_purchase_campaigns_expires_at", "first_purchase_campaigns", ["expires_at"])
    op.create_index("ix_first_purchase_campaigns_is_active", "first_purchase_campaigns", ["is_active"])

    op.create_table(
        "first_purchase_bonus_grants",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("payment_id", sa.Integer(), nullable=True),
        sa.Column("campaign_id", sa.Integer(), nullable=True),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["campaign_id"], ["first_purchase_campaigns.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_first_purchase_bonus_user"),
        sa.UniqueConstraint("payment_id", name="uq_first_purchase_bonus_payment"),
        sa.UniqueConstraint("idempotency_key", name="uq_first_purchase_bonus_idempotency"),
    )
    op.execute(
        "INSERT INTO first_purchase_bonus_grants "
        "(user_id, payment_id, campaign_id, amount, idempotency_key, created_at) "
        "SELECT reward.user_id, payment.id, NULL, reward.amount, "
        "reward.idempotency_key, reward.created_at "
        "FROM transactions AS reward "
        "LEFT JOIN payments AS payment ON payment.telegram_charge_id = "
        "split_part(reward.idempotency_key, ':', 2) "
        "WHERE reward.type = 'first_purchase_bonus' "
        "ON CONFLICT DO NOTHING"
    )

    op.drop_constraint("ck_collection_purchase_amounts", "creator_collection_purchases", type_="check")
    op.create_check_constraint(
        "ck_collection_purchase_amounts",
        "creator_collection_purchases",
        "amount >= 0 AND creator_amount >= 0 AND commission_amount >= 0 AND creator_amount + commission_amount = amount",
    )

    op.add_column("creator_profiles", sa.Column("collection_price", sa.Integer(), nullable=True))
    op.add_column("creator_profiles", sa.Column("moderation_status", sa.String(length=16), server_default="approved", nullable=False))
    op.add_column("creator_profiles", sa.Column("has_approved_version", sa.Boolean(), server_default=sa.true(), nullable=False))
    op.alter_column("creator_profiles", "has_approved_version", server_default=sa.false())
    op.add_column("creator_profiles", sa.Column("moderation_note", sa.String(length=300), nullable=True))
    op.add_column("creator_profiles", sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("creator_profiles", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("creator_profiles", sa.Column("pending_nickname", sa.String(length=32), nullable=True))
    op.add_column("creator_profiles", sa.Column("pending_description", sa.String(length=300), nullable=True))
    op.add_column("creator_profiles", sa.Column("pending_photo_file_id", sa.String(length=256), nullable=True))
    op.create_check_constraint("ck_creator_profile_collection_price", "creator_profiles", "collection_price IS NULL OR collection_price >= 0")
    op.create_check_constraint("ck_creator_profile_moderation_status", "creator_profiles", "moderation_status IN ('draft', 'pending', 'approved', 'rejected', 'suspended')")
    op.create_index("ix_creator_profiles_moderation_status", "creator_profiles", ["moderation_status"], unique=False)

    op.create_table(
        "profile_moderation_decisions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("from_status", sa.String(length=16), nullable=False),
        sa.Column("to_status", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["creator_profiles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "profile_views",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("viewer_id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["viewer_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["profile_id"], ["creator_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("viewer_id", "profile_id", name="uq_profile_view"),
    )

    op.create_table(
        "profile_complaints",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("complainer_id", sa.Integer(), nullable=False),
        sa.Column("profile_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["complainer_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["profile_id"], ["creator_profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("complainer_id", "profile_id", name="uq_profile_complaint_by_user"),
    )

    op.create_table(
        "advertising_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("url", sa.String(length=512), nullable=False),
        sa.Column("channel_id", sa.String(length=128), nullable=True),
        sa.Column("reward_kind", sa.String(length=16), server_default="cc", nullable=False),
        sa.Column("reward_amount", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", name="uq_advertising_task_code"),
    )

    op.create_table(
        "advertising_task_completions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["advertising_tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "task_id", name="uq_ad_task_user"),
        sa.UniqueConstraint("idempotency_key", name="uq_ad_task_idempotency"),
    )


def downgrade() -> None:
    op.drop_table("first_purchase_bonus_grants")
    op.drop_index("ix_first_purchase_campaigns_is_active", table_name="first_purchase_campaigns")
    op.drop_index("ix_first_purchase_campaigns_expires_at", table_name="first_purchase_campaigns")
    op.drop_table("first_purchase_campaigns")
    op.drop_table("advertising_task_completions")
    op.drop_table("advertising_tasks")
    op.drop_table("profile_complaints")
    op.drop_table("profile_views")
    op.drop_table("profile_moderation_decisions")
    op.drop_index("ix_creator_profiles_moderation_status", table_name="creator_profiles")
    op.drop_constraint("ck_creator_profile_moderation_status", "creator_profiles", type_="check")
    op.drop_constraint("ck_creator_profile_collection_price", "creator_profiles", type_="check")
    op.drop_column("creator_profiles", "pending_photo_file_id")
    op.drop_column("creator_profiles", "pending_description")
    op.drop_column("creator_profiles", "pending_nickname")
    op.drop_column("creator_profiles", "reviewed_at")
    op.drop_column("creator_profiles", "submitted_at")
    op.drop_column("creator_profiles", "moderation_note")
    op.drop_column("creator_profiles", "has_approved_version")
    op.drop_column("creator_profiles", "moderation_status")
    op.drop_column("creator_profiles", "collection_price")
    op.drop_column("users", "disable_ads")
    op.drop_column("users", "referral_rewarded_at")
    op.drop_constraint("ck_collection_purchase_amounts", "creator_collection_purchases", type_="check")
    op.create_check_constraint(
        "ck_collection_purchase_amounts",
        "creator_collection_purchases",
        "amount >= 0 AND creator_amount >= 0 AND commission_amount >= 0 AND creator_amount + commission_amount = amount",
    )
