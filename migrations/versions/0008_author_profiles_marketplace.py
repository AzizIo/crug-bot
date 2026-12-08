"""Add creator profiles and marketplace purchases.

Revision ID: 0008_author_profiles_marketplace
Revises: 0007_feed_random_key
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_author_profiles_marketplace"
down_revision = "0007_feed_random_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("favorites")

    op.create_table(
        "creator_profiles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("nickname", sa.String(length=32), nullable=False),
        sa.Column("photo_file_id", sa.String(length=256), nullable=True),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("is_hidden", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("allow_contact_purchase", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(nickname) BETWEEN 2 AND 32", name="ck_creator_profile_nickname"),
        sa.CheckConstraint("char_length(description) <= 300", name="ck_creator_profile_description"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_creator_profiles_user_id"),
    )
    op.create_index("ix_creator_profiles_user_id", "creator_profiles", ["user_id"], unique=True)

    op.execute("""
        INSERT INTO creator_profiles (user_id, nickname, description)
        SELECT normalized_users.id,
               CASE
                   WHEN char_length(normalized_users.nickname) < 2 THEN 'Автор'
                   ELSE normalized_users.nickname
               END,
               ''
        FROM (
            SELECT id,
                   LEFT(REGEXP_REPLACE(
                       COALESCE(NULLIF(full_name, ''), 'Автор ' || telegram_id::text),
                       '[<>@/\\n\\r]', '', 'g'
                   ), 32) AS nickname
            FROM users
        ) AS normalized_users
        WHERE NOT EXISTS (
            SELECT 1
            FROM creator_profiles cp
            WHERE cp.user_id = normalized_users.id
        )
    """)
    op.execute("UPDATE creator_profiles SET nickname = 'Автор' WHERE char_length(nickname) < 2")

    op.create_table(
        "creator_collection_purchases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("buyer_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("creator_amount", sa.Integer(), nullable=False),
        sa.Column("commission_amount", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("amount > 0 AND creator_amount >= 0 AND commission_amount >= 0 AND creator_amount + commission_amount = amount", name="ck_collection_purchase_amounts"),
        sa.ForeignKeyConstraint(["buyer_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_collection_purchase_idempotency"),
    )
    op.create_index("ix_creator_collection_purchases_buyer_id", "creator_collection_purchases", ["buyer_id"])
    op.create_index("ix_creator_collection_purchases_author_id", "creator_collection_purchases", ["author_id"])

    op.create_table(
        "creator_collection_purchase_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("purchase_id", sa.Integer(), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["purchase_id"], ["creator_collection_purchases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["videocircle_id"], ["videocircles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("purchase_id", "videocircle_id", name="uq_collection_purchase_item"),
    )
    op.create_index("ix_creator_collection_purchase_items_purchase_id", "creator_collection_purchase_items", ["purchase_id"])
    op.create_index("ix_creator_collection_purchase_items_videocircle_id", "creator_collection_purchase_items", ["videocircle_id"])

    op.create_table(
        "creator_contact_purchases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("buyer_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("creator_amount", sa.Integer(), nullable=False),
        sa.Column("commission_amount", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("amount > 0 AND creator_amount >= 0 AND commission_amount >= 0 AND creator_amount + commission_amount = amount", name="ck_contact_purchase_amounts"),
        sa.ForeignKeyConstraint(["buyer_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("buyer_id", "author_id", name="uq_creator_contact_buyer_author"),
        sa.UniqueConstraint("idempotency_key", name="uq_contact_purchase_idempotency"),
    )
    op.create_index("ix_creator_contact_purchases_buyer_id", "creator_contact_purchases", ["buyer_id"])
    op.create_index("ix_creator_contact_purchases_author_id", "creator_contact_purchases", ["author_id"])


def downgrade() -> None:
    op.drop_index("ix_creator_contact_purchases_author_id", table_name="creator_contact_purchases")
    op.drop_index("ix_creator_contact_purchases_buyer_id", table_name="creator_contact_purchases")
    op.drop_table("creator_contact_purchases")
    op.drop_index("ix_creator_collection_purchase_items_videocircle_id", table_name="creator_collection_purchase_items")
    op.drop_index("ix_creator_collection_purchase_items_purchase_id", table_name="creator_collection_purchase_items")
    op.drop_table("creator_collection_purchase_items")
    op.drop_index("ix_creator_collection_purchases_author_id", table_name="creator_collection_purchases")
    op.drop_index("ix_creator_collection_purchases_buyer_id", table_name="creator_collection_purchases")
    op.drop_table("creator_collection_purchases")
    op.drop_index("ix_creator_profiles_user_id", table_name="creator_profiles")
    op.drop_table("creator_profiles")

    op.create_table(
        "favorites",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["videocircle_id"], ["videocircles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "videocircle_id", name="uq_favorites_user_circle"),
    )
