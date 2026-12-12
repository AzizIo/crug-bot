from aiogram.enums import ButtonStyle

from app.utils.ui import (
    BALANCE_BUTTON_TEXT,
    FEED_BUTTON_TEXT,
    format_number,
    main_menu,
    premium_button,
    progress_bar,
)


def test_format_number():
    assert format_number(999) == "999"
    assert format_number(1500) == "1.5K"
    assert format_number(2_000_000) == "2M"
    assert format_number(9_223_372_036_854_775_807) == "9223372036854.8M"


def test_progress_bar():
    assert progress_bar(1, 4, 4) == "▓░░░"
    assert progress_bar(4, 4, 4) == "▓▓▓▓"


def test_main_menu_has_premium_button(monkeypatch):
    monkeypatch.delenv("PREMIUM_EMOJI_ID", raising=False)
    keyboard = main_menu(is_premium=True)
    buttons = [button for row in keyboard.keyboard for button in row]
    labels = [button.text for button in buttons]
    assert FEED_BUTTON_TEXT in labels
    assert BALANCE_BUTTON_TEXT in labels
    assert "💎 Premium ✓" in labels
    premium = next(button for button in buttons if button.text == "💎 Premium ✓")
    assert premium.style == ButtonStyle.SUCCESS
    assert premium.icon_custom_emoji_id is None
    assert len(keyboard.keyboard) == 5
    assert "🌟 Анкета автора" not in labels
    assert "👥 Смотреть анкеты" in labels
    assert "📹 Загрузить кружок" in labels
    profile_row = next(row for row in keyboard.keyboard if any(button.text == "👤 Мой профиль" for button in row))
    assert [button.text for button in profile_row] == ["👤 Мой профиль", "📹 Загрузить кружок"]
    assert "🎁 Бонусы" in labels
    assert "🔗 Пригласить друга" in labels
    assert "💸 Стать автором" not in labels


def test_daily_reward_settings_can_be_reenabled():
    from app.handlers.start import _daily_keyboard

    disabled_callbacks = [
        button.callback_data
        for row in _daily_keyboard(ads_disabled=True).inline_keyboard
        for button in row
    ]
    enabled_callbacks = [
        button.callback_data
        for row in _daily_keyboard().inline_keyboard
        for button in row
    ]
    assert "ads:enable" in disabled_callbacks
    assert "ads:disable" in enabled_callbacks


def test_welcome_and_premium_copy_use_actual_product_benefits(monkeypatch):
    from app.handlers.start import _welcome_text
    from app.handlers.premium import _premium_text

    monkeypatch.setenv("START_BONUS_CC", "250")
    welcome = _welcome_text()
    premium_welcome = _welcome_text(is_premium=True)
    premium = _premium_text()

    assert "Стартовый бонус: <b>+250 CC</b>" in welcome
    assert "1 CC за кружок" in welcome
    assert "безлимит с Premium" in premium_welcome
    assert "безлимитные просмотры кружков" in premium.lower()
    assert "без списания cc" in premium.lower()
    assert "ежедневная награда" not in premium.lower()


def test_referral_screen_has_personal_link_and_share_action():
    import asyncio
    from types import SimpleNamespace

    from app.handlers.start import _referral_content

    class FakeBot:
        async def get_me(self):
            return SimpleNamespace(username="circle_nova_bot")

    text, keyboard = asyncio.run(_referral_content(FakeBot(), 12345))
    buttons = [
        button
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "https://t.me/circle_nova_bot?start=ref_12345" in text
    assert any(button.text == "📤 Поделиться ссылкой" for button in buttons)
    assert any(button.url and button.url.startswith("https://t.me/share/url?") for button in buttons)


def test_daily_reward_copy_does_not_promise_growth_after_the_cap():
    from app.handlers.start import _daily_text

    text = _daily_text(100, 10)

    assert "+100 CC" in text
    assert "завтра" not in text.lower()



def test_creator_onboarding_copy_is_split_into_clear_sections():
    from app.handlers.profiles import CREATOR_INTRO_TEXT

    assert "<b>🌟 Стань автором KRUGIO</b>" in CREATOR_INTRO_TEXT
    assert "🎬 <b>Создавай и публикуй</b>" in CREATOR_INTRO_TEXT
    assert "🎁 <b>Награда за публикации</b>" in CREATOR_INTRO_TEXT
    assert "💸 <b>Доля с покупок</b>" in CREATOR_INTRO_TEXT
    assert "🛡 <b>Правила публикации</b>" in CREATOR_INTRO_TEXT
    assert CREATOR_INTRO_TEXT.count("━━━━━━━━━━━━━━━━━━") >= 3


def test_daily_bonus_copy_groups_reward_and_status():
    from app.handlers.start import _daily_text

    text = _daily_text(12, 4)

    assert "<b>🎁 ЕЖЕДНЕВНЫЙ БОНУС</b>" in text
    assert "✨ <b>+12 CC</b> уже начислено" in text
    assert "🔥 <b>Ваша серия входов</b>" in text
    assert "━━━━━━━━━━━━━━━━━━" in text

def test_more_menu_does_not_expose_removed_sections():
    from app.utils.ui import more_menu

    keyboard = more_menu()
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "feed:popular" not in callbacks


def test_premium_button_uses_only_project_emoji_ids(monkeypatch):
    from aiogram.types import InlineKeyboardMarkup
    from app.utils.premium_emoji import EMOJI_IDS, premiumize_markup

    monkeypatch.setenv("PREMIUM_EMOJI_ID", "not-a-verified-telegram-id")
    button = premium_button("💎 Premium", "premium")
    assert button.style == ButtonStyle.SUCCESS
    assert button.icon_custom_emoji_id is None

    markup = InlineKeyboardMarkup(inline_keyboard=[[button]])
    styled, changed = premiumize_markup(markup)
    assert changed
    styled_button = styled.inline_keyboard[0][0]
    assert styled_button.icon_custom_emoji_id == EMOJI_IDS["💎"]
    assert styled_button.text == "Premium"

    keyboard_button = next(
        button
        for row in main_menu().keyboard
        for button in row
        if button.text == "💎 Premium"
    )
    assert keyboard_button.icon_custom_emoji_id is None


def test_feed_keyboard_preserves_mode_within_telegram_limit():
    from app.handlers.feed import feed_keyboard

    keyboard = feed_keyboard(987654321, 99, mode="new")
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "feed:next:99:new" in callbacks
    assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)


def test_exhausted_feed_offers_profiles_bonuses_and_referrals():
    from app.handlers.feed import _feed_exhausted_keyboard

    keyboard = _feed_exhausted_keyboard("new")
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert callbacks == [
        "feed:refresh:new",
        "profile_feed:next",
        "daily",
        "referral",
        "menu",
    ]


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
            mode="new",
            state=State(),
        )
    )

    assert len(sent) == 1
    assert sent[0][0] == "video_note"
    assert state_data["feed_video_message_id"] == 123
    assert state_data["feed_details_message_id"] is None


def test_author_bundle_purchase_history_is_paginated():
    from types import SimpleNamespace

    from app.handlers.bundles import PAGE_SIZE, _bundle_purchases_keyboard

    purchases = [
        SimpleNamespace(id=purchase_id, amount=15)
        for purchase_id in range(1, PAGE_SIZE + 1)
    ]

    first_page = _bundle_purchases_keyboard(purchases, 0, PAGE_SIZE + 1)
    first_callbacks = [
        button.callback_data
        for row in first_page.inline_keyboard
        for button in row
    ]
    assert len(first_page.inline_keyboard) <= PAGE_SIZE + 2
    assert "author_bundle:purchases:page:20" in first_callbacks
    assert "author_bundle:purchases:page:0" not in first_callbacks

    last_page = _bundle_purchases_keyboard(
        [SimpleNamespace(id=PAGE_SIZE + 1, amount=25)],
        PAGE_SIZE,
        PAGE_SIZE + 1,
    )
    last_callbacks = [
        button.callback_data
        for row in last_page.inline_keyboard
        for button in row
    ]
    assert "author_bundle:purchases:page:0" in last_callbacks
    assert "author_bundle:purchases:page:40" not in last_callbacks


def test_author_bundle_controls_manage_one_automatic_full_collection():
    from app.handlers.bundles import _owned_bundle_keyboard
    from app.models.author_bundle import AuthorBundle

    bundle = AuthorBundle(
        id=7,
        author_id=42,
        name="Полная коллекция",
        description="",
        price=25,
        is_active=True,
        is_full_collection=True,
    )
    keyboard = _owned_bundle_keyboard(bundle, 3)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "author_bundle:price:7" in callbacks
    assert "author_bundle:toggle:7" in callbacks
    assert "author_bundle:public:42" in callbacks
    assert "author_bundle:purchases" in callbacks
    assert not any(
        callback.startswith("author_bundle:compose:")
        or callback.startswith("author_bundle:edit-circles:")
        for callback in callbacks
    )
    assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)


def test_admin_circle_details_hide_description_and_category():
    from app.handlers.admin import _circle_details
    from app.models.videocircle import VideoCircle

    circle = VideoCircle(
        id=1,
        description="Служебное старое описание",
        category_id=None,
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


def test_premiumized_feed_keyboard_never_has_empty_button_text():
    from app.handlers.feed import feed_keyboard
    from app.utils.premium_emoji import premiumize_markup

    updated, changed = premiumize_markup(feed_keyboard(42, 0))

    assert changed
    buttons = [
        button
        for row in updated.inline_keyboard
        for button in row
    ]
    assert all(button.text.strip() for button in buttons)
    assert updated.inline_keyboard[-1][0].text == "Меню"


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


def test_premium_emoji_middleware_preserves_unicode_in_callback_toasts():
    import asyncio
    from types import SimpleNamespace

    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.methods import AnswerCallbackQuery

    from app.utils.premium_emoji import premium_emoji_middleware

    method = AnswerCallbackQuery(callback_query_id="query-id", text="✅ Готово")
    bot = SimpleNamespace(default=DefaultBotProperties(parse_mode=ParseMode.HTML))

    async def request(_bot, outgoing_method):
        assert outgoing_method.text == "✅ Готово"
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


def test_navigation_clears_dynamic_publish_and_admin_user_fsm_states():
    import asyncio
    from datetime import datetime, timezone

    from aiogram.types import Chat, Message, User

    from app.handlers.states import (
        AdminBalanceChange,
        AdminUserSearch,
        PublishCircle,
    )
    from app.middleware import PublishNavigationMiddleware

    class State:
        def __init__(self, current):
            self.current = current

        async def get_state(self):
            return self.current

        async def clear(self):
            self.current = None

    cases = [
        (PublishCircle.waiting_for_video.state, "👀 Смотреть кружки"),
        (PublishCircle.confirming.state, "/cancel"),
        (AdminUserSearch.waiting_for_query.state, "/admin"),
        (AdminBalanceChange.waiting_for_reason.state, "/cancel"),
    ]
    for active_state, text in cases:
        state = State(active_state)
        message = Message(
            message_id=1,
            date=datetime.now(timezone.utc),
            chat=Chat(id=1, type="private"),
            from_user=User(id=1, is_bot=False, first_name="User"),
            text=text,
        )

        async def handler(event, data):
            return await data["state"].get_state()

        result = asyncio.run(
            PublishNavigationMiddleware()(handler, message, {"state": state})
        )
        assert result is None


def test_main_registers_author_bundle_and_category_routers(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    monkeypatch.setenv("BOT_TOKEN", "123:test-token")
    import app.__main__ as app_main
    from app.handlers import author_bundles_router, categories_admin_router
    from app.middleware import ActivityTrackingMiddleware

    dispatcher = SimpleNamespace(
        include_routers=Mock(),
        message=SimpleNamespace(outer_middleware=Mock()),
        callback_query=SimpleNamespace(outer_middleware=Mock()),
    )
    monkeypatch.setattr(app_main, "dp", dispatcher)

    app_main.setup_routers()

    routers = dispatcher.include_routers.call_args.args
    assert author_bundles_router in routers
    assert categories_admin_router in routers
    message_middlewares = [
        call.args[0]
        for call in dispatcher.message.outer_middleware.call_args_list
    ]
    callback_middlewares = [
        call.args[0]
        for call in dispatcher.callback_query.outer_middleware.call_args_list
    ]
    assert any(isinstance(item, ActivityTrackingMiddleware) for item in message_middlewares)
    assert any(isinstance(item, ActivityTrackingMiddleware) for item in callback_middlewares)


def test_docker_entrypoint_registers_author_bundle_and_category_routers(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    monkeypatch.setenv("BOT_TOKEN", "123:test-token")
    import main as root_main
    from app.handlers import author_bundles_router, categories_admin_router
    from app.middleware import ActivityTrackingMiddleware

    dispatcher = SimpleNamespace(
        include_routers=Mock(),
        message=SimpleNamespace(outer_middleware=Mock()),
        callback_query=SimpleNamespace(outer_middleware=Mock()),
    )
    monkeypatch.setattr(root_main, "dp", dispatcher)

    root_main.setup_routers()

    routers = dispatcher.include_routers.call_args.args
    assert author_bundles_router in routers
    assert categories_admin_router in routers
    message_middlewares = [
        call.args[0]
        for call in dispatcher.message.outer_middleware.call_args_list
    ]
    callback_middlewares = [
        call.args[0]
        for call in dispatcher.callback_query.outer_middleware.call_args_list
    ]
    assert any(isinstance(item, ActivityTrackingMiddleware) for item in message_middlewares)
    assert any(isinstance(item, ActivityTrackingMiddleware) for item in callback_middlewares)


def test_admin_panel_has_circle_import_and_delete_actions():
    from app.handlers.admin import (
        _admin_group_keyboard,
        _admin_delete_queue_keyboard,
        _admin_delete_confirm_keyboard,
        _admin_keyboard,
    )
    from types import SimpleNamespace

    panel_callbacks = {
        button.callback_data
        for row in _admin_keyboard().inline_keyboard
        for button in row
    }
    confirm_callbacks = {
        button.callback_data
        for row in _admin_delete_confirm_keyboard(27).inline_keyboard
        for button in row
    }
    assert {
        "admin:group:users",
        "admin:group:content",
    } <= panel_callbacks
    content_callbacks = {
        button.callback_data
        for row in _admin_group_keyboard("content").inline_keyboard
        for button in row
    }
    users_callbacks = {
        button.callback_data
        for row in _admin_group_keyboard("users").inline_keyboard
        for button in row
    }
    assert {"admin:add_circles", "admin:delete_circles"} <= content_callbacks
    assert {
        "admin:users",
        "admin:star_pricing",
    } <= users_callbacks
    assert "admin:delete_confirm:27" in confirm_callbacks

    page_callbacks = {
        button.callback_data
        for row in _admin_delete_queue_keyboard(
            [SimpleNamespace(id=16)],
            offset=15,
            total=32,
            page_size=15,
        ).inline_keyboard
        for button in row
    }
    assert {
        "admin:delete_page:0",
        "admin:delete_page:30",
    } <= page_callbacks


def test_admin_users_action_builds_working_list(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app.handlers import admin as admin_handlers
    from app.models.videocircle import VideoCircle

    user = SimpleNamespace(id=23, telegram_id=456, is_blocked=False)

    class Result:
        def all(self):
            return [user]

    class Session:
        def __init__(self):
            self.scalar_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _query):
            self.scalar_calls += 1
            return (4, 1)[self.scalar_calls - 1]

        async def scalars(self, _query):
            return Result()

    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", Session)

    class AdminMessage:
        text = ""
        reply_markup = None

        async def edit_text(self, text, reply_markup=None):
            self.text = text
            self.reply_markup = reply_markup

    class Callback:
        message = AdminMessage()
        answered = False

        async def answer(self):
            self.answered = True

    callback = Callback()
    asyncio.run(admin_handlers._show_admin_users(callback))
    callbacks = [
        button.callback_data
        for row in callback.message.reply_markup.inline_keyboard
        for button in row
    ]
    assert "Всего: <b>4</b>" in callback.message.text
    assert "Заблокировано: <b>1</b>" in callback.message.text
    assert "admin:toggle_block_confirm:23" in callbacks
    assert callback.answered


def test_admin_bulk_add_publishes_video_note_immediately(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.handlers import admin as admin_handlers
    from app.models.videocircle import VideoCircle

    monkeypatch.setenv("ADMIN_IDS", "123")
    saved_circles = []
    user = SimpleNamespace(id=9)
    async def get_or_create_user(_session, _telegram_user):
        return user

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def add(self, circle):
            saved_circles.append(circle)

        async def flush(self):
            saved_circles[0].id = 41

        async def commit(self):
            return None

    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", Session)
    monkeypatch.setattr(admin_handlers, "get_admin_circle_author_username", AsyncMock(return_value="global_creator"))
    monkeypatch.setattr(admin_handlers, "get_or_create_user", get_or_create_user)
    monkeypatch.setattr(
        admin_handlers,
        "register_published_circle",
        AsyncMock(return_value=None),
    )

    class Message:
        from_user = SimpleNamespace(id=123)
        video_note = SimpleNamespace(file_id="telegram-file-id")
        response = None

        async def answer(self, text, **kwargs):
            self.response = (text, kwargs)

    class State:
        cleared = False

        async def clear(self):
            self.cleared = True

    message = Message()
    state = State()
    asyncio.run(admin_handlers.add_admin_circle(message, state))

    imported_circle = next(item for item in saved_circles if isinstance(item, VideoCircle))
    assert imported_circle.file_id == "telegram-file-id"
    assert imported_circle.status == "approved"
    assert imported_circle.is_moderated is True
    assert any(
        getattr(log, "action", None) == "trusted_import"
        and getattr(log, "videocircle_id", None) == 41
        for log in saved_circles
    )
    assert "добавлен в ленту" in message.response[0]
    assert not state.cleared


def test_admin_circle_delete_removes_from_feed_without_dropping_history(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app.handlers import admin as admin_handlers
    from app.models import User, VideoCircle

    circle = SimpleNamespace(
        id=27,
        author_id=9,
        status="approved",
        is_moderated=True,
    )
    author = SimpleNamespace(id=9, referrer_id=None)
    session_calls = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, query):
            description = query.column_descriptions[0]
            entity = description.get("entity")
            name = description.get("name")
            if entity is VideoCircle and name == "author_id":
                return circle.author_id
            if entity is VideoCircle:
                return circle
            if entity is User:
                return author
            return None

        async def scalars(self, _query):
            return [author]

        async def execute(self, _query):
            session_calls.append("close_reports")

        async def commit(self):
            session_calls.append("commit")

    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", Session)

    class AdminMessage:
        reply_markup = None
        response = None

        async def edit_reply_markup(self, **kwargs):
            self.reply_markup = kwargs["reply_markup"]

        async def answer(self, text, **kwargs):
            self.response = (text, kwargs)

    class Callback:
        message = AdminMessage()
        answer_text = None

        async def answer(self, text):
            self.answer_text = text

    callback = Callback()
    asyncio.run(admin_handlers._delete_admin_circle(callback, "27"))

    assert circle.status == "rejected"
    assert session_calls == ["close_reports", "commit"]
    assert "удалён из ленты" in callback.answer_text
    assert "удалён из ленты" in callback.message.response[0]


def test_sponsor_membership_requires_every_configured_channel(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from aiogram.enums import ChatMemberStatus

    from app.services import sponsors

    channels = [
        SimpleNamespace(id=1, chat_id="@one"),
        SimpleNamespace(id=2, chat_id="@two"),
    ]

    class Result:
        def all(self):
            return channels

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalars(self, _query):
            return Result()

    calls = []

    class Bot:
        async def get_chat_member(self, chat_id, user_id):
            calls.append((chat_id, user_id))
            status = ChatMemberStatus.MEMBER if chat_id == "@one" else ChatMemberStatus.LEFT
            return SimpleNamespace(status=status, is_member=False)

    sponsors.invalidate_sponsor_cache()
    monkeypatch.setattr(sponsors, "AsyncSessionLocal", Session)
    subscribed, loaded_channels = asyncio.run(
        sponsors.check_sponsor_membership(Bot(), 321, force=True)
    )
    assert not subscribed
    assert loaded_channels == channels
    assert calls == [("@one", 321), ("@two", 321)]


def test_sponsor_restricted_status_requires_is_member_flag():
    from types import SimpleNamespace

    from aiogram.enums import ChatMemberStatus

    from app.services.sponsors import is_sponsor_member

    assert is_sponsor_member(SimpleNamespace(
        status=ChatMemberStatus.RESTRICTED,
        is_member=True,
    ))
    assert not is_sponsor_member(SimpleNamespace(
        status=ChatMemberStatus.RESTRICTED,
        is_member=False,
    ))
    assert not is_sponsor_member(SimpleNamespace(status=ChatMemberStatus.LEFT))


def test_sponsor_membership_cache_is_bounded_and_expires(monkeypatch):
    from app.services import sponsors

    now = [0.0]
    monkeypatch.setattr(sponsors.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(sponsors, "_MEMBERSHIP_CACHE_MAX_ENTRIES", 2)
    sponsors.invalidate_sponsor_cache()

    sponsors._remember_membership(1, True)
    sponsors._remember_membership(2, False)
    assert sponsors._cached_membership(1, now[0]) is True
    sponsors._remember_membership(3, False)

    assert len(sponsors._membership_cache) == 2
    assert sponsors._cached_membership(2, now[0]) is None
    assert sponsors._cached_membership(1, now[0]) is True
    assert sponsors._cached_membership(3, now[0]) is False

    now[0] = sponsors._CACHE_SECONDS + 1
    sponsors._remember_membership(4, True)
    assert list(sponsors._membership_cache) == [4]
    assert sponsors._cached_membership(4, now[0]) is True


def test_admin_adds_sponsor_from_plain_telegram_link_and_auto_names(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from aiogram.enums import ChatMemberStatus

    from app.handlers import admin as admin_handlers

    monkeypatch.setenv("ADMIN_IDS", "123")
    saved = []

    class Result:
        def all(self):
            return []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalars(self, _query):
            return Result()

        def add(self, sponsor):
            saved.append(sponsor)

        async def flush(self):
            saved[-1].id = 42

        async def commit(self):
            return None

    from unittest.mock import AsyncMock
    from app.services import sponsor_notifications

    queue_campaign = AsyncMock()
    monkeypatch.setattr(
        sponsor_notifications,
        "queue_sponsor_notification",
        queue_campaign,
    )
    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", Session)

    class Bot:
        async def get_me(self):
            return SimpleNamespace(id=999)

        async def get_chat(self, chat_id):
            assert chat_id == "@cool_channel"
            return SimpleNamespace(id=-100123456)

        async def get_chat_member(self, chat_id, user_id):
            assert chat_id == -100123456
            assert user_id == 999
            return SimpleNamespace(status=ChatMemberStatus.ADMINISTRATOR)

    class Message:
        from_user = SimpleNamespace(id=123)
        bot = Bot()
        text = "https://t.me/cool_channel"
        answer_text = None

        async def answer(self, text, **_kwargs):
            self.answer_text = text

    class State:
        cleared = False

        async def clear(self):
            self.cleared = True

    message = Message()
    state = State()
    asyncio.run(
        admin_handlers.receive_sponsor_channel(message, state)
    )

    assert len(saved) == 1
    assert saved[0].chat_id == "-100123456"
    assert saved[0].invite_url == "https://t.me/cool_channel"
    assert saved[0].title == "Спонсор 1"
    queue_campaign.assert_awaited_once()
    assert queue_campaign.await_args.args[1] == 42
    assert state.cleared

def test_admin_campaign_preview_and_delivery_counts_failures(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from aiogram.exceptions import TelegramForbiddenError

    from app.handlers import admin as admin_handlers
    from app.handlers.states import AdminCampaign

    recipients = [101, 102, 103]

    class Result:
        def one(self):
            return (len(recipients), len(recipients))

        def all(self):
            return list(enumerate(recipients, start=1))

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, _query):
            return Result()

    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", Session)

    class State:
        async def get_state(self):
            return AdminCampaign.confirming.state

        async def get_data(self):
            return {
                "campaign_type": "ad",
                "content": "<Не HTML>",
                "button_url": "https://example.com",
            }

        async def clear(self):
            self.cleared = True

    class Progress:
        text = ""

        async def edit_text(self, text, **_kwargs):
            self.text = text

    class Bot:
        sent = []
        campaign_texts = []

        async def send_message(self, chat_id, text, **kwargs):
            if kwargs.get("parse_mode") is None:
                self.progress = Progress()
                return self.progress
            self.sent.append(chat_id)
            self.campaign_texts.append(text)
            if chat_id == 102:
                raise TelegramForbiddenError(method=None, message="blocked")

    class Callback:
        from_user = SimpleNamespace(id=900)
        bot = Bot()
        answer_text = None

        async def answer(self, text):
            self.answer_text = text

    callback = Callback()
    state = State()
    asyncio.run(admin_handlers._send_admin_campaign(callback, state))

    assert state.cleared
    assert callback.answer_text == "Отправка началась"
    assert callback.bot.sent == recipients
    assert "📢 <b>Реклама</b>" in callback.bot.campaign_texts[0]
    assert "&lt;Не HTML&gt;" in callback.bot.campaign_texts[0]
    assert (
        "Готово. Доставлено: 2 из 3. Обработано: 3. Не удалось: 1."
        == callback.bot.progress.text
    )


def test_clear_feed_messages_keeps_video_and_details_when_navigating():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.handlers.feed import clear_feed_messages

    class State:
        def __init__(self):
            self.data = {
                "feed_video_message_id": 10,
                "feed_details_message_id": 11,
                "feed_prompt_message_id": 12,
            }

        async def get_data(self):
            return dict(self.data)

        async def update_data(self, **kwargs):
            self.data.update(kwargs)

    state = State()
    bot = SimpleNamespace(delete_message=AsyncMock())
    message = SimpleNamespace(
        message_id=10,
        chat=SimpleNamespace(id=500),
        bot=bot,
    )

    asyncio.run(clear_feed_messages(
        message,
        state,
        delete_current=True,
        preserve_cards=True,
    ))

    bot.delete_message.assert_awaited_once_with(500, 12)
    assert state.data["feed_video_message_id"] is None
    assert state.data["feed_details_message_id"] is None


def test_activity_tracking_middleware_updates_activity_and_releases_claim(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app import middleware

    calls = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, statement):
            calls.append(statement)

        async def commit(self):
            calls.append("commit")

    monkeypatch.setattr(middleware, "AsyncSessionLocal", Session)
    event = SimpleNamespace(from_user=SimpleNamespace(id=123))

    async def handler(_event, _data):
        calls.append("handler")
        return "handled"

    result = asyncio.run(
        middleware.ActivityTrackingMiddleware()(handler, event, {})
    )

    assert result == "handled"
    assert len(calls) == 3
    assert calls[-1] == "handler"


def test_reactivation_reminders_are_mandatory_and_ads_remain_independent(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:test-token")
    from types import SimpleNamespace

    from app.handlers.start import _notification_settings_view

    user = SimpleNamespace(
        disable_ads=True,
        disable_reactivation=False,
        disable_new_circle_notifications=False,
    )
    text, keyboard = _notification_settings_view(user)
    assert "<b>Рекламные задания</b>\nСтатус: <b>отключены</b>" in text
    assert "<b>Напоминания о возвращении</b>\nСтатус: <b>включены</b>" in text
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "ads:enable" in callbacks
    assert not any(
        callback.startswith("notifications:reactivation:")
        for callback in callbacks
    )

    user.disable_ads = False
    user.disable_reactivation = True  # Legacy opt-out is displayed as enabled.
    text, keyboard = _notification_settings_view(user)
    assert "<b>Рекламные задания</b>\nСтатус: <b>включены</b>" in text
    assert "<b>Напоминания о возвращении</b>\nСтатус: <b>включены</b>" in text
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "ads:disable" in callbacks
    assert not any(
        callback.startswith("notifications:reactivation:")
        for callback in callbacks
    )


def test_daily_screen_links_to_notification_preferences(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:test-token")
    from app.handlers.start import _daily_keyboard

    callbacks = [
        button.callback_data
        for row in _daily_keyboard().inline_keyboard
        for button in row
    ]
    assert "notifications:settings" in callbacks


def test_legacy_notification_control_callback_remains_reachable_before_sponsor_subscription():
    from datetime import datetime, timezone

    from aiogram.types import CallbackQuery, Chat, Message, User as TelegramUser

    from app.middleware import RequiredSponsorsMiddleware

    telegram_user = TelegramUser(id=123, is_bot=False, first_name="User")
    message = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=Chat(id=123, type="private"),
        from_user=telegram_user,
        text="🔔 Уведомления",
    )
    settings_callback = CallbackQuery(
        id="settings",
        from_user=telegram_user,
        chat_instance="private-chat",
        data="notifications:settings",
    )
    opt_out_callback = CallbackQuery(
        id="opt-out",
        from_user=telegram_user,
        chat_instance="private-chat",
        data="notifications:reactivation:disable",
    )
    new_circles_callback = CallbackQuery(
        id="new-circles-opt-out",
        from_user=telegram_user,
        chat_instance="private-chat",
        data="notifications:new_circles:disable",
    )
    feed_callback = CallbackQuery(
        id="feed",
        from_user=telegram_user,
        chat_instance="private-chat",
        data="feed:new",
    )

    assert RequiredSponsorsMiddleware._is_allowed_entry(message)
    assert RequiredSponsorsMiddleware._is_allowed_entry(settings_callback)
    assert RequiredSponsorsMiddleware._is_allowed_entry(opt_out_callback)
    assert RequiredSponsorsMiddleware._is_allowed_entry(new_circles_callback)
    assert not RequiredSponsorsMiddleware._is_allowed_entry(feed_callback)


def test_notification_settings_keep_reactivation_reminders_enabled(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:test-token")
    from types import SimpleNamespace

    from app.handlers.start import _notification_settings_view

    user = SimpleNamespace(
        disable_ads=True,
        disable_reactivation=True,
        disable_new_circle_notifications=False,
    )
    text, keyboard = _notification_settings_view(user)
    assert "<b>Рекламные задания</b>\nСтатус: <b>отключены</b>" in text
    assert "<b>Напоминания о возвращении</b>\nСтатус: <b>включены</b>" in text
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "ads:enable" in callbacks
    assert not any(
        callback.startswith("notifications:reactivation:")
        for callback in callbacks
    )



def test_premium_emoji_covers_legacy_glyphs_and_styles_actions():
    from aiogram.enums import ButtonStyle
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from app.utils.premium_emoji import EMOJI_IDS, premiumize_markup, premiumize_text

    rendered = premiumize_text("💸 Выплата · 📦 набор · ⚠️ важно · 👛 баланс · 🪙 монеты · 🎟 просмотр · 📎 ссылка")
    assert '<tg-emoji emoji-id="' + EMOJI_IDS["💰"] + '">💸</tg-emoji>' in rendered
    assert '<tg-emoji emoji-id="' + EMOJI_IDS["📁"] + '">📦</tg-emoji>' in rendered
    assert '<tg-emoji emoji-id="' + EMOJI_IDS["⚠️"] + '">⚠️</tg-emoji>' in rendered
    assert '<tg-emoji emoji-id="' + EMOJI_IDS["💰"] + '">👛</tg-emoji>' in rendered
    assert '<tg-emoji emoji-id="' + EMOJI_IDS["💰"] + '">🪙</tg-emoji>' in rendered
    assert '<tg-emoji emoji-id="' + EMOJI_IDS["🎁"] + '">🎟</tg-emoji>' in rendered
    assert '<tg-emoji emoji-id="' + EMOJI_IDS["🔗"] + '">📎</tg-emoji>' in rendered

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="🗑 Удалить",
            callback_data="admin:circle:delete",
        ),
        InlineKeyboardButton(
            text="✅ Подтвердить",
            callback_data="publish:confirm",
        ),
    ]])
    styled, changed = premiumize_markup(markup)
    assert changed
    danger, success = styled.inline_keyboard[0]
    assert danger.style == ButtonStyle.DANGER
    assert success.style == ButtonStyle.SUCCESS
    assert danger.icon_custom_emoji_id == EMOJI_IDS["🗑"]
    assert success.icon_custom_emoji_id == EMOJI_IDS["✅"]
    assert danger.text == "Удалить"
    assert success.text == "Подтвердить"
