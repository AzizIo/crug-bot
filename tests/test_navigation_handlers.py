from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram import F
from aiogram.types import Chat, Message, User as TelegramUser
import pytest
from sqlalchemy.dialects import postgresql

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
    assert "2.5K CC" in text
    assert "Операций пока нет." in text


@pytest.mark.asyncio
async def test_profile_callback_sends_a_new_message_instead_of_editing_source(monkeypatch):
    profile = SimpleNamespace(moderation_status="approved", has_approved_version=True)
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
        "_find_creator_profile",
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
    profile = SimpleNamespace(moderation_status="approved", has_approved_version=True)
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
        "_find_creator_profile",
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
async def test_legacy_privacy_toggle_refreshes_screen_without_changing_consent(monkeypatch):
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        allow_contact_purchase=False,
    )
    user = SimpleNamespace(id=1, telegram_id=123, is_anonymous=False)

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
        "_find_creator_profile",
        AsyncMock(return_value=profile),
    )

    await profiles.privacy_toggle(callback)

    callback.answer.assert_awaited_once()
    callback.message.edit_text.assert_awaited_once()
    assert profile.allow_contact_purchase is False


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



def test_bounded_callback_integer_rejects_non_ascii_and_out_of_range_values():
    from app.utils.callbacks import parse_bounded_int

    assert parse_bounded_int("1", minimum=1) == 1
    assert parse_bounded_int("0", minimum=0) == 0
    assert parse_bounded_int("2147483647", minimum=1) == 2_147_483_647
    for value in ("", "-1", "+1", " 1", "1.0", "١", "９", "2147483648", "9" * 11, None):
        assert parse_bounded_int(value, minimum=1) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "data"),
    [
        (feed.circle_tags, "circle_tags:not-an-id"),
        (feed.circle_tags, "circle_tags:1:extra"),
        (feed.circle_tags, "circle_tags:2147483648"),
        (feed.submit_circle_category_vote, "circle_cat_vote:not-an-id:2"),
        (feed.submit_circle_category_vote, "circle_cat_vote:1:2147483648"),
        (feed.submit_circle_category_vote, "circle_cat_vote:1"),
        (feed.complain, "complain:abc:0"),
        (feed.complain, "complain:1"),
        (feed.complain, "complain:1:99999999999"),
        (feed.submit_complaint, "complain_reason:1"),
        (feed.submit_complaint, "complain_reason:١:spam"),
        (feed.submit_complaint, "complain_reason:2147483648:spam"),
        (feed.submit_complaint, "complain_reason:1:unknown"),
    ],
)
async def test_malformed_feed_callbacks_are_rejected_before_database_access(
    monkeypatch,
    handler,
    data,
):
    monkeypatch.setattr(
        feed,
        "AsyncSessionLocal",
        lambda: pytest.fail("Malformed callback must not open a database session"),
    )
    callback = SimpleNamespace(data=data, answer=AsyncMock())

    await handler(callback)

    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "data"),
    [
        (profiles.show_public_profile, "profile_author:not-an-id"),
        (profiles.show_public_profile, "profile_author:1:extra"),
        (profiles.show_public_profile, "profile_author:2147483648"),
        (profiles.complain_profile, "profile_complain:"),
        (profiles.complain_profile, "profile_complain:١"),
        (profiles.complain_profile, "profile_complain:1:extra"),
        (profiles.buy_contact, "contact_buy:not-an-id"),
        (profiles.buy_contact, "contact_buy:1:extra"),
        (profiles.buy_contact, "contact_buy:2147483648"),
        (profiles.show_my_circle, "profile_my_circle:²"),
        (profiles.show_my_circle, "profile_my_circle:2147483648"),
        (profiles.show_my_circle, "profile_my_circle:1:extra"),
    ],
)
async def test_malformed_profile_callbacks_are_rejected_before_database_access(
    monkeypatch,
    handler,
    data,
):
    monkeypatch.setattr(
        profiles,
        "AsyncSessionLocal",
        lambda: pytest.fail("Malformed callback must not open a database session"),
    )
    callback = SimpleNamespace(data=data, answer=AsyncMock())

    await handler(callback)

    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_public_profile_lookup_does_not_create_missing_profile(monkeypatch):
    user = SimpleNamespace(
        id=12,
        telegram_id=1200,
        is_anonymous=False,
        is_blocked=False,
    )

    class Session:
        scalar_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return user if self.scalar_calls == 1 else None

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles,
        "get_or_create_profile",
        AsyncMock(side_effect=AssertionError("Public lookup must not create profiles")),
    )
    callback = SimpleNamespace(
        data="profile_author:12",
        answer=AsyncMock(),
    )

    await profiles.show_public_profile(callback)

    assert session.scalar_calls == 2
    callback.answer.assert_awaited_once_with(
        "Профиль ещё не одобрен",
        show_alert=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        "feed:open:2147483648",
        "feed:open:12:extra",
        "feed:open:²",
        "feed:next:²:new",
        "feed:prev:99999999999:new",
        "feed:next:1:unknown:extra",
        "feed:unknown",
    ],
)
async def test_malformed_feed_navigation_callbacks_are_rejected_before_render(
    monkeypatch,
    data,
):
    monkeypatch.setattr(
        feed,
        "AsyncSessionLocal",
        lambda: pytest.fail("Malformed callback must not open a database session"),
    )
    callback = SimpleNamespace(data=data, answer=AsyncMock())

    await feed.show_feed(callback, SimpleNamespace())

    callback.answer.assert_awaited_once()

@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "data", "results", "circle_query_index", "expected_alert"),
    [
        (
            feed.rate,
            "rate:like:12:0",
            [SimpleNamespace(id=7), None],
            1,
            "Не удалось сохранить оценку",
        ),
        (
            feed.complain,
            "complain:12:0",
            [None],
            0,
            "Кружок больше недоступен",
        ),
        (
            feed.submit_complaint,
            "complain_reason:12:spam",
            [SimpleNamespace(id=7), None],
            1,
            "Кружок больше недоступен",
        ),
    ],
)
async def test_feed_callbacks_do_not_access_hidden_or_blocked_circles(
    monkeypatch,
    handler,
    data,
    results,
    circle_query_index,
    expected_alert,
):
    statements = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, statement):
            statements.append(statement)
            return results[len(statements) - 1]

    monkeypatch.setattr(feed, "AsyncSessionLocal", Session)
    callback = SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=900),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    if handler is feed.rate:
        await handler(callback, object())
    else:
        await handler(callback)

    callback.answer.assert_awaited_once_with(expected_alert, show_alert=True)
    callback.message.answer.assert_not_awaited()

    statement = statements[circle_query_index]
    sql = str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "videocircles.status = 'approved'" in sql
    assert "videocircles.is_moderated IS true" in sql
    assert "users.is_blocked IS true" in sql

@pytest.mark.asyncio
async def test_open_feed_preview_rechecks_author_visibility(monkeypatch):
    statements = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, statement):
            statements.append(statement)
            return SimpleNamespace(id=7) if len(statements) == 1 else None

    monkeypatch.setattr(feed, "AsyncSessionLocal", Session)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=900),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={
            "feed_pending_circle_id": 12,
            "feed_mode": "new",
            "feed_index": 0,
        })
    )

    await feed.open_feed_circle(callback, state, 12)

    callback.answer.assert_awaited_once_with(
        "Кружок больше недоступен",
        show_alert=True,
    )
    callback.message.answer.assert_not_awaited()

    sql = str(
        statements[1].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "videocircles.status = 'approved'" in sql
    assert "videocircles.is_moderated IS true" in sql
    assert "users.is_blocked IS true" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("moderation_status", "has_approved_version", "expected_allowed"),
    [
        ("pending", True, True),
        ("rejected", True, True),
        ("pending", False, False),
        ("draft", False, False),
    ],
)
async def test_profile_complaint_matches_visible_profile_version(
    monkeypatch,
    moderation_status,
    has_approved_version,
    expected_allowed,
):
    monkeypatch.setenv("ADMIN_IDS", "999")

    complainer = SimpleNamespace(id=1, full_name="Reporter")
    profile = SimpleNamespace(
        id=3,
        user_id=2,
        nickname="Creator",
        moderation_status=moderation_status,
        has_approved_version=has_approved_version,
        is_hidden=False,
    )
    author = SimpleNamespace(
        id=2,
        telegram_id=222,
        is_blocked=False,
        is_anonymous=False,
    )

    class InsertResult:
        def scalar_one_or_none(self):
            return 7

    class Session:
        def __init__(self):
            self.values = [complainer, profile, author]
            self.committed = False
            self.executed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

        async def execute(self, _statement):
            self.executed = True
            return InsertResult()

        async def commit(self):
            self.committed = True

    session = Session()
    notify_admins = AsyncMock()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(profiles, "notify_admins", notify_admins)
    callback = SimpleNamespace(
        data="profile_complain:3",
        from_user=SimpleNamespace(id=123),
        bot=object(),
        answer=AsyncMock(),
    )

    await profiles.complain_profile(callback)

    if expected_allowed:
        assert session.executed
        assert session.committed
        notify_admins.assert_awaited_once()
        callback.answer.assert_awaited_once_with("Жалоба отправлена", show_alert=True)
    else:
        assert not session.executed
        assert not session.committed
        notify_admins.assert_not_awaited()
        callback.answer.assert_awaited_once_with("Анкета не найдена", show_alert=True)
