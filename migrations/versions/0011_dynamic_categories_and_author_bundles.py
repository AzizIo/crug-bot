"""Use database-managed categories and author-priced bundles.

Revision ID: 0011_dynamic_categories_bundles
Revises: 0010_profile_platform
"""
from alembic import op
import sqlalchemy as sa

revision = "0011_dynamic_categories_bundles"
down_revision = "0010_profile_platform"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "content_categories",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("emoji", sa.String(length=32), server_default="", nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_content_categories_name"),
    )
    op.create_index("ix_content_categories_is_active", "content_categories", ["is_active"])
    op.execute(
        """
        INSERT INTO content_categories (name, description, emoji, sort_order, is_active)
        SELECT label, '', '', ROW_NUMBER() OVER (ORDER BY label) - 1, false
        FROM (
            SELECT DISTINCT btrim(category) AS label
            FROM videocircles
            WHERE category IS NOT NULL AND btrim(category) <> ''
        ) AS legacy_categories
        ON CONFLICT (name) DO NOTHING
        """
    )
    op.add_column(
        "videocircles",
        sa.Column("category_id", sa.Integer(), nullable=True),
    )
    op.create_index("ix_videocircles_category_id", "videocircles", ["category_id"])
    op.create_foreign_key(
        "fk_videocircles_category_id_content_categories",
        "videocircles",
        "content_categories",
        ["category_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(
        """
        UPDATE videocircles AS circle
        SET category_id = category.id
        FROM content_categories AS category
        WHERE category.name = btrim(circle.category)
        """
    )
    op.drop_index("ix_videocircles_category", table_name="videocircles")
    op.drop_column("videocircles", "category")

    op.execute("UPDATE videocircles SET is_paid = false, price = 0")
    op.alter_column("videocircles", "is_paid", server_default=sa.text("false"))
    op.alter_column("videocircles", "price", server_default="0")
    op.create_check_constraint(
        "ck_videocircles_no_individual_price",
        "videocircles",
        "is_paid = false AND price = 0",
    )

    op.create_table(
        "author_bundles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("cover_file_id", sa.String(length=256), nullable=True),
        sa.Column("price", sa.BigInteger(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("price >= 0", name="ck_author_bundles_price"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "author_id", name="uq_author_bundles_id_author"),
    )
    op.create_index("ix_author_bundles_author_id", "author_bundles", ["author_id"])

    op.create_table(
        "author_bundle_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("bundle_id", sa.Integer(), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), nullable=True),
        sa.Column("file_id", sa.String(length=256), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=True),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.ForeignKeyConstraint(["bundle_id"], ["author_bundles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["videocircle_id"], ["videocircles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("bundle_id", "videocircle_id", name="uq_author_bundle_item"),
    )
    op.create_index("ix_author_bundle_items_bundle_id", "author_bundle_items", ["bundle_id"])
    op.create_index("ix_author_bundle_items_videocircle_id", "author_bundle_items", ["videocircle_id"])

    op.create_table(
        "author_bundle_purchases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("buyer_id", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.Integer(), nullable=False),
        sa.Column("bundle_id", sa.Integer(), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("creator_amount", sa.BigInteger(), nullable=False),
        sa.Column("commission_amount", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "amount >= 0 AND creator_amount >= 0 AND commission_amount >= 0 "
            "AND creator_amount + commission_amount = amount",
            name="ck_author_bundle_purchase_amounts",
        ),
        sa.ForeignKeyConstraint(["buyer_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bundle_id"], ["author_bundles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("buyer_id", "bundle_id", name="uq_author_bundle_purchase_buyer_bundle"),
        sa.UniqueConstraint("idempotency_key", name="uq_author_bundle_purchase_idempotency"),
    )
    for column in ("buyer_id", "author_id", "bundle_id"):
        op.create_index(
            f"ix_author_bundle_purchases_{column}",
            "author_bundle_purchases",
            [column],
        )

    op.create_table(
        "author_bundle_purchase_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("purchase_id", sa.Integer(), nullable=False),
        sa.Column("videocircle_id", sa.Integer(), nullable=True),
        sa.Column("file_id", sa.String(length=256), nullable=False),
        sa.Column("title", sa.String(length=128), nullable=True),
        sa.Column("description", sa.String(length=512), nullable=True),
        sa.ForeignKeyConstraint(["purchase_id"], ["author_bundle_purchases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["videocircle_id"], ["videocircles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("purchase_id", "videocircle_id", name="uq_author_bundle_purchase_item"),
    )
    op.create_index(
        "ix_author_bundle_purchase_items_purchase_id",
        "author_bundle_purchase_items",
        ["purchase_id"],
    )
    op.create_index(
        "ix_author_bundle_purchase_items_videocircle_id",
        "author_bundle_purchase_items",
        ["videocircle_id"],
    )

    op.execute(
        """
        INSERT INTO author_bundles (author_id, name, description, cover_file_id, price)
        SELECT profile.user_id, 'Моя коллекция', '', profile.photo_file_id, profile.collection_price
        FROM creator_profiles AS profile
        WHERE profile.collection_price IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM videocircles AS circle
              WHERE circle.author_id = profile.user_id
                AND circle.status = 'approved'
                AND circle.is_moderated = true
          )
        """
    )
    op.execute(
        """
        INSERT INTO author_bundle_items (bundle_id, videocircle_id, file_id, title, description)
        SELECT bundle.id, circle.id, circle.file_id, circle.title, circle.description
        FROM author_bundles AS bundle
        JOIN videocircles AS circle ON circle.author_id = bundle.author_id
        WHERE bundle.name = 'Моя коллекция'
          AND circle.status = 'approved'
          AND circle.is_moderated = true
        """
    )


def downgrade() -> None:
    op.drop_index("ix_author_bundle_purchase_items_videocircle_id", table_name="author_bundle_purchase_items")
    op.drop_index("ix_author_bundle_purchase_items_purchase_id", table_name="author_bundle_purchase_items")
    op.drop_table("author_bundle_purchase_items")
    for column in ("bundle_id", "author_id", "buyer_id"):
        op.drop_index(f"ix_author_bundle_purchases_{column}", table_name="author_bundle_purchases")
    op.drop_table("author_bundle_purchases")
    op.drop_index("ix_author_bundle_items_videocircle_id", table_name="author_bundle_items")
    op.drop_index("ix_author_bundle_items_bundle_id", table_name="author_bundle_items")
    op.drop_table("author_bundle_items")
    op.drop_index("ix_author_bundles_author_id", table_name="author_bundles")
    op.drop_table("author_bundles")

    op.drop_constraint("ck_videocircles_no_individual_price", "videocircles", type_="check")
    op.alter_column("videocircles", "is_paid", server_default=None)
    op.alter_column("videocircles", "price", server_default=None)
    op.add_column("videocircles", sa.Column("category", sa.String(length=64), nullable=True))
    op.execute(
        """
        UPDATE videocircles AS circle
        SET category = category_row.name
        FROM content_categories AS category_row
        WHERE category_row.id = circle.category_id
        """
    )
    op.execute("UPDATE videocircles SET category = 'Разное' WHERE category IS NULL")
    op.alter_column("videocircles", "category", nullable=False)
    op.drop_constraint(
        "fk_videocircles_category_id_content_categories",
        "videocircles",
        type_="foreignkey",
    )
    op.drop_index("ix_videocircles_category_id", table_name="videocircles")
    op.drop_column("videocircles", "category_id")
    op.create_index("ix_videocircles_category", "videocircles", ["category"])
    op.drop_index("ix_content_categories_is_active", table_name="content_categories")
    op.drop_table("content_categories")
