from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.services.marketplace import is_public_author


@pytest.mark.asyncio
async def test_own_profile_explains_paid_40_percent_creator_share(monkeypatch):
    from app.handlers import profiles

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return 0

    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_SHARE_PERCENT", "40")
    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    profile = SimpleNamespace(nickname="Автор", description="", moderation_status="draft")
    user = SimpleNamespace(id=1, withdrawable_balance=0)

    text = await profiles.public_profile_text(profile, user, own=True)

    assert "разовый бонус 6 cc" in text.lower()
    assert "ваша доля — 40%" in text.lower()
    assert "с оплаченной части просмотров" in text.lower()
    assert "бонусные cc не формируют выводимый доход" in text.lower()
    assert "финансы автора" in text.lower()


def test_creator_onboarding_explains_approval_bonus_and_paid_revenue_share():
    from app.handlers.profiles import CREATOR_INTRO_TEXT, LEGACY_CREATOR_PAYOUT_COPY

    assert "разовый бонус 6 cc" in CREATOR_INTRO_TEXT.lower()
    assert "40%" in CREATOR_INTRO_TEXT
    assert "бонусные и промо-cc не учитываются" in CREATOR_INTRO_TEXT.lower()
    assert "40% по умолчанию" in LEGACY_CREATOR_PAYOUT_COPY
    assert "бонусные и промо-cc не создают выводимый доход" in LEGACY_CREATOR_PAYOUT_COPY.lower()
    assert "Старый баланс VC сохраняется отдельно." in LEGACY_CREATOR_PAYOUT_COPY


def test_old_withdrawable_balance_does_not_expose_a_payout_button():
    from app.handlers.profiles import profile_keyboard

    profile = SimpleNamespace()
    keyboard = profile_keyboard(profile, own=True, has_withdrawable_balance=True)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "creator:withdrawal:start" not in callbacks


@pytest.mark.parametrize(
    ("is_blocked", "is_anonymous", "telegram_id", "admin_ids", "expected"),
    [
        (False, True, 101, "", False),
        (False, False, 101, "101,202", False),
        (True, False, 303, "", False),
        (False, False, 303, "101,202", True),
    ],
)
def test_public_author_policy_hides_anonymous_blocked_and_admin_accounts(
    monkeypatch,
    is_blocked,
    is_anonymous,
    telegram_id,
    admin_ids,
    expected,
):
    monkeypatch.setenv("ADMIN_IDS", admin_ids)
    user = SimpleNamespace(
        is_blocked=is_blocked,
        is_anonymous=is_anonymous,
        telegram_id=telegram_id,
    )

    assert is_public_author(user) is expected


@pytest.mark.asyncio
async def test_profile_discovery_query_excludes_anonymous_users_and_admins(monkeypatch):
    from app.services.marketplace import claim_next_creator_profile

    monkeypatch.setenv("ADMIN_IDS", "101, 202")
    viewer = SimpleNamespace(id=1)
    statements = []

    class Session:
        async def scalar(self, statement):
            statements.append(statement)
            return viewer if len(statements) == 1 else None

    result = await claim_next_creator_profile(Session(), viewer_telegram_id=999)

    assert result == (None, 0, 0)
    assert len(statements) == 2
    sql = str(
        statements[1].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "users.is_anonymous IS false" in sql
    assert "users.telegram_id NOT IN" in sql
    assert "101" in sql and "202" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_anonymous", "admin_ids"),
    [
        (True, ""),
        (False, "42"),
    ],
)
async def test_bundle_service_rejects_anonymous_and_admin_authors_before_charging(
    monkeypatch,
    is_anonymous,
    admin_ids,
):
    from app.services import bundles as bundle_service

    monkeypatch.setenv("ADMIN_IDS", admin_ids)
    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(
        id=2,
        telegram_id=42,
        is_blocked=False,
        is_anonymous=is_anonymous,
    )
    bundle = SimpleNamespace(
        id=5,
        author_id=author.id,
        is_full_collection=True,
        is_active=True,
        price=10,
    )

    class Session:
        scalar_calls = 0

        async def get(self, *_args):
            return bundle

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return bundle if self.scalar_calls == 1 else None

    async def lock_user_balances(_session, _user_ids):
        return [buyer, author]

    monkeypatch.setattr(bundle_service, "lock_user_balances", lock_user_balances)

    with pytest.raises(ValueError, match="Набор автора недоступен"):
        await bundle_service.purchase_author_bundle(Session(), buyer, bundle.id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_anonymous", "admin_ids"),
    [
        (True, ""),
        (False, "42"),
    ],
)
async def test_public_bundle_route_does_not_disclose_hidden_author_profile(
    monkeypatch,
    is_anonymous,
    admin_ids,
):
    from app.handlers import bundles

    monkeypatch.setenv("ADMIN_IDS", admin_ids)
    author = SimpleNamespace(
        id=2,
        telegram_id=42,
        is_blocked=False,
        is_anonymous=is_anonymous,
    )
    profile = SimpleNamespace(
        is_hidden=False,
        moderation_status="approved",
        has_approved_version=True,
        nickname="Private profile",
    )
    bundle = SimpleNamespace(id=5, is_active=True)

    class Session:
        def __init__(self):
            self.scalar_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, *_args):
            return author

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return profile if self.scalar_calls == 1 else bundle

    monkeypatch.setattr(bundles, "AsyncSessionLocal", Session)
    callback = SimpleNamespace(
        data="author_bundle:public:2",
        from_user=SimpleNamespace(id=999),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await bundles.show_public_bundles(callback)

    callback.message.answer.assert_not_awaited()
    callback.answer.assert_awaited_once_with(
        "Полная коллекция автора недоступна",
        show_alert=True,
    )



@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_anonymous", "is_hidden", "admin_ids", "expect_profile_button", "expect_contact_button"),
    [
        (False, False, "", True, True),
        (True, False, "", False, True),
        (False, True, "", False, True),
        (False, False, "42", False, False),
    ],
)
async def test_rating_refresh_preserves_contact_sale_without_leaking_hidden_profile(
    monkeypatch,
    is_anonymous,
    is_hidden,
    admin_ids,
    expect_profile_button,
    expect_contact_button,
):
    from app.handlers import feed

    monkeypatch.setenv("ADMIN_IDS", admin_ids)
    author = SimpleNamespace(
        id=22,
        telegram_id=42,
        username="sample_author",
        is_blocked=False,
        is_anonymous=is_anonymous,
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        is_hidden=is_hidden,
        allow_contact_purchase=True,
    )

    class Session:
        def __init__(self):
            self.values = [author, profile]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

    monkeypatch.setattr(feed, "AsyncSessionLocal", Session)
    monkeypatch.setattr(feed, "_admin_circle_author_is_configured", AsyncMock(return_value=False))
    circle = SimpleNamespace(
        id=10,
        author_id=author.id,
        is_anonymous=False,
        likes=1,
        dislikes=0,
    )
    state = SimpleNamespace(get_data=AsyncMock(return_value={}))
    message = SimpleNamespace(edit_reply_markup=AsyncMock())
    callback = SimpleNamespace(message=message)

    await feed._refresh_card_keyboard(callback, state, circle, rating=1)

    markup = message.edit_reply_markup.await_args.kwargs["reply_markup"]
    callbacks = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]
    assert any(value.startswith("profile_author:") for value in callbacks) is expect_profile_button
    assert ("contact_buy:22" in callbacks) is expect_contact_button



def test_marketplace_admin_filter_uses_strict_bounded_allowlist(monkeypatch):
    from app.services.marketplace import configured_admin_telegram_ids

    monkeypatch.setenv(
        "ADMIN_IDS",
        "42,900000001,²,١,9223372036854775808,-1",
    )

    assert configured_admin_telegram_ids() == {42, 900000001}


@pytest.mark.asyncio
async def test_privacy_anonymous_setting_does_not_change_contact_consent(monkeypatch):
    from app.handlers import profiles

    user = SimpleNamespace(
        id=1,
        telegram_id=101,
        is_anonymous=False,
        username="sample_user",
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        allow_contact_purchase=True,
    )

    class Session:
        commits = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            self.commits += 1

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles,
        "_find_creator_profile",
        AsyncMock(return_value=profile),
    )
    callback = SimpleNamespace(
        data="privacy_anonymous_set:1",
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.set_privacy_anonymous(callback)
    await profiles.set_privacy_anonymous(callback)

    assert user.is_anonymous is True
    assert profile.allow_contact_purchase is True
    assert session.commits == 2
    assert callback.message.edit_text.await_count == 2


@pytest.mark.asyncio
async def test_contact_consent_can_be_enabled_while_feed_anonymity_is_on(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    from app.handlers import profiles

    user = SimpleNamespace(id=1, telegram_id=101, is_anonymous=True, username="contact_author")
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        allow_contact_purchase=False,
        is_hidden=False,
    )

    class Session:
        committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            self.committed = True

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles,
        "_find_creator_profile",
        AsyncMock(return_value=profile),
    )
    callback = SimpleNamespace(
        data="privacy_contact_set:1",
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.set_privacy_contact(callback)

    assert profile.allow_contact_purchase is True
    assert session.committed is True
    callback.message.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_contact_consent_setting_is_idempotent(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    from app.handlers import profiles

    user = SimpleNamespace(id=1, telegram_id=101, is_anonymous=False, username="contact_author")
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        allow_contact_purchase=False,
    )

    class Session:
        commits = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            self.commits += 1

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles,
        "_find_creator_profile",
        AsyncMock(return_value=profile),
    )
    callback = SimpleNamespace(
        data="privacy_contact_set:1",
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.set_privacy_contact(callback)
    await profiles.set_privacy_contact(callback)

    assert profile.allow_contact_purchase is True
    assert session.commits == 2
    assert callback.message.edit_text.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "callback_data"),
    [
        ("privacy_toggle", "privacy_contact_toggle"),
        ("privacy_anonymous_toggle_legacy", "privacy_anonymous_toggle"),
    ],
)
async def test_legacy_privacy_toggle_callbacks_only_refresh_screen(
    monkeypatch,
    handler,
    callback_data,
):
    from app.handlers import profiles

    refresh = AsyncMock()
    monkeypatch.setattr(profiles, "privacy", refresh)
    callback = SimpleNamespace(
        data=callback_data,
        from_user=SimpleNamespace(id=101),
        answer=AsyncMock(),
    )

    await getattr(profiles, handler)(callback)

    refresh.assert_awaited_once_with(callback)


def test_privacy_screen_separates_profile_visibility_from_contact_sale(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    from app.handlers.profiles import _privacy_content

    profile = SimpleNamespace(
        is_hidden=True,
        allow_contact_purchase=True,
        moderation_status="approved",
        has_approved_version=True,
    )
    user = SimpleNamespace(is_anonymous=False, telegram_id=101)

    text, keyboard = _privacy_content(profile, user)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "скрыта" in text
    assert "Продажа контакта" in text
    assert "включена" in text
    assert "privacy_profile_set:0" in callbacks
    assert "privacy_contact_set:0" in callbacks


@pytest.mark.asyncio
async def test_author_can_hide_profile_without_disabling_contact_sale(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    from app.handlers import profiles

    user = SimpleNamespace(id=1, telegram_id=101, is_anonymous=False)
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        is_hidden=False,
        allow_contact_purchase=True,
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            return None

    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    monkeypatch.setattr(profiles, "_find_creator_profile", AsyncMock(return_value=profile))
    callback = SimpleNamespace(
        data="privacy_profile_set:1",
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.set_privacy_profile_visibility(callback)

    assert profile.is_hidden is True
    assert profile.allow_contact_purchase is True
    callback.answer.assert_awaited_once_with(
        "Анкета отключена — для других вы анонимны"
    )


def test_contact_sale_eligibility_ignores_feed_anonymity_and_hidden_profile(monkeypatch):
    from app.services.marketplace import can_purchase_author_contact, is_public_author

    monkeypatch.setenv("ADMIN_IDS", "999")
    author = SimpleNamespace(
        telegram_id=101,
        username="sample_author",
        is_blocked=False,
        is_anonymous=True,
    )
    hidden_profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        is_hidden=True,
        allow_contact_purchase=True,
    )

    assert is_public_author(author) is False
    assert can_purchase_author_contact(author, hidden_profile) is True
    assert can_purchase_author_contact(
        SimpleNamespace(**{**author.__dict__, "telegram_id": 999}),
        hidden_profile,
    ) is False


def test_feed_keyboard_can_offer_contact_without_exposing_author_profile():
    from app.handlers.feed import feed_keyboard

    keyboard = feed_keyboard(
        circle_id=77,
        index=0,
        author_id=None,
        contact_author_id=22,
    )
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "contact_buy:22" in callbacks
    assert not any(value.startswith("profile_author:") for value in callbacks)


def test_admin_privacy_screen_is_always_anonymous_and_contact_sale_enabled(monkeypatch):
    from app.handlers.profiles import _privacy_content

    monkeypatch.setenv("ADMIN_IDS", "999")
    user = SimpleNamespace(telegram_id=999, is_anonymous=False)
    profile = SimpleNamespace(is_hidden=False, allow_contact_purchase=False)

    text, keyboard = _privacy_content(profile, user)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "Анкета автора: <b>скрыта" in text
    assert "Продажа контакта: <b>включена</b>" in text
    assert "privacy_profile_set:" not in str(callbacks)
    assert "privacy_contact_set:" not in str(callbacks)


@pytest.mark.asyncio
async def test_admin_visibility_action_restores_fixed_anonymous_contact_policy(monkeypatch):
    from app.handlers import profiles

    monkeypatch.setenv("ADMIN_IDS", "999")
    user = SimpleNamespace(id=1, telegram_id=999, is_anonymous=False)
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        is_hidden=False,
        allow_contact_purchase=False,
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            return None

    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    monkeypatch.setattr(profiles, "_find_creator_profile", AsyncMock(return_value=profile))
    callback = SimpleNamespace(
        data="privacy_profile_set:0",
        from_user=SimpleNamespace(id=999),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.set_privacy_profile_visibility(callback)

    assert profile.is_hidden is True
    assert profile.allow_contact_purchase is True
    callback.answer.assert_awaited_once_with(
        "Анкета администратора всегда анонимна",
        show_alert=True,
    )


@pytest.mark.asyncio
async def test_admin_circle_author_profile_is_reported_as_anonymous(monkeypatch):
    from app.handlers import profiles

    monkeypatch.setenv("ADMIN_IDS", "999")
    admin_user = SimpleNamespace(
        id=1,
        telegram_id=999,
        is_anonymous=True,
        is_blocked=False,
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return admin_user

    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    callback = SimpleNamespace(
        data="profile_author:1",
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.show_public_profile(callback)

    callback.message.answer.assert_not_awaited()
    callback.answer.assert_awaited_once_with(
        "Пользователь анонимен",
        show_alert=True,
    )


@pytest.mark.asyncio
async def test_contact_sale_cannot_be_enabled_without_telegram_username(monkeypatch):
    from app.handlers import profiles

    user = SimpleNamespace(
        id=1,
        telegram_id=101,
        is_anonymous=False,
        username=None,
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        allow_contact_purchase=False,
        is_hidden=False,
    )

    class Session:
        committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            self.committed = True

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(profiles, "_find_creator_profile", AsyncMock(return_value=profile))
    callback = SimpleNamespace(
        data="privacy_contact_set:1",
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.set_privacy_contact(callback)

    assert profile.allow_contact_purchase is False
    assert session.committed is False
    callback.answer.assert_awaited_once_with(
        "Чтобы продавать контакт, добавьте действующий Telegram @username в настройки Telegram.",
        show_alert=True,
    )
    callback.message.edit_text.assert_not_awaited()





@pytest.mark.asyncio
async def test_non_creator_can_enable_account_anonymity_without_creator_profile(monkeypatch):
    from app.handlers import profiles

    monkeypatch.setenv("ADMIN_IDS", "")
    user = SimpleNamespace(
        id=10,
        telegram_id=3400000000,
        username="ordinary_user",
        is_anonymous=False,
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        async def commit(self):
            return None

    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    monkeypatch.setattr(profiles, "_find_creator_profile", AsyncMock(return_value=None))
    callback = SimpleNamespace(
        data="privacy_anonymous_set:1",
        from_user=SimpleNamespace(id=3400000000),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.set_privacy_anonymous(callback)

    assert user.is_anonymous is True
    assert "Анкета автора: <b>не создана</b>" in callback.message.edit_text.await_args.args[0]
    callback.answer.assert_awaited_once_with("Анонимность включена")


def test_non_creator_profile_menu_exposes_privacy_settings(monkeypatch):
    from app.handlers.profiles import own_profile_keyboard

    monkeypatch.setenv("ADMIN_IDS", "")
    user = SimpleNamespace(telegram_id=101)
    keyboard = own_profile_keyboard(user, None)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "profile_privacy" in callbacks
    assert "creator:onboarding" in callbacks


@pytest.mark.asyncio
async def test_public_author_profile_includes_approved_photo_file_id(monkeypatch):
    from app.handlers import profiles

    monkeypatch.setenv("ADMIN_IDS", "")
    user = SimpleNamespace(
        id=52,
        telegram_id=5200,
        username="creator_52",
        is_anonymous=False,
        is_blocked=False,
    )
    profile = SimpleNamespace(
        id=88,
        user_id=user.id,
        nickname="Автор с фото",
        description="",
        photo_file_id="approved-profile-photo-file-id",
        is_hidden=False,
        allow_contact_purchase=False,
        moderation_status="approved",
        has_approved_version=True,
    )

    class Session:
        def __init__(self):
            self.values = [user, profile, 0]
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

        async def commit(self):
            self.committed = True

    session = Session()
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        profiles,
        "public_profile_text",
        AsyncMock(return_value="<b>ПРОФИЛЬ АВТОРА</b>"),
    )

    callback = SimpleNamespace(
        data=f"profile_author:{user.id}",
        from_user=SimpleNamespace(id=9000),
        message=SimpleNamespace(
            answer=AsyncMock(),
            answer_photo=AsyncMock(),
        ),
        answer=AsyncMock(),
    )

    await profiles.show_public_profile(callback)

    callback.message.answer_photo.assert_awaited_once()
    photo_call = callback.message.answer_photo.await_args
    assert photo_call.kwargs["photo"] == "approved-profile-photo-file-id"
    assert photo_call.kwargs["caption"] == "<b>ПРОФИЛЬ АВТОРА</b>"
    assert photo_call.kwargs["reply_markup"] is not None
    callback.message.answer.assert_not_awaited()
    callback.answer.assert_awaited_once()
    assert session.committed is True


@pytest.mark.asyncio
async def test_public_author_profile_falls_back_to_text_when_photo_file_id_is_invalid():
    from aiogram.exceptions import TelegramBadRequest

    from app.handlers.profiles import _send_public_profile_card

    class Message:
        def __init__(self):
            self.answer_photo = AsyncMock(
                side_effect=TelegramBadRequest(
                    method=SimpleNamespace(),
                    message="wrong file identifier",
                )
            )
            self.answer = AsyncMock()

    message = Message()
    profile = SimpleNamespace(id=88, photo_file_id="stale-file-id")
    keyboard = SimpleNamespace()

    await _send_public_profile_card(
        message,
        profile,
        "<b>ПРОФИЛЬ АВТОРА</b>",
        keyboard,
    )

    message.answer_photo.assert_awaited_once()
    message.answer.assert_awaited_once_with(
        "<b>ПРОФИЛЬ АВТОРА</b>",
        reply_markup=keyboard,
    )

@pytest.mark.asyncio
async def test_old_vc_balance_is_explained_without_claiming_all_withdrawals_are_disabled(monkeypatch):
    from app.handlers import profiles

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return 0

    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_SHARE_PERCENT", "40")
    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    profile = SimpleNamespace(nickname="Автор", description="", moderation_status="draft")
    user = SimpleNamespace(id=1, withdrawable_balance=125)

    text = await profiles.public_profile_text(profile, user, own=True)

    assert "Старый баланс VC хранится отдельно и не конвертируется в Stars." in text
    assert "Выплаты временно отключены" not in text
