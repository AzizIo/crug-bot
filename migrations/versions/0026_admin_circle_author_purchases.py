"""Add per-circle purchases for admin-circle author reveals.

Revision ID: 0026_admin_circle_author_purchases
Revises: 0025_platform_text_settings
"""
from alembic import op
import sqlalchemy as sa


revision = "0026_admin_circle_author_purchases"
down_revision = "0025_platform_text_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_circle_author_purchases",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "buyer_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "admin_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "videocircle_id",
            sa.Integer(),
            sa.ForeignKey("videocircles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=32), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False, unique=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "buyer_id",
            "videocircle_id",
            name="uq_admin_circle_author_purchase_buyer_circle",
        ),
        sa.CheckConstraint(
            "amount > 0",
            name="ck_admin_circle_author_purchase_amount",
        ),
    )
    op.create_index(
        "ix_admin_circle_author_purchases_buyer_id",
        "admin_circle_author_purchases",
        ["buyer_id"],
    )
    op.create_index(
        "ix_admin_circle_author_purchases_admin_user_id",
        "admin_circle_author_purchases",
        ["admin_user_id"],
    )
    op.create_index(
        "ix_admin_circle_author_purchases_videocircle_id",
        "admin_circle_author_purchases",
        ["videocircle_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_admin_circle_author_purchases_videocircle_id",
        table_name="admin_circle_author_purchases",
    )
    op.drop_index(
        "ix_admin_circle_author_purchases_admin_user_id",
        table_name="admin_circle_author_purchases",
    )
    op.drop_index(
        "ix_admin_circle_author_purchases_buyer_id",
        table_name="admin_circle_author_purchases",
    )
    op.drop_table("admin_circle_author_purchases")
