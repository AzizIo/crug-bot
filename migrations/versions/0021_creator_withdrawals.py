"""Add creator withdrawal requests and reserved balance history.

Revision ID: 0021_creator_withdrawals
Revises: 0020_pending_bundle_price
"""
from alembic import op
import sqlalchemy as sa


revision = "0021_creator_withdrawals"
down_revision = "0020_pending_bundle_price"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "creator_withdrawals",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("amount_vc", sa.BigInteger(), nullable=False),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("payout_details", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("admin_id", sa.Integer(), nullable=True),
        sa.Column("admin_note", sa.String(length=256), nullable=True),
        sa.Column("paid_reference", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount_vc > 0", name="ck_creator_withdrawal_positive_amount"),
        sa.CheckConstraint(
            "status IN ('pending', 'paid', 'rejected')",
            name="ck_creator_withdrawal_status",
        ),
        sa.CheckConstraint(
            "method IN ('stars', 'ton')",
            name="ck_creator_withdrawal_method",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["admin_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_creator_withdrawals_user_id",
        "creator_withdrawals",
        ["user_id"],
    )
    op.create_index(
        "ix_creator_withdrawals_status",
        "creator_withdrawals",
        ["status"],
    )


def downgrade() -> None:
    op.drop_index("ix_creator_withdrawals_status", table_name="creator_withdrawals")
    op.drop_index("ix_creator_withdrawals_user_id", table_name="creator_withdrawals")
    op.drop_table("creator_withdrawals")
