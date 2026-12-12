from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.admin_author import (
    get_admin_circle_author_username,
    normalize_admin_circle_author_username,
    set_admin_circle_author_username,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("@creator_name", "creator_name"),
        (" Creator123 ", "Creator123"),
        ("", None),
        (None, None),
    ],
)
def test_admin_circle_author_username_normalization(raw, expected):
    assert normalize_admin_circle_author_username(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "@abc",
        "https://t.me/creator_name",
        "@@creator_name",
        "creator-name",
        "creator name",
    ],
)
def test_admin_circle_author_rejects_invalid_username(raw):
    with pytest.raises(ValueError):
        normalize_admin_circle_author_username(raw)


@pytest.mark.asyncio
async def test_admin_circle_author_setting_can_be_saved_but_not_cleared():
    class Session:
        def __init__(self):
            self.setting = None
            self.added = []

        async def scalar(self, _statement):
            return self.setting

        def add(self, setting):
            self.added.append(setting)
            self.setting = setting

    session = Session()
    assert await set_admin_circle_author_username(session, "@creator_name", 42) == "creator_name"
    assert session.setting.setting_key == "admin_circle_author_username"
    assert session.setting.setting_value == "creator_name"
    assert session.setting.updated_by_telegram_id == 42
    assert await get_admin_circle_author_username(session) == "creator_name"

    with pytest.raises(ValueError, match="нельзя удалить"):
        await set_admin_circle_author_username(session, None, 42)
    assert session.setting.setting_value == "creator_name"
    assert await get_admin_circle_author_username(session) == "creator_name"


@pytest.mark.asyncio
async def test_each_admin_circle_requires_its_own_author_reveal_payment(monkeypatch):
    from app.models.admin_circle_author_purchase import AdminCircleAuthorPurchase
    from app.models.videocircle import VideoCircle
    from app.services import marketplace

    buyer = SimpleNamespace(id=10, balance=100)
    admin = SimpleNamespace(id=20, telegram_id=9000)
    circles = {
        101: SimpleNamespace(
            id=101,
            author_id=admin.id,
            status="approved",
            is_moderated=True,
            is_anonymous=True,
        ),
        102: SimpleNamespace(
            id=102,
            author_id=admin.id,
            status="approved",
            is_moderated=True,
            is_anonymous=True,
        ),
    }

    class Session:
        def __init__(self):
            self.active_circle_id = 101
            self.purchases = {}
            self.added = []

        async def scalar(self, statement):
            entity = statement.column_descriptions[0].get("entity")
            if entity is VideoCircle:
                from sqlalchemy.dialects import postgresql

                sql = str(statement.compile(dialect=postgresql.dialect()))
                assert "FOR UPDATE OF videocircles" in sql
                return circles[self.active_circle_id]
            if entity is AdminCircleAuthorPurchase:
                return self.purchases.get(self.active_circle_id)
            raise AssertionError(f"Unexpected scalar query for {entity}")

        def add(self, purchase):
            self.added.append(purchase)
            self.purchases[purchase.videocircle_id] = purchase

        async def flush(self):
            return None

    session = Session()

    async def lock_users(_session, *user_ids):
        assert user_ids == (buyer.id, admin.id)
        return {buyer.id: buyer, admin.id: admin}

    async def debit(_session, user, amount, *_args, **_kwargs):
        user.balance += amount

    debit_mock = AsyncMock(side_effect=debit)
    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)
    monkeypatch.setattr(marketplace, "change_balance", debit_mock)

    first, username, created = await marketplace.purchase_admin_circle_author_contact(
        session, buyer, admin.id, 101, "@global_creator"
    )
    assert created is True
    assert username == "global_creator"
    assert first.videocircle_id == 101
    assert first.amount == 30
    assert buyer.balance == 70

    # Re-opening the same circle is not charged twice. The username remains global.
    same, updated_username, created_again = await marketplace.purchase_admin_circle_author_contact(
        session, buyer, admin.id, 101, "@new_global_author"
    )
    assert same is first
    assert created_again is False
    assert updated_username == "new_global_author"
    assert same.username == "new_global_author"
    assert buyer.balance == 70

    # A different admin-uploaded circle always requires a separate purchase.
    session.active_circle_id = 102
    second, second_username, second_created = await marketplace.purchase_admin_circle_author_contact(
        session, buyer, admin.id, 102, "new_global_author"
    )
    assert second_created is True
    assert second.videocircle_id == 102
    assert second_username == "new_global_author"
    assert second.idempotency_key != first.idempotency_key
    assert buyer.balance == 40
    assert len(session.added) == 2
    assert debit_mock.await_count == 2


@pytest.mark.asyncio
async def test_admin_circle_author_purchase_rejects_regular_user_circle(monkeypatch):
    from app.models.videocircle import VideoCircle
    from app.services import marketplace

    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(id=2, telegram_id=2222)
    circle = SimpleNamespace(
        id=33,
        author_id=author.id,
        status="approved",
        is_moderated=True,
        is_anonymous=False,
    )

    class Session:
        async def scalar(self, _statement):
            return circle

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    monkeypatch.setenv("ADMIN_IDS", "9000")
    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)
    debit = AsyncMock()
    monkeypatch.setattr(marketplace, "change_balance", debit)

    with pytest.raises(ValueError, match="только для кружков, загруженных администратором"):
        await marketplace.purchase_admin_circle_author_contact(
            Session(), buyer, author.id, circle.id, "global_author"
        )
    debit.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_author_reveal_requires_confirmation_before_charging(monkeypatch):
    from app.handlers import profiles

    buyer = SimpleNamespace(id=10, balance=100)
    circle = SimpleNamespace(
        id=55, author_id=20, status="approved", is_moderated=True, is_anonymous=True
    )
    uploader = SimpleNamespace(id=20, telegram_id=9000)

    class Session:
        def __init__(self):
            self.values = [buyer, circle, uploader]
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles, "get_admin_circle_author_username", AsyncMock(return_value="global_creator")
    )
    purchase_contact = AsyncMock()
    monkeypatch.setattr(profiles, "purchase_admin_circle_author_contact", purchase_contact)

    callback = SimpleNamespace(
        data="admin_contact_buy:55",
        from_user=SimpleNamespace(id=1001),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.buy_admin_circle_author_contact(callback)

    purchase_contact.assert_not_awaited()
    assert session.committed is False
    callback.answer.assert_awaited_once_with()
    body = callback.message.answer.await_args.args[0]
    assert "Подтвердите раскрытие автора" in body
    assert "<b>30 CC</b>" in body
    keyboard = callback.message.answer.await_args.kwargs["reply_markup"]
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert "admin_contact_confirm:55:1001" in callbacks
    assert "admin_contact_cancel:55:1001" in callbacks


@pytest.mark.asyncio
async def test_confirmed_admin_author_reveal_charges_and_returns_username(monkeypatch):
    from app.handlers import profiles

    buyer = SimpleNamespace(id=10, balance=70)
    circle = SimpleNamespace(
        id=55, author_id=20, status="approved", is_moderated=True, is_anonymous=True
    )
    uploader = SimpleNamespace(id=20, telegram_id=9000)
    purchase = SimpleNamespace(amount=30)

    class Session:
        def __init__(self):
            self.values = [buyer, circle, uploader]
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

        async def commit(self):
            self.committed = True

        async def rollback(self):
            return None

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles, "get_admin_circle_author_username", AsyncMock(return_value="global_creator")
    )
    purchase_contact = AsyncMock(return_value=(purchase, "global_creator", True))
    monkeypatch.setattr(profiles, "purchase_admin_circle_author_contact", purchase_contact)

    callback = SimpleNamespace(
        data="admin_contact_confirm:55:3400000000",
        from_user=SimpleNamespace(id=3400000000),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.confirm_admin_circle_author_contact(callback)

    purchase_contact.assert_awaited_once_with(
        session, buyer, uploader.id, circle.id, "global_creator"
    )
    assert session.committed
    body = callback.message.answer.await_args.args[0]
    assert "@global_creator" in body
    assert "https://t.me/global_creator" in body
    assert "Списано: <b>30</b> CC" in body
    callback.answer.assert_awaited_once_with("Автор открыт")



@pytest.mark.asyncio
async def test_other_user_cannot_confirm_admin_author_purchase(monkeypatch):
    from app.handlers import profiles

    purchase_contact = AsyncMock()
    monkeypatch.setattr(profiles, "purchase_admin_circle_author_contact", purchase_contact)
    callback = SimpleNamespace(
        data="admin_contact_confirm:55:1001",
        from_user=SimpleNamespace(id=2002),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.confirm_admin_circle_author_contact(callback)

    purchase_contact.assert_not_awaited()
    callback.message.answer.assert_not_awaited()
    callback.answer.assert_awaited_once_with(
        "Эта кнопка предназначена другому пользователю или устарела",
        show_alert=True,
    )


@pytest.mark.asyncio
async def test_admin_circle_reveal_is_unavailable_without_global_username(monkeypatch):
    from app.handlers import profiles

    buyer = SimpleNamespace(id=10, balance=70)
    circle = SimpleNamespace(
        id=55,
        author_id=20,
        status="approved",
        is_moderated=True,
        is_anonymous=True,
    )
    uploader = SimpleNamespace(id=20, telegram_id=9000)

    class Session:
        def __init__(self):
            self.values = [buyer, circle, uploader]
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

        async def rollback(self):
            return None

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles,
        "get_admin_circle_author_username",
        AsyncMock(return_value=None),
    )
    purchase_contact = AsyncMock()
    monkeypatch.setattr(
        profiles,
        "purchase_admin_circle_author_contact",
        purchase_contact,
    )

    callback = SimpleNamespace(
        data="admin_contact_buy:55",
        from_user=SimpleNamespace(id=1001),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.buy_admin_circle_author_contact(callback)

    purchase_contact.assert_not_awaited()
    assert session.committed is False
    callback.answer.assert_awaited_once_with(
        "Автор админских кружков пока не указан",
        show_alert=True,
    )


def test_feed_keyboard_scopes_admin_author_button_to_each_circle():
    from app.handlers.feed import feed_keyboard

    first = feed_keyboard(
        circle_id=101,
        index=0,
        author_id=None,
        admin_author_contact=True,
    )
    second = feed_keyboard(
        circle_id=102,
        index=1,
        author_id=None,
        admin_author_contact=True,
    )
    first_callbacks = [
        button.callback_data
        for row in first.inline_keyboard
        for button in row
    ]
    second_callbacks = [
        button.callback_data
        for row in second.inline_keyboard
        for button in row
    ]

    assert "admin_contact_buy:101" in first_callbacks
    assert "admin_contact_buy:102" in second_callbacks
    assert "admin_contact_buy:101" not in second_callbacks


def test_regular_author_feed_card_does_not_show_admin_author_button():
    from app.handlers.feed import feed_keyboard

    keyboard = feed_keyboard(
        circle_id=103,
        index=0,
        author_id=55,
        contact_author_id=55,
    )
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "contact_buy:55" in callbacks
    assert "admin_contact_buy:103" not in callbacks


@pytest.mark.asyncio
async def test_admin_circle_author_confirmation_reports_unexpected_failure(monkeypatch):
    from app.handlers import profiles

    class BrokenSession:
        async def __aenter__(self):
            raise RuntimeError("database temporarily unavailable")

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(profiles, "AsyncSessionLocal", BrokenSession)
    callback = SimpleNamespace(
        data="admin_contact_buy:55",
        from_user=SimpleNamespace(id=1001),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.buy_admin_circle_author_contact(callback)

    callback.answer.assert_awaited_once_with(
        "Не удалось подготовить покупку. Попробуйте ещё раз.",
        show_alert=True,
    )
    callback.message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_author_settings_screen_does_not_offer_delete(monkeypatch):
    from app.handlers import admin

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(admin, "AsyncSessionLocal", Session)
    monkeypatch.setattr(
        admin,
        "get_admin_circle_author_username",
        AsyncMock(return_value="global_creator"),
    )
    callback = SimpleNamespace(
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await admin._show_admin_circle_author(callback)

    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    callbacks = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]
    text = callback.message.edit_text.await_args.args[0]

    assert "30 CC" in text
    assert "удалить его нельзя" in text.lower()
    assert "admin:circle_author:clear" not in callbacks


@pytest.mark.asyncio
async def test_admin_circle_import_is_blocked_until_global_contact_is_configured(monkeypatch):
    from app.handlers import admin

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return None

        async def rollback(self):
            return None

    monkeypatch.setattr(admin, "AsyncSessionLocal", Session)
    get_user = AsyncMock()
    monkeypatch.setattr(admin, "get_or_create_user", get_user)
    state = SimpleNamespace(clear=AsyncMock())
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=9000),
        video_note=SimpleNamespace(file_id="file-1"),
        answer=AsyncMock(),
    )
    monkeypatch.setenv("ADMIN_IDS", "9000")

    await admin.add_admin_circle(message, state)

    get_user.assert_not_awaited()
    state.clear.assert_awaited_once()
    message.answer.assert_awaited_once()
    assert "сначала настройте" in message.answer.await_args.args[0].lower()



def test_anonymous_admin_circle_keeps_profile_target_for_anonymous_result(monkeypatch):
    from app.handlers.feed import _profile_link_author_id

    monkeypatch.setenv("ADMIN_IDS", "9000")
    circle = SimpleNamespace(id=55, author_id=20, is_anonymous=True)
    admin_user = SimpleNamespace(id=20, telegram_id=9000)

    assert _profile_link_author_id(circle, admin_user, None) == 20
