"""Merge currency and marketplace migrations.

Revision ID: 0009_merge_currency_marketplace
Revises: 0008_author_profiles_marketplace, 0008_currency_bigint_feed
"""

revision = "0009_merge_currency_marketplace"
down_revision = (
    "0008_author_profiles_marketplace",
    "0008_currency_bigint_feed",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
