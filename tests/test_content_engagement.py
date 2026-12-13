from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.models.content_engagement import (
    CircleCategoryVote,
    ContentNotificationCampaign,
    ContentNotificationEvent,
    FreeViewGrant,
)
from app.services.content_categories import (
    category_vote_options,
    get_circle_category,
    vote_circle_category,
)
from app.services.content_notifications import (
    CAMPAIGN_THRESHOLDS,
    new_content_notification_keyboard,
    new_content_notification_text,
    finalize_published_circle_batch,
    register_published_circle,
)


class ScalarResults:
    def __init__(self, values):
        self.values = values

    def all(self):
        return list(self.values)


class CampaignSession:
    def __init__(self, *, scalar_values, pending_events=()):
        self.scalar_values = list(scalar_values)
        self.pending_events = list(pending_events)
        self.added = []
        self.flushed = 0

    async def scalar(self, _statement):
        return self.scalar_values.pop(0)

    async def scalars(self, _statement):
        return ScalarResults(self.pending_events + [
            value for value in self.added
            if isinstance(value, ContentNotificationEvent)
        ])

    def add(self, value):
        self.added.append(value)
        if isinstance(value, ContentNotificationEvent) and value.id is None:
            value.id = 900
        if isinstance(value, ContentNotificationCampaign) and value.id is None:
            value.id = 901

    async def flush(self):
        self.flushed += 1


@pytest.mark.parametrize(
    ("source", "expected"),
    [("community", 10), ("admin_import", 10)],
)
def test_new_content_campaign_thresholds(source, expected):
    assert CAMPAIGN_THRESHOLDS[source] == expected


def test_campaign_notification_matches_requested_copy_and_grant_callback():
    text = new_content_notification_text()
    keyboard = new_content_notification_keyboard(123)

    assert "НОВЫЕ КРУЖКИ УЖЕ В ЛЕНТЕ!" in text
    assert "1 бесплатный просмотр" in text
    assert keyboard.inline_keyboard[0][0].text == "🎬 Смотреть бесплатно"
    assert keyboard.inline_keyboard[0][0].callback_data == "feed:free:123"


@pytest.mark.asyncio
async def test_publication_is_queued_until_ten_new_approved_user_circles():
    counter = SimpleNamespace(source="community", pending_count=0)
    pending = [SimpleNamespace(id=index) for index in range(1, 9)]
    session = CampaignSession(
        scalar_values=[counter, None],
        pending_events=pending,
    )

    campaign_id = await register_published_circle(
        session,
        10,
        source="community",
    )

    assert campaign_id is None
    assert counter.pending_count == 9
    assert len(session.added) == 1
    assert session.added[0].videocircle_id == 10
    assert session.added[0].campaign_id is None


@pytest.mark.asyncio
async def test_ten_publications_create_exactly_one_idempotent_campaign():
    counter = SimpleNamespace(source="community", pending_count=0)
    pending = [SimpleNamespace(id=index, campaign_id=None) for index in range(1, 10)]
    session = CampaignSession(
        scalar_values=[counter, None, 150, 0],
        pending_events=pending,
    )

    campaign_id = await register_published_circle(
        session,
        10,
        source="community",
    )

    campaign = next(
        item for item in session.added
        if isinstance(item, ContentNotificationCampaign)
    )
    assert campaign_id == 901
    assert campaign.circle_count == 10
    assert campaign.source == "community"
    assert campaign.recipient_max_user_id == 150
    assert campaign.idempotency_key == "community:1:900"
    assert all(item.campaign_id == campaign_id for item in pending)
    assert counter.pending_count == 0


@pytest.mark.asyncio
async def test_admin_import_waits_for_bulk_upload_completion():
    counter = SimpleNamespace(source="admin_import", pending_count=0)
    session = CampaignSession(scalar_values=[counter, None, 100])

    campaign_id = await register_published_circle(
        session,
        20,
        source="admin_import",
    )

    assert campaign_id is None
    assert counter.pending_count == 100
    assert len(session.added) == 1
    assert not any(
        isinstance(item, ContentNotificationCampaign)
        for item in session.added
    )


@pytest.mark.asyncio
async def test_admin_import_finalizes_all_one_hundred_circles_as_one_campaign():
    counter = SimpleNamespace(source="admin_import", pending_count=100)
    pending = [
        SimpleNamespace(id=index, campaign_id=None)
        for index in range(1, 101)
    ]
    session = CampaignSession(
        scalar_values=[counter, 200],
        pending_events=pending,
    )

    campaign_id, circle_count = await finalize_published_circle_batch(
        session,
        source="admin_import",
    )

    campaign = next(
        item for item in session.added
        if isinstance(item, ContentNotificationCampaign)
    )
    assert campaign_id == 901
    assert circle_count == 100
    assert campaign.circle_count == 100
    assert campaign.source == "admin_import"
    assert campaign.recipient_max_user_id == 200
    assert campaign.idempotency_key == "admin_import:1:100"
    assert all(item.campaign_id == campaign_id for item in pending)
    assert counter.pending_count == 0


@pytest.mark.asyncio
async def test_admin_import_keeps_subthreshold_circles_for_the_next_batch():
    counter = SimpleNamespace(source="admin_import", pending_count=9)
    pending = [
        SimpleNamespace(id=index, campaign_id=None)
        for index in range(1, 10)
    ]
    session = CampaignSession(
        scalar_values=[counter],
        pending_events=pending,
    )

    campaign_id, circle_count = await finalize_published_circle_batch(
        session,
        source="admin_import",
    )

    assert campaign_id is None
    assert circle_count == 9
    assert counter.pending_count == 9
    assert session.added == []


@pytest.mark.asyncio
async def test_duplicate_publication_event_does_not_create_another_campaign():
    counter = SimpleNamespace(source="community", pending_count=0)
    session = CampaignSession(scalar_values=[counter, 44])

    result = await register_published_circle(
        session,
        10,
        source="community",
    )

    assert result is None
    assert session.added == []


@pytest.mark.asyncio
async def test_viewer_vote_is_upserted_once_after_real_feed_view():
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=[99, 8, 4]),
        execute=AsyncMock(),
        flush=AsyncMock(),
    )

    await vote_circle_category(
        session,
        user_id=12,
        circle_id=77,
        category_id=4,
    )

    assert session.scalar.await_count == 3
    session.execute.assert_awaited_once()
    statement = session.execute.await_args.args[0]
    sql = str(statement.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    ))
    assert "INSERT INTO circle_category_votes" in sql
    assert "ON CONFLICT ON CONSTRAINT uq_circle_category_vote_user_circle" in sql


@pytest.mark.asyncio
async def test_author_cannot_vote_for_own_circle():
    session = SimpleNamespace(
        scalar=AsyncMock(return_value=12),
        execute=AsyncMock(),
        flush=AsyncMock(),
    )

    with pytest.raises(ValueError, match="собственного"):
        await vote_circle_category(
            session,
            user_id=12,
            circle_id=77,
            category_id=4,
        )
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_viewer_without_feed_view_cannot_vote():
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=[99, None]),
        execute=AsyncMock(),
        flush=AsyncMock(),
    )

    with pytest.raises(ValueError, match="Сначала посмотрите"):
        await vote_circle_category(
            session,
            user_id=12,
            circle_id=77,
            category_id=4,
        )
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_category_picker_requires_real_view_and_returns_current_vote():
    categories = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=[SimpleNamespace(id=77, author_id=99), 55, 2]),
        scalars=AsyncMock(return_value=ScalarResults(categories)),
    )

    options, current, has_categories = await category_vote_options(
        session,
        user_id=12,
        circle_id=77,
    )

    assert options == categories
    assert current == 2
    assert has_categories is True


@pytest.mark.asyncio
async def test_category_consensus_uses_most_voted_category():
    session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(
            first=lambda: ("Travel", "✈️", 7)
        )),
    )

    label, votes = await get_circle_category(session, 77)

    assert label == "✈️ Travel"
    assert votes == 7


def test_engagement_grants_and_votes_are_unique_per_campaign_user_and_circle():
    grant_constraints = {
        tuple(column.name for column in constraint.columns)
        for constraint in FreeViewGrant.__table__.constraints
        if getattr(constraint, "name", None) == "uq_free_view_campaign_user"
    }
    vote_constraints = {
        tuple(column.name for column in constraint.columns)
        for constraint in CircleCategoryVote.__table__.constraints
        if getattr(constraint, "name", None) == "uq_circle_category_vote_user_circle"
    }

    assert ("campaign_id", "user_id") in grant_constraints
    assert ("user_id", "videocircle_id") in vote_constraints
    event_constraints = {
        tuple(column.name for column in constraint.columns)
        for constraint in ContentNotificationEvent.__table__.constraints
        if getattr(constraint, "name", None) == "uq_content_notification_circle"
    }
    assert ("videocircle_id",) in event_constraints



def test_new_upload_flow_explains_six_cc_reward_and_viewer_categories():
    from app.handlers.publish import _upload_prompt
    from app.handlers.states import PublishCircle

    text = _upload_prompt()

    assert "+6 CC" in text
    assert "после одобрения" in text.lower()
    assert "Категорию выберут зрители после просмотра" in text
    assert not hasattr(PublishCircle, "waiting_for_category")


def test_zero_balance_feed_routes_user_to_profile_and_author_application():
    from app.handlers.feed import _insufficient_balance_keyboard

    keyboard = _insufficient_balance_keyboard()
    buttons = [
        button
        for row in keyboard.inline_keyboard
        for button in row
    ]
    profile = next(button for button in buttons if button.callback_data == "profile")

    assert "Профиль" in profile.text
    assert all(button.callback_data != "publish:start" for button in buttons)


@pytest.mark.asyncio
async def test_long_telegram_retry_after_refreshes_campaign_lease_before_expiry(monkeypatch):
    from app.services import content_notifications

    sleep_calls = []
    refresh_calls = []

    async def fake_sleep(seconds):
        sleep_calls.append(seconds)

    async def fake_refresh(campaign_id, grant_id):
        refresh_calls.append((campaign_id, grant_id))

    monkeypatch.setattr(content_notifications.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(
        content_notifications,
        "_refresh_campaign_claim",
        fake_refresh,
    )

    delay = content_notifications.CAMPAIGN_CLAIM_TTL.total_seconds() * 2 + 1
    await content_notifications._sleep_with_campaign_claim_refresh(
        campaign_id=17,
        grant_id=23,
        delay_seconds=delay,
    )

    heartbeat = content_notifications.CAMPAIGN_CLAIM_TTL.total_seconds() / 3
    assert len(sleep_calls) == 7
    assert all(0 < interval <= heartbeat for interval in sleep_calls)
    assert sum(sleep_calls) == delay
    assert refresh_calls == [(17, 23)] * 6
