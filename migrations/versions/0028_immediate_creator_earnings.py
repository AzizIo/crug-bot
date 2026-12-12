"""Make existing creator Stars earnings immediately available.

Revision ID: 0028_immediate_creator_earnings
Revises: 0027_creator_paid_star_ledger
"""
from alembic import op


revision = "0028_immediate_creator_earnings"
down_revision = "0027_creator_paid_star_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Preserve the ledger and all reservations/settlements. Only remove the
    # future availability timestamp from earnings that are still on hold.
    op.execute(
        """
        UPDATE creator_earning_entries
        SET available_at = CURRENT_TIMESTAMP
        WHERE available_at > CURRENT_TIMESTAMP
        """
    )


def downgrade() -> None:
    # Deliberately do not re-lock earnings that have become available or may
    # already have been paid out. Availability is a one-way policy migration.
    pass
