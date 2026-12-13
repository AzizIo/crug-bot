import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.models.user import User
from app.models.content_engagement import (
    CircleCategoryVote,
    ContentNotificationCampaign,
    ContentNotificationEvent,
    FreeViewGrant,
)
from app.services.content_categories import get_circle_category, vote_circle_category
from app.services.content_notifications import (
    dispatch_one_content_campaign,
    finalize_published_circle_batch,
    register_published_circle,
)


@pytest.mark.asyncio
async def test_ten_approved_circles_create_campaign_and_deliver_one_grant_per_user(
    pg_db,
    monkeypatch,
):
    author_id = await pg_db.create_user()
    recipient_ids = [await pg_db.create_user(), await pg_db.create_user()]
    async with pg_db.sessions() as session:
        expected_recipient_ids = set((await session.scalars(
            select(User.id).where(
                User.is_blocked.is_(False),
                User.disable_new_circle_notifications.is_(False),
            )
        )).all())
    circle_ids = [await pg_db.create_circle(author_id) for _ in range(10)]

    campaign_id = None
    for index, circle_id in enumerate(circle_ids):
        async with pg_db.sessions.begin() as session:
            created_id = await register_published_circle(
                session, circle_id, source="community"
            )
        if index < 9:
            assert created_id is None
        else:
            campaign_id = created_id

    assert campaign_id is not None
    async with pg_db.sessions.begin() as session:
        duplicate = await register_published_circle(
            session, circle_ids[-1], source="community"
        )
    assert duplicate is None

    class Bot:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, reply_markup=None):
            self.sent.append((chat_id, text, reply_markup))

    from app.services import content_notifications

    monkeypatch.setattr(content_notifications, "AsyncSessionLocal", pg_db.sessions)
    bot = Bot()
    stats = await dispatch_one_content_campaign(bot)

    expected_count = len(expected_recipient_ids)
    assert stats == {
        "delivered": expected_count,
        "failed": 0,
        "processed": expected_count,
    }
    assert len(bot.sent) == expected_count
    assert all("1 бесплатный просмотр" in item[1] for item in bot.sent)
    assert all(
        item[2].inline_keyboard[0][0].callback_data.startswith("feed:free:")
        for item in bot.sent
    )

    async with pg_db.sessions() as session:
        campaign = await session.get(ContentNotificationCampaign, campaign_id)
        event_count = await session.scalar(
            select(func.count()).select_from(ContentNotificationEvent).where(
                ContentNotificationEvent.campaign_id == campaign_id
            )
        )
        grants = list((await session.scalars(
            select(FreeViewGrant).where(
                FreeViewGrant.campaign_id == campaign_id
            )
        )).all())

    assert campaign.completed_at is not None
    assert campaign.delivered_count == expected_count
    assert event_count == 10
    assert len(grants) == expected_count
    assert all(grant.sent_at is not None for grant in grants)
    assert {grant.user_id for grant in grants} == expected_recipient_ids

    async with pg_db.sessions.begin() as session:
        await session.execute(
            delete(FreeViewGrant).where(FreeViewGrant.campaign_id == campaign_id)
        )
        await session.execute(
            delete(ContentNotificationCampaign).where(
                ContentNotificationCampaign.id == campaign_id
            )
        )


@pytest.mark.asyncio
async def test_one_hundred_admin_imported_circles_create_one_campaign_and_one_free_grant_per_user(
    pg_db,
    monkeypatch,
):
    author_id = await pg_db.create_user()
    recipient_ids = [await pg_db.create_user(), await pg_db.create_user()]
    circle_ids = [await pg_db.create_circle(author_id) for _ in range(100)]

    # The importer commits each Telegram video separately, but none of those
    # per-circle commits may create a threshold campaign on its own.
    for circle_id in circle_ids:
        async with pg_db.sessions.begin() as session:
            campaign_id = await register_published_circle(
                session,
                circle_id,
                source="admin_import",
            )
        assert campaign_id is None

    async with pg_db.sessions() as session:
        expected_recipient_ids = set((await session.scalars(
            select(User.id).where(
                User.is_blocked.is_(False),
                User.disable_new_circle_notifications.is_(False),
            )
        )).all())

    async with pg_db.sessions.begin() as session:
        campaign_id, circle_count = await finalize_published_circle_batch(
            session,
            source="admin_import",
        )

    assert campaign_id is not None
    assert circle_count == 100

    class Bot:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, reply_markup=None):
            self.sent.append((chat_id, text, reply_markup))

    from app.services import content_notifications

    monkeypatch.setattr(content_notifications, "AsyncSessionLocal", pg_db.sessions)
    bot = Bot()
    stats = await dispatch_one_content_campaign(bot)

    expected_count = len(expected_recipient_ids)
    assert stats == {
        "delivered": expected_count,
        "failed": 0,
        "processed": expected_count,
    }
    assert len(bot.sent) == expected_count
    assert all("1 бесплатный просмотр" in item[1] for item in bot.sent)

    async with pg_db.sessions() as session:
        campaign = await session.get(ContentNotificationCampaign, campaign_id)
        event_count = await session.scalar(
            select(func.count()).select_from(ContentNotificationEvent).where(
                ContentNotificationEvent.campaign_id == campaign_id
            )
        )
        grants = list((await session.scalars(
            select(FreeViewGrant).where(
                FreeViewGrant.campaign_id == campaign_id
            )
        )).all())
        total_admin_campaigns = await session.scalar(
            select(func.count()).select_from(ContentNotificationCampaign).where(
                ContentNotificationCampaign.source == "admin_import"
            )
        )

    assert total_admin_campaigns == 1
    assert campaign.circle_count == 100
    assert campaign.completed_at is not None
    assert event_count == 100
    assert len(grants) == expected_count
    assert all(grant.sent_at is not None for grant in grants)
    assert {grant.user_id for grant in grants} == expected_recipient_ids

    async with pg_db.sessions.begin() as session:
        await session.execute(
            delete(FreeViewGrant).where(FreeViewGrant.campaign_id == campaign_id)
        )
        await session.execute(
            delete(ContentNotificationCampaign).where(
                ContentNotificationCampaign.id == campaign_id
            )
        )


@pytest.mark.asyncio
async def test_category_votes_require_a_view_and_are_one_per_user_circle(pg_db):
    author_id = await pg_db.create_user()
    viewer_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)
    first_category_id = await pg_db.create_category(name="Travel vote")
    second_category_id = await pg_db.create_category(name="Music vote")

    async with pg_db.sessions.begin() as session:
        with pytest.raises(ValueError, match="Сначала посмотрите"):
            await vote_circle_category(
                session,
                user_id=viewer_id,
                circle_id=circle_id,
                category_id=first_category_id,
            )

    await pg_db.add_view(viewer_id, circle_id)
    async with pg_db.sessions.begin() as session:
        await vote_circle_category(
            session,
            user_id=viewer_id,
            circle_id=circle_id,
            category_id=first_category_id,
        )
    async with pg_db.sessions.begin() as session:
        await vote_circle_category(
            session,
            user_id=viewer_id,
            circle_id=circle_id,
            category_id=second_category_id,
        )

    async with pg_db.sessions() as session:
        count = await session.scalar(
            select(func.count()).select_from(CircleCategoryVote).where(
                CircleCategoryVote.user_id == viewer_id,
                CircleCategoryVote.videocircle_id == circle_id,
            )
        )
        vote = await session.scalar(
            select(CircleCategoryVote).where(
                CircleCategoryVote.user_id == viewer_id,
                CircleCategoryVote.videocircle_id == circle_id,
            )
        )
        label, votes = await get_circle_category(session, circle_id)

    assert count == 1
    assert vote.category_id == second_category_id
    assert label == "🎬 Music vote"
    assert votes == 1

    async with pg_db.sessions.begin() as session:
        with pytest.raises(ValueError, match="собственного"):
            await vote_circle_category(
                session,
                user_id=author_id,
                circle_id=circle_id,
                category_id=first_category_id,
            )


@pytest.mark.asyncio
async def test_grant_unique_constraint_prevents_second_entitlement(pg_db):
    user_id = await pg_db.create_user()
    other_user_id = await pg_db.create_user()
    author_id = await pg_db.create_user()
    circles = [await pg_db.create_circle(author_id) for _ in range(10)]
    campaign_id = None

    for circle_id in circles:
        async with pg_db.sessions.begin() as session:
            campaign_id = await register_published_circle(
                session, circle_id, source="community"
            ) or campaign_id

    assert campaign_id is not None
    try:
        async with pg_db.sessions.begin() as session:
            session.add(FreeViewGrant(campaign_id=campaign_id, user_id=user_id))
        with pytest.raises(IntegrityError):
            async with pg_db.sessions.begin() as session:
                session.add(FreeViewGrant(campaign_id=campaign_id, user_id=user_id))
                await session.flush()
        async with pg_db.sessions.begin() as session:
            session.add(
                FreeViewGrant(campaign_id=campaign_id, user_id=other_user_id)
            )
    finally:
        async with pg_db.sessions.begin() as session:
            await session.execute(
                delete(FreeViewGrant).where(FreeViewGrant.campaign_id == campaign_id)
            )
            await session.execute(
                delete(ContentNotificationCampaign).where(
                    ContentNotificationCampaign.id == campaign_id
                )
            )
