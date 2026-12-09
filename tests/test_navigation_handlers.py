from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram import F
from aiogram.types import Chat, Message, User as TelegramUser
import pytest

from app.handlers import feed, premium, profiles
from app.middleware import PublishNavigationMiddleware, _PUBLISH_NAVIGATION_LABELS
from app.utils.ui import BALANCE_BUTTON_TEXT, FEED_BUTTON_TEXT, main_menu


@pytest.mark.asyncio
async def test_visible_feed_menu_button_is_handled(monkeypatch):
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
    )
    state = object()
    render_feed = AsyncMock(return_value=True)
    monkeypatch.setattr(feed, "_render_feed", render_feed)

    await feed.show_feed_from_keyboard(message, state)

    menu_labels = {
        button.text
        for row in main_menu().keyboard
        for button in row
    }
    assert FEED_BUTTON_TEXT in menu_labels
    assert FEED_BUTTON_TEXT in feed.FEED_BUTTON_LABELS
    render_feed.assert_awaited_once_with(
        message,
        123,
        "new",
        0,
        state=state,
        reset_session=True,
    )


@pytest.mark.asyncio
async def test_visible_balance_menu_button_opens_balance(monkeypatch):
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        answer=AsyncMock(),
    )
    state = object()
    monkeypatch.setattr(
        "app.handlers.feed.clear_feed_messages",
        AsyncMock(),
    )
    monkeypatch.setattr(
        premium,
        "_load_balance",
        AsyncMock(return_value=(2500, [])),
    )

    await premium.balance_from_keyboard(message, state)

    menu_labels = {
        button.text
        for row in main_menu().keyboard
        for button in row
    }
    assert BALANCE_BUTTON_TEXT in menu_labels
    message.answer.assert_awaited_once()
    text = message.answer.await_args.args[0]
    assert "2.5K Circles Coin" in text
    assert "Операций пока нет." in text


@pytest.mark.asyncio
async def test_profile_callback_sends_a_new_message_instead_of_editing_source(monkeypatch):
    profile = SimpleNamespace()
    user = SimpleNamespace(id=1, telegram_id=123, is_premium=False)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            return None

    message = SimpleNamespace(
        answer=AsyncMock(),
        edit_text=AsyncMock(side_effect=AssertionError("Must not edit the source message")),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=message,
        answer=AsyncMock(),
    )
    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    monkeypatch.setattr(
        profiles,
        "get_or_create_profile",
        AsyncMock(return_value=profile),
    )
    monkeypatch.setattr(
        profiles,
        "public_profile_text",
        AsyncMock(return_value="<b>Мой профиль</b>"),
    )

    await profiles.show_own_profile(callback)

    message.answer.assert_awaited_once()
    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("button_text", ["👤 Мой профиль", "Мой профиль"])
async def test_main_menu_profile_button_opens_own_profile(monkeypatch, button_text):
    profile = SimpleNamespace()
    user = SimpleNamespace(id=1, telegram_id=123, is_premium=False)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            return None

    message = SimpleNamespace(
        text=button_text,
        from_user=SimpleNamespace(id=123),
        answer=AsyncMock(),
    )
    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    monkeypatch.setattr(
        profiles,
        "get_or_create_profile",
        AsyncMock(return_value=profile),
    )
    monkeypatch.setattr(
        profiles,
        "public_profile_text",
        AsyncMock(return_value="<b>Мой профиль</b>"),
    )

    assert F.text.in_(profiles.OWN_PROFILE_BUTTON_LABELS).resolve(message)
    await profiles.show_own_profile_message(message)

    message.answer.assert_awaited_once()
    assert "Мой профиль" in message.answer.await_args.args[0]


def test_balance_history_escapes_transaction_descriptions():
    transaction = SimpleNamespace(
        amount=-1200,
        description="<script>",
        type="purchase",
    )

    text = premium._balance_text(0, [transaction])

    assert "−1.2K CC" in text
    assert "&lt;script&gt;" in text
    assert "<script>" not in text


@pytest.mark.parametrize("is_premium", [False, True])
def test_all_main_menu_buttons_are_navigation_labels(is_premium):
    labels = {
        button.text
        for row in main_menu(is_premium=is_premium).keyboard
        for button in row
    }

    assert labels <= _PUBLISH_NAVIGATION_LABELS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["👥 Смотреть анкеты", "🎁 Бонусы", "🔗 Пригласить друга", "👤 Мой профиль"],
)
async def test_profile_edit_state_clears_before_menu_navigation(text):
    state = SimpleNamespace(
        get_state=AsyncMock(return_value="CreatorProfileEdit:nickname"),
        clear=AsyncMock(),
    )
    handler = AsyncMock(return_value="handled")
    middleware = PublishNavigationMiddleware()
    message = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=123, type="private"),
        from_user=TelegramUser(id=123, is_bot=False, first_name="Test"),
        text=text,
    )

    result = await middleware(
        handler,
        message,
        {"state": state},
    )

    assert result == "handled"
    state.clear.assert_awaited_once()
    handler.assert_awaited_once()


@pytest.mark.asyncio
async def test_privacy_toggle_answers_callback_only_once(monkeypatch):
    profile = SimpleNamespace(allow_contact_purchase=False)
    user = SimpleNamespace(id=1)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            return None

    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )
    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    monkeypatch.setattr(
        profiles,
        "get_or_create_profile",
        AsyncMock(return_value=profile),
    )

    await profiles.privacy_toggle(callback)

    callback.answer.assert_awaited_once_with("Согласие сохранено")
    callback.message.edit_text.assert_awaited_once()
    assert profile.allow_contact_purchase is True


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [profiles.privacy, profiles.privacy_toggle])
async def test_privacy_callbacks_handle_missing_user(monkeypatch, handler):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return None

    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )
    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)

    await handler(callback)

    callback.answer.assert_awaited_once_with(
        "Сначала откройте /start",
        show_alert=True,
    )
    callback.message.edit_text.assert_not_awaited()
