"""Add limited-use promotional Circle Coin checks.

Revision ID: 0022_coin_checks
Revises: 0021_creator_withdrawals
"""
from alembic import op
import sqlalchemy as sa


revision = "0022_coin_checks"
down_revision = "0021_creator_withdrawals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "coin_checks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("max_activations", sa.Integer(), nullable=False),
        sa.Column("activations_used", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_by_telegram_id", sa.BigInteger(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("amount BETWEEN 1 AND 1000000", name="ck_coin_checks_amount"),
        sa.CheckConstraint("max_activations BETWEEN 1 AND 1000000", name="ck_coin_checks_max_activations"),
        sa.CheckConstraint("activations_used BETWEEN 0 AND max_activations", name="ck_coin_checks_activations_used"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )
    op.create_index("ix_coin_checks_code", "coin_checks", ["code"], unique=True)

    op.create_table(
        "coin_check_redemptions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("coin_check_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["coin_check_id"], ["coin_checks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("coin_check_id", "user_id", name="uq_coin_check_redemption_user"),
    )
    op.create_index("ix_coin_check_redemptions_coin_check_id", "coin_check_redemptions", ["coin_check_id"])
    op.create_index("ix_coin_check_redemptions_user_id", "coin_check_redemptions", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_coin_check_redemptions_user_id", table_name="coin_check_redemptions")
    op.drop_index("ix_coin_check_redemptions_coin_check_id", table_name="coin_check_redemptions")
    op.drop_table("coin_check_redemptions")
    op.drop_index("ix_coin_checks_code", table_name="coin_checks")
    op.drop_table("coin_checks")
