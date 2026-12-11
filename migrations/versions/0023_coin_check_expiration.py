"""Track remaining promotional check credits and expire them after two hours.

Revision ID: 0023_coin_check_expiration
Revises: 0022_coin_checks
"""
from alembic import op
import sqlalchemy as sa


revision = "0023_coin_check_expiration"
down_revision = "0022_coin_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "coin_check_redemptions",
        sa.Column("remaining_amount", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "coin_check_redemptions",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Older releases did not track spending by source. Treat historical
    # redemptions as grandfathered instead of expiring coins that may already
    # have been spent (which could otherwise debit unrelated purchased/referral
    # balance). Exact two-hour accounting starts with redemptions after upgrade.
    op.execute(
        """
        UPDATE coin_check_redemptions
        SET remaining_amount = 0,
            expires_at = redeemed_at + INTERVAL '2 hours'
        """
    )
    op.alter_column("coin_check_redemptions", "remaining_amount", nullable=False)
    op.alter_column("coin_check_redemptions", "expires_at", nullable=False)
    op.create_check_constraint(
        "ck_coin_check_redemptions_remaining",
        "coin_check_redemptions",
        "remaining_amount BETWEEN 0 AND amount",
    )
    op.create_index(
        "ix_coin_check_redemptions_expiry_remaining",
        "coin_check_redemptions",
        ["expires_at", "remaining_amount"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_coin_check_redemptions_expiry_remaining",
        table_name="coin_check_redemptions",
    )
    op.drop_constraint(
        "ck_coin_check_redemptions_remaining",
        "coin_check_redemptions",
        type_="check",
    )
    op.drop_column("coin_check_redemptions", "expires_at")
    op.drop_column("coin_check_redemptions", "remaining_amount")
