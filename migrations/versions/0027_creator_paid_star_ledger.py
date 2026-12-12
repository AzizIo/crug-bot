"""Track paid CC sources, creator 40/60 earnings and provider-backed Stars payouts.

Revision ID: 0027_creator_paid_star_ledger
Revises: 0026_admin_circle_reveals
"""
from alembic import op
import sqlalchemy as sa


revision = "0027_creator_paid_star_ledger"
down_revision = "0026_admin_circle_reveals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "paid_coin_lots",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("payment_id", sa.Integer(), nullable=False),
        sa.Column("total_cc", sa.BigInteger(), nullable=False),
        sa.Column("remaining_cc", sa.BigInteger(), nullable=False),
        sa.Column("total_stars_milli", sa.BigInteger(), nullable=False),
        sa.Column("remaining_stars_milli", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "total_cc > 0 AND remaining_cc >= 0 AND remaining_cc <= total_cc",
            name="ck_paid_coin_lots_cc_range",
        ),
        sa.CheckConstraint(
            "total_stars_milli > 0 AND remaining_stars_milli >= 0 "
            "AND remaining_stars_milli <= total_stars_milli",
            name="ck_paid_coin_lots_stars_range",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_id", name="uq_paid_coin_lots_payment"),
    )
    op.create_index(
        "ix_paid_coin_lots_user_created", "paid_coin_lots", ["user_id", "created_at", "id"]
    )

    op.create_table(
        "paid_coin_spends",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("transaction_id", sa.Integer(), nullable=False),
        sa.Column("lot_id", sa.Integer(), nullable=False),
        sa.Column("paid_cc", sa.BigInteger(), nullable=False),
        sa.Column("paid_stars_milli", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "paid_cc > 0 AND paid_stars_milli > 0",
            name="ck_paid_coin_spends_positive",
        ),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["lot_id"], ["paid_coin_lots.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "transaction_id", "lot_id", name="uq_paid_coin_spends_transaction_lot"
        ),
    )
    op.create_index("ix_paid_coin_spends_lot", "paid_coin_spends", ["lot_id", "id"])

    op.create_table(
        "creator_earning_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("creator_user_id", sa.Integer(), nullable=False),
        sa.Column("buyer_user_id", sa.Integer(), nullable=False),
        sa.Column("paid_coin_spend_id", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_id", sa.Integer(), nullable=False),
        sa.Column("gross_stars_milli", sa.BigInteger(), nullable=False),
        sa.Column("share_stars_milli", sa.BigInteger(), nullable=False),
        sa.Column("reserved_stars_milli", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("settled_stars_milli", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "gross_stars_milli > 0 AND share_stars_milli >= 0 "
            "AND reserved_stars_milli >= 0 AND settled_stars_milli >= 0 "
            "AND reserved_stars_milli + settled_stars_milli <= share_stars_milli",
            name="ck_creator_earning_entries_amounts",
        ),
        sa.ForeignKeyConstraint(["creator_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["buyer_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["paid_coin_spend_id"], ["paid_coin_spends.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "paid_coin_spend_id", name="uq_creator_earning_entries_paid_spend"
        ),
    )
    op.create_index(
        "ix_creator_earning_entries_creator_available",
        "creator_earning_entries",
        ["creator_user_id", "available_at", "id"],
    )

    op.create_table(
        "creator_stars_withdrawals",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("amount_stars", sa.Integer(), nullable=False),
        sa.Column("destination_username", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending", nullable=False),
        sa.Column("provider_order_id", sa.String(length=128), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("reviewed_by_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column("review_note", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "amount_stars >= 50 AND amount_stars <= 50000",
            name="ck_creator_stars_withdrawals_amount",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'paid', 'refunded', 'manual_review')",
            name="ck_creator_stars_withdrawals_status",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider_order_id", name="uq_creator_stars_withdrawals_provider_order"
        ),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_creator_stars_withdrawals_idempotency"
        ),
    )
    op.create_index(
        "ix_creator_stars_withdrawals_status_created",
        "creator_stars_withdrawals", ["status", "created_at"],
    )
    op.create_index(
        "ix_creator_stars_withdrawals_user_status",
        "creator_stars_withdrawals", ["user_id", "status"],
    )

    op.create_table(
        "creator_stars_withdrawal_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("withdrawal_id", sa.Integer(), nullable=False),
        sa.Column("earning_entry_id", sa.Integer(), nullable=False),
        sa.Column("amount_milli_stars", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "amount_milli_stars > 0", name="ck_creator_stars_withdrawal_item_amount"
        ),
        sa.ForeignKeyConstraint(
            ["withdrawal_id"], ["creator_stars_withdrawals.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["earning_entry_id"], ["creator_earning_entries.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "withdrawal_id", "earning_entry_id",
            name="uq_creator_stars_withdrawal_items_entry",
        ),
    )


def downgrade() -> None:
    op.drop_table("creator_stars_withdrawal_items")
    op.drop_index(
        "ix_creator_stars_withdrawals_user_status",
        table_name="creator_stars_withdrawals",
    )
    op.drop_index(
        "ix_creator_stars_withdrawals_status_created",
        table_name="creator_stars_withdrawals",
    )
    op.drop_table("creator_stars_withdrawals")
    op.drop_index(
        "ix_creator_earning_entries_creator_available",
        table_name="creator_earning_entries",
    )
    op.drop_table("creator_earning_entries")
    op.drop_index("ix_paid_coin_spends_lot", table_name="paid_coin_spends")
    op.drop_table("paid_coin_spends")
    op.drop_index("ix_paid_coin_lots_user_created", table_name="paid_coin_lots")
    op.drop_table("paid_coin_lots")
