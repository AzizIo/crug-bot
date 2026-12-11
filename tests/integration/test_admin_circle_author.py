import pytest
from sqlalchemy import select

from app.models.admin_circle_author_purchase import AdminCircleAuthorPurchase
from app.models.user import User
from app.services.marketplace import purchase_admin_circle_author_contact


@pytest.mark.asyncio
async def test_admin_author_reveal_locks_only_videocircle_row_on_postgres(
    pg_db,
    monkeypatch,
):
    buyer_id = await pg_db.create_user(balance=100)
    admin_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(admin_id, is_anonymous=True)

    async with pg_db.sessions() as session:
        admin = await session.get(User, admin_id)
        admin_telegram_id = admin.telegram_id

    monkeypatch.setenv("ADMIN_IDS", str(admin_telegram_id))

    # This executes the ORM entity query against PostgreSQL. VideoCircle has a
    # joined nullable category relationship, so an unqualified FOR UPDATE
    # would fail here with "cannot be applied to the nullable side of an outer join".
    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        purchase, username, created = await purchase_admin_circle_author_contact(
            session,
            buyer,
            admin_id,
            circle_id,
            "global_author",
        )
        assert created is True
        assert username == "global_author"
        assert purchase.videocircle_id == circle_id
        assert purchase.amount == 30

    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        purchase, username, created = await purchase_admin_circle_author_contact(
            session,
            buyer,
            admin_id,
            circle_id,
            "renamed_global_author",
        )
        assert created is False
        assert username == "renamed_global_author"
        assert purchase.username == "renamed_global_author"

    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        purchase_count = await session.scalar(
            select(AdminCircleAuthorPurchase.id).where(
                AdminCircleAuthorPurchase.buyer_id == buyer_id,
                AdminCircleAuthorPurchase.videocircle_id == circle_id,
            )
        )

    assert buyer.balance == 70
    assert purchase_count is not None
