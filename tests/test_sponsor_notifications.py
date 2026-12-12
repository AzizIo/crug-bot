from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.sponsor import SponsorChannel, SponsorNotificationCampaign, SponsorSubscriptionReward
from app.services import sponsor_notifications


class ScalarSession:
    def __init__(self, scalar_values=()):
        self.scalar_values = list(scalar_values)
        self.added = []
        self.flushed = 0

    async def scalar(self, _statement):
        return self.scalar_values.pop(0)

    def add(self, item):
        self.added.append(item)

    async def flush(self):
        self.flushed += 1


@pytest.mark.asyncio
async def test_queue_sponsor_notification_snapshots_registered_users():
    session = ScalarSession([87])

    campaign = await sponsor_notifications.queue_sponsor_notification(session, 5)

    assert isinstance(campaign, SponsorNotificationCampaign)
    assert campaign.sponsor_channel_id == 5
    assert campaign.recipient_max_user_id == 87
    assert session.added == [campaign]
    assert session.flushed == 1


def test_sponsor_notification_has_join_and_reward_check_buttons():
    keyboard = sponsor_notifications.sponsor_notification_keyboard(
        7,
        "https://t.me/example_sponsor",
    )

    join_button, reward_button = [row[0] for row in keyboard.inline_keyboard]
    assert join_button.url == "https://t.me/example_sponsor"
    assert reward_button.callback_data == "sponsor:reward:check:7"
    assert "+1 CC" in reward_button.text
    assert "+1 CC" in sponsor_notifications.sponsor_notification_text("Sponsor")


@pytest.mark.asyncio
async def test_verified_sponsor_subscription_awards_one_cc_idempotently(monkeypatch):
    user = SimpleNamespace(id=12, telegram_id=123)
    sponsor = SponsorChannel(
        id=7,
        chat_id="-100555",
        invite_url="https://t.me/example_sponsor",
        title="Sponsor",
    )
    session = ScalarSession([user, sponsor, None])
    change_balance = AsyncMock()
    monkeypatch.setattr(sponsor_notifications, "change_balance", change_balance)

    created = await sponsor_notifications.award_sponsor_subscription_reward(
        session,
        telegram_id=123,
        sponsor_channel_id=7,
    )

    assert created is True
    reward = next(item for item in session.added if isinstance(item, SponsorSubscriptionReward))
    assert reward.sponsor_chat_id == "-100555"
    assert reward.user_id == 12
    assert reward.reward_amount == 1
    assert reward.idempotency_key == "sponsor-subscription:-100555:12"
    change_balance.assert_awaited_once_with(
        session,
        user,
        1,
        "sponsor_subscription",
        "Награда за подписку на канал спонсора",
        idempotency_key="sponsor-subscription:-100555:12",
    )


@pytest.mark.asyncio
async def test_sponsor_subscription_reward_cannot_be_claimed_twice(monkeypatch):
    user = SimpleNamespace(id=12, telegram_id=123)
    sponsor = SponsorChannel(
        id=7,
        chat_id="-100555",
        invite_url="https://t.me/example_sponsor",
        title="Sponsor",
    )
    session = ScalarSession([user, sponsor, 99])
    change_balance = AsyncMock()
    monkeypatch.setattr(sponsor_notifications, "change_balance", change_balance)

    created = await sponsor_notifications.award_sponsor_subscription_reward(
        session,
        telegram_id=123,
        sponsor_channel_id=7,
    )

    assert created is False
    assert session.added == []
    change_balance.assert_not_awaited()
