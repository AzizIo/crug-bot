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
        WITH eligible AS (
            SELECT
                bundle.id,
                ROW_NUMBER() OVER (
                    PARTITION BY bundle.author_id
                    ORDER BY
                        CASE WHEN bundle.name = 'Моя коллекция' THEN 0 ELSE 1 END,
                        bundle.is_active DESC,
                        bundle.created_at ASC,
                        bundle.id ASC
                ) AS position
            FROM author_bundles AS bundle
            WHERE NOT EXISTS (
                SELECT 1
                FROM author_bundle_purchases AS purchase
                WHERE purchase.bundle_id = bundle.id
            )
        )
        UPDATE author_bundles AS bundle
        SET is_full_collection = true
        FROM eligible
        WHERE eligible.id = bundle.id
          AND eligible.position = 1
        """
    )
    op.execute(
        """
        UPDATE author_bundles AS bundle
        SET
            name = 'Полная коллекция',
            description = '',
            cover_file_id = COALESCE(profile.photo_file_id, bundle.cover_file_id)
        FROM creator_profiles AS profile
        WHERE profile.user_id = bundle.author_id
          AND bundle.is_full_collection = true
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
