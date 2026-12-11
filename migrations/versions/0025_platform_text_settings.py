"""Add persistent text settings for administrator-managed attribution.

Revision ID: 0025_platform_text_settings
Revises: 0024_content_engagement
"""
from alembic import op
import sqlalchemy as sa


revision = "0025_platform_text_settings"
down_revision = "0024_content_engagement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_text_settings",
        sa.Column("setting_key", sa.String(length=64), primary_key=True),
        sa.Column("setting_value", sa.String(length=32), nullable=False),
        sa.Column("updated_by_telegram_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("platform_text_settings")
