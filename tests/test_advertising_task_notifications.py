from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models.advertising_task_notification import (
    AdvertisingTaskNotificationCampaign,
)
from app.services import advertising_task_notifications as notifications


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
async def test_queue_advertising_task_notification_snapshots_users(monkeypatch):
    session = ScalarSession([123])

    campaign = await notifications.queue_advertising_task_notification(session, 77)

    assert isinstance(campaign, AdvertisingTaskNotificationCampaign)
    assert campaign.advertising_task_id == 77
    assert campaign.recipient_max_user_id == 123
    assert session.added == [campaign]
    assert session.flushed == 1


def test_advertising_task_notification_text_uses_requested_copy_and_escapes_content():
    text = notifications.advertising_task_notification_text(
        "News <Channel>",
        "Подпишись & получи бонус",
        25,
    )

    assert "Подпишись и получи награду!" in text
    assert "News &lt;Channel&gt;" in text
    assert "Подпишись &amp; получи бонус" in text
    assert "+25 CC" in text


def test_advertising_task_notification_keyboard_has_sponsor_and_reward_buttons():
    keyboard = notifications.advertising_task_notification_keyboard(
        task_id=1234,
        title="Example Channel",
        url="https://t.me/example_channel",
        reward_amount=25,
    )
    subscribe, verify = [row[0] for row in keyboard.inline_keyboard]

    assert subscribe.url == "https://t.me/example_channel"
    assert "Example Channel" in subscribe.text
    assert verify.callback_data == "ads:checkid:1234"
    assert "+25 CC" in verify.text
    assert len(verify.callback_data.encode("utf-8")) <= 64


@pytest.mark.asyncio
async def test_send_one_sends_task_notification_and_finishes_delivery(monkeypatch):
    bot = SimpleNamespace(send_message=AsyncMock())
    finish = AsyncMock()
    monkeypatch.setattr(notifications, "_finish_delivery", finish)

    delivered = await notifications._send_one(
        bot,
        campaign_id=9,
        user_id=11,
        telegram_id=111,
        task_id=22,
        title="Sponsor Channel",
        description="Подпишись на канал",
        url="https://t.me/example",
        reward_amount=15,
    )

    assert delivered is True
    bot.send_message.assert_awaited_once()
    args = bot.send_message.await_args.kwargs
    assert args["chat_id"] if "chat_id" in args else bot.send_message.await_args.args[0] == 111
    assert "Подпишись и получи награду!" in bot.send_message.await_args.args[1]
    buttons = [
        button
        for row in args["reply_markup"].inline_keyboard
        for button in row
    ]
    assert any(button.url == "https://t.me/example" for button in buttons)
    assert any(button.callback_data == "ads:checkid:22" for button in buttons)
    finish.assert_awaited_once_with(
        campaign_id=9,
        user_id=11,
        delivered=True,
    )
