"""Track payment refunds and paid circle purchases.

Revision ID: 0004_economy_payments
Revises: 0003_sponsor_channels
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa


revision = "0004_economy_payments"
down_revision = "0003_sponsor_channels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payments",
        sa.Column("status", sa.String(length=16), server_default="completed", nullable=False),
    )
    op.add_column(
        "payments",
        sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "premium_subscriptions",
        sa.Column("payment_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "premium_subscriptions",
        sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_premium_subscriptions_user_id", "premium_subscriptions", ["user_id"]
    )
    op.create_unique_constraint(
        "uq_premium_subscriptions_payment_id",
        "premium_subscriptions",
        ["payment_id"],
    )
    op.create_foreign_key(
        "fk_premium_subscriptions_payment_id_payments",
        "premium_subscriptions",
        "payments",
        ["payment_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "videocircle_purchases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("buyer_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("creator_amount", sa.Integer(), nullable=False),
        sa.Column("commission_amount", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["buyer_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["videocircle_id"], ["videocircles.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "amount > 0 AND creator_amount >= 0 AND commission_amount >= 0 "
            "AND creator_amount + commission_amount = amount",
            name="ck_circle_purchase_amounts",
        ),
        sa.UniqueConstraint(
            "buyer_id",
            "videocircle_id",
            name="uq_circle_purchase_buyer_circle",
        ),
    )
    op.create_index(
        "ix_videocircle_purchases_buyer_id", "videocircle_purchases", ["buyer_id"]
    )
    op.create_index(
        "ix_videocircle_purchases_author_id", "videocircle_purchases", ["author_id"]
    )
    op.create_index(
        "ix_videocircle_purchases_videocircle_id",
        "videocircle_purchases",
        ["videocircle_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_videocircle_purchases_videocircle_id", table_name="videocircle_purchases"
    )
    op.drop_index(
        "ix_videocircle_purchases_author_id", table_name="videocircle_purchases"
    )
    op.drop_index(
        "ix_videocircle_purchases_buyer_id", table_name="videocircle_purchases"
    )
    op.drop_table("videocircle_purchases")

    op.drop_constraint(
        "fk_premium_subscriptions_payment_id_payments",
        "premium_subscriptions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_premium_subscriptions_payment_id",
        "premium_subscriptions",
        type_="unique",
    )
    op.drop_index(
        "ix_premium_subscriptions_user_id", table_name="premium_subscriptions"
    )
    op.drop_column("premium_subscriptions", "refunded_at")
    op.drop_column("premium_subscriptions", "payment_id")
    op.drop_column("payments", "refunded_at")
    op.drop_column("payments", "status")
