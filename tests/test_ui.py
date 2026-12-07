from aiogram.enums import ButtonStyle

from app.utils.ui import format_number, main_menu, premium_button, progress_bar


def test_format_number():
    assert format_number(999) == "999"
    assert format_number(1500) == "1.5K"
    assert format_number(2_000_000) == "2M"


def test_progress_bar():
    assert progress_bar(1, 4, 4) == "▓░░░"
    assert progress_bar(4, 4, 4) == "▓▓▓▓"


def test_main_menu_has_premium_button(monkeypatch):
    monkeypatch.delenv("PREMIUM_EMOJI_ID", raising=False)
    keyboard = main_menu(is_premium=True)
    buttons = [button for row in keyboard.keyboard for button in row]
    labels = [button.text for button in buttons]
    assert "👀 Смотреть кружки" in labels
    assert "💎 Premium активен" in labels
    premium = next(button for button in buttons if button.text == "💎 Premium активен")
    assert premium.style == ButtonStyle.SUCCESS
    assert premium.icon_custom_emoji_id is None
    assert len(keyboard.keyboard) == 4


def test_more_menu_exposes_secondary_actions():
    from app.utils.ui import more_menu

    keyboard = more_menu()
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert {"feed:popular", "referral", "menu"} <= set(callbacks)
    assert "categories" not in callbacks


def test_premium_button_uses_configured_emoji(monkeypatch):
    monkeypatch.setenv("PREMIUM_EMOJI_ID", "valid-emoji-id")
    button = premium_button("Premium", "premium")
    assert button.icon_custom_emoji_id == "valid-emoji-id"
    assert button.style == ButtonStyle.SUCCESS
    keyboard_button = next(
        button
        for row in main_menu().keyboard
        for button in row
        if button.text == "Premium"
    )
    assert keyboard_button.icon_custom_emoji_id == "valid-emoji-id"


def test_feed_keyboard_preserves_mode_within_telegram_limit():
    from app.handlers.feed import feed_keyboard

    keyboard = feed_keyboard(987654321, 99, mode="popular")
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "feed:next:99:popular" in callbacks
    assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)


def test_feed_card_sends_only_video_note_and_inline_controls():
    import asyncio
    from types import SimpleNamespace

    from app.handlers.feed import _send_circle_card

    sent = []
    state_data = {}

    class Message:
        async def answer_video_note(self, **kwargs):
            sent.append(("video_note", kwargs))
            return SimpleNamespace(message_id=123)

        async def answer(self, *args, **kwargs):
            raise AssertionError("Feed cards should not send a separate details message")

    class State:
        async def update_data(self, **kwargs):
            state_data.update(kwargs)

    circle = SimpleNamespace(
        id=1,
        file_id="file-id",
        likes=0,
        dislikes=0,
    )
    asyncio.run(
        _send_circle_card(
            Message(),
            circle,
            index=0,
            total=1,
            favorite=False,
            mode="new",
            state=State(),
        )
    )

    assert len(sent) == 1
    assert sent[0][0] == "video_note"
    assert state_data["feed_video_message_id"] == 123
    assert state_data["feed_details_message_id"] is None


def test_admin_circle_details_hide_description_and_category():
    from app.handlers.admin import _circle_details
    from app.models.videocircle import VideoCircle

    circle = VideoCircle(
        id=1,
        description="Служебное старое описание",
        category="Старая категория",
    )
    details = _circle_details(circle, "ПРОВЕРКА ПУБЛИКАЦИИ")
    assert "Служебное старое описание" not in details
    assert "Старая категория" not in details


def test_complaint_reasons_are_available_and_callback_data_fits_telegram_limit():
    from app.handlers.feed import _complaint_reason_keyboard

    keyboard = _complaint_reason_keyboard(987654321)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert {
        "complain_reason:987654321:spam",
        "complain_reason:987654321:content",
        "complain_reason:987654321:rights",
        "complain_reason:987654321:other",
        "complain_cancel",
    } <= set(callbacks)
    assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)


def test_admin_review_keyboards_offer_decisions_and_report_resolution():
    from app.handlers.admin import _complaint_keyboard, _moderation_keyboard

    moderation_callbacks = {
        button.callback_data
        for row in _moderation_keyboard(42).inline_keyboard
        for button in row
    }
    complaint_callbacks = {
        button.callback_data
        for row in _complaint_keyboard(42).inline_keyboard
        for button in row
    }
    assert {"admin:approve:42", "admin:reject:42"} <= moderation_callbacks
    assert {"admin:remove:42", "admin:dismiss:42"} <= complaint_callbacks


def test_premium_emoji_replaces_text_and_adds_keyboard_icons():
    from app.utils.premium_emoji import EMOJI_IDS, premiumize_markup, premiumize_text
    from aiogram.types import (
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        KeyboardButton,
        ReplyKeyboardMarkup,
    )

    text = premiumize_text("<b>🎬 Лента</b> · ❤️ 12")
    assert f'<tg-emoji emoji-id="{EMOJI_IDS["🎬"]}">🎬</tg-emoji>' in text
    assert f'<tg-emoji emoji-id="{EMOJI_IDS["❤️"]}">❤️</tg-emoji>' in text

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🏠 Меню", callback_data="menu")
    ]])
    updated, changed = premiumize_markup(markup)
    button = updated.inline_keyboard[0][0]
    assert changed
    assert button.text == "Меню"
    assert button.icon_custom_emoji_id == EMOJI_IDS["🏠"]

    reply_markup = ReplyKeyboardMarkup(keyboard=[[
        KeyboardButton(text="👀 Смотреть кружки")
    ]])
    updated_reply_markup, reply_changed = premiumize_markup(reply_markup)
    reply_button = updated_reply_markup.keyboard[0][0]
    assert reply_changed
    assert reply_button.text == "Смотреть кружки"
    assert reply_button.icon_custom_emoji_id == EMOJI_IDS["👀"]


def test_premium_emoji_middleware_falls_back_when_telegram_rejects_custom_emoji():
    import asyncio
    from types import SimpleNamespace

    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from app.utils.premium_emoji import premium_emoji_middleware

    method = SendMessage(
        chat_id=1,
        text="🎬 Лента",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🏠 Меню", callback_data="menu")
        ]]),
    )
    bot = SimpleNamespace(default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    calls = 0

    async def request(_bot, outgoing_method):
        nonlocal calls
        calls += 1
        if calls == 1:
            assert "<tg-emoji" in outgoing_method.text
            raise TelegramBadRequest(method=outgoing_method, message="custom emoji is not allowed")
        assert outgoing_method.text == "🎬 Лента"
        assert outgoing_method.reply_markup.inline_keyboard[0][0].icon_custom_emoji_id is None
        return "sent"

    assert asyncio.run(premium_emoji_middleware(request, bot, method)) == "sent"
    assert calls == 2


def test_premium_emoji_middleware_strips_icons_from_callback_toasts():
    import asyncio
    from types import SimpleNamespace

    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.methods import AnswerCallbackQuery

    from app.utils.premium_emoji import premium_emoji_middleware

    method = AnswerCallbackQuery(callback_query_id="query-id", text="✅ Готово")
    bot = SimpleNamespace(default=DefaultBotProperties(parse_mode=ParseMode.HTML))

    async def request(_bot, outgoing_method):
        assert outgoing_method.text == "Готово"
        return "sent"

    assert asyncio.run(premium_emoji_middleware(request, bot, method)) == "sent"


def test_publish_navigation_clears_waiting_state_before_admin_command():
    import asyncio
    from datetime import datetime, timezone

    from aiogram.types import Chat, Message, User

    from app.handlers.states import PublishCircle
    from app.middleware import PublishNavigationMiddleware

    class State:
        current = PublishCircle.waiting_for_video.state

        async def get_state(self):
            return self.current

        async def clear(self):
            self.current = None

    state = State()
    message = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=1, type="private"),
        from_user=User(id=1, is_bot=False, first_name="User"),
        text="/admin",
    )

    async def handler(event, data):
        assert data["state"].current is None
        return "handled"

    result = asyncio.run(
        PublishNavigationMiddleware()(handler, message, {"state": state})
    )
    assert result == "handled"


def test_publish_navigation_does_not_cancel_for_regular_text():
    import asyncio
    from datetime import datetime, timezone

    from aiogram.types import Chat, Message, User

    from app.handlers.states import PublishCircle
    from app.middleware import PublishNavigationMiddleware

    class State:
        current = PublishCircle.waiting_for_video.state

        async def get_state(self):
            return self.current

        async def clear(self):
            self.current = None

    state = State()
    message = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=1, type="private"),
        from_user=User(id=1, is_bot=False, first_name="User"),
        text="Это не видеокружок",
    )

    async def handler(event, data):
        return data["state"].current

    result = asyncio.run(
        PublishNavigationMiddleware()(handler, message, {"state": state})
    )
    assert result == PublishCircle.waiting_for_video.state
