"""Store administrator-managed Telegram Stars prices.

Revision ID: 0013_admin_star_pricing
Revises: 0012_payment_refund_recovery
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_admin_star_pricing"
down_revision = "0012_payment_refund_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_settings",
        sa.Column("setting_key", sa.String(length=64), primary_key=True),
        sa.Column("setting_value", sa.BigInteger(), nullable=False),
        sa.Column("updated_by_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "setting_value > 0",
            name="ck_platform_setting_positive",
        ),
    )


def downgrade() -> None:
    op.drop_table("platform_settings")
