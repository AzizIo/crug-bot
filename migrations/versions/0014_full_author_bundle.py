"""Represent one automatic full collection per author.

Revision ID: 0014_full_author_bundle
Revises: 0013_admin_star_pricing
"""
from alembic import op
import sqlalchemy as sa


revision = "0014_full_author_bundle"
down_revision = "0013_admin_star_pricing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "author_bundles",
        sa.Column(
            "is_full_collection",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )

    # Keep one existing bundle per author as the canonical full collection.
    # Existing purchase rows and their purchase-item snapshots are untouched.
    op.execute(
        """
        WITH ranked AS (
            SELECT
                id,
                ROW_NUMBER() OVER (
                    PARTITION BY author_id
                    ORDER BY
                        CASE WHEN name = 'Моя коллекция' THEN 0 ELSE 1 END,
                        is_active DESC,
                        created_at ASC,
                        id ASC
                ) AS position
            FROM author_bundles
        )
        UPDATE author_bundles AS bundle
        SET is_full_collection = true
        FROM ranked
        WHERE ranked.id = bundle.id
          AND ranked.position = 1
        """
    )

    # Create a canonical collection for authors with approved content but no
    # pre-existing bundle. A previously configured profile price is retained;
    # otherwise the collection starts disabled until the author sets a price.
    op.execute(
        """
        INSERT INTO author_bundles (
            author_id,
            name,
            description,
            cover_file_id,
            price,
            is_active,
            is_full_collection
        )
        SELECT
            profile.user_id,
            'Полная коллекция',
            '',
            profile.photo_file_id,
            COALESCE(profile.collection_price, 0),
            profile.collection_price IS NOT NULL,
            true
        FROM creator_profiles AS profile
        WHERE EXISTS (
            SELECT 1
            FROM videocircles AS circle
            WHERE circle.author_id = profile.user_id
              AND circle.status = 'approved'
              AND circle.is_moderated = true
        )
          AND NOT EXISTS (
            SELECT 1
            FROM author_bundles AS bundle
            WHERE bundle.author_id = profile.user_id
              AND bundle.is_full_collection = true
          )
        """
    )

    op.create_index(
        "uq_author_bundle_full_collection_author",
        "author_bundles",
        ["author_id"],
        unique=True,
        postgresql_where=sa.text("is_full_collection IS TRUE"),
    )


def downgrade() -> None:
    # Preserve canonical bundle and purchase data. Removing the marker makes
    # the rows compatible with the previous multi-bundle application version.
    op.drop_index(
        "uq_author_bundle_full_collection_author",
        table_name="author_bundles",
    )
    op.drop_column("author_bundles", "is_full_collection")
