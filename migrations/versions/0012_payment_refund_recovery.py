"""Persist requested Stars refund timestamps for safe manual reconciliation.

Revision ID: 0012_payment_refund_recovery
Revises: 0011_dynamic_categories_bundles
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_payment_refund_recovery"
down_revision = "0011_dynamic_categories_bundles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payments",
        sa.Column("refund_requested_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    unresolved_refunds = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM payments "
            "WHERE status IN ('refund_pending', 'refund_confirmed')"
        )
    )
    if unresolved_refunds:
        raise RuntimeError(
            "Cannot downgrade while Stars refunds require reconciliation"
        )
    op.drop_column("payments", "refund_requested_at")
