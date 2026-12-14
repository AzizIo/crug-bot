from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import profiles
from app.handlers.states import CreatorOnboarding


class IntroSession:
    def __init__(self, values):
        self.values = list(values)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def scalar(self, _statement):
        return self.values.pop(0)


@pytest.mark.asyncio
async def test_creator_intro_is_a_separate_screen_and_does_not_create_a_profile(monkeypatch):
    user = SimpleNamespace(id=1, balance=12, premium_until=None)
    session = IntroSession([user, user, None])
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    create_profile = AsyncMock()
    monkeypatch.setattr(profiles, "get_or_create_profile", create_profile)
    message = SimpleNamespace(answer=AsyncMock())

    await profiles._send_creator_intro(message, telegram_id=123)

    message.answer.assert_awaited_once()
    shown_text = message.answer.await_args.args[0]
    assert shown_text == profiles.CREATOR_INTRO_TEXT
    assert "📊" not in shown_text
    keyboard = message.answer.await_args.kwargs["reply_markup"]
    button = keyboard.inline_keyboard[0][0]
    assert button.text == "🚀 Начать создание анкеты"
    assert button.callback_data == "creator:onboarding:agree"
    create_profile.assert_not_awaited()


def test_creator_intro_uses_short_payout_copy_and_preserves_legacy_text():
    assert "Автору начисляется <b>40%</b>" in profiles.CREATOR_INTRO_TEXT
    assert "Бонусные и промо-CC не учитываются." in profiles.CREATOR_INTRO_TEXT
    assert len(profiles.CREATOR_PAYOUT_COPY) < len(profiles.LEGACY_CREATOR_PAYOUT_COPY)
    assert "Старый баланс VC сохраняется отдельно." in profiles.LEGACY_CREATOR_PAYOUT_COPY
    assert "Доступность автоматического вывода зависит от платёжного партнёра." in (
        profiles.LEGACY_CREATOR_PAYOUT_COPY
    )
    assert "Порог вывода — <b>200 Stars</b>" in profiles.CREATOR_PAYOUT_COPY
    assert "зависит от платёжного партнёра" not in profiles.CREATOR_PAYOUT_COPY


@pytest.mark.asyncio
async def test_my_profile_shows_statistics_with_separate_inline_creator_entry(monkeypatch):
    user = SimpleNamespace(
        id=1,
        telegram_id=123,
        balance=12,
        premium_until=None,
        withdrawable_balance=0,
    )
    session = IntroSession([3, 44, 12, 2])
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)

    text, keyboard = await profiles._own_profile_presentation(
        session,
        user,
        profile=None,
    )

    assert "МОЙ ПРОФИЛЬ" in text
    assert "Одобрено кружков: <b>3</b>" in text
    assert "Просмотров: <b>44</b>" in text
    assert "Баланс: <b>12 CC</b>" in text
    buttons = [
        button
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert [(button.text, button.callback_data) for button in buttons] == [
        ("🌟 Стать автором", "creator:onboarding"),
        ("🔐 Приватность", "profile_privacy"),
        ("🏠 Главное меню", "menu"),
    ]


@pytest.mark.asyncio
async def test_starting_onboarding_does_not_create_profile_before_all_steps(monkeypatch):
    user = SimpleNamespace(id=1)
    session = IntroSession([user, user, None])
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    create_profile = AsyncMock()
    monkeypatch.setattr(profiles, "get_or_create_profile", create_profile)

    state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    await profiles.creator_onboarding_agree(callback, state)

    state.clear.assert_awaited_once()
    state.set_state.assert_awaited_once_with(CreatorOnboarding.photo)
    callback.message.answer.assert_awaited_once()
    assert "Шаг 1 из 4" in callback.message.answer.await_args.args[0]
    create_profile.assert_not_awaited()


def test_creator_settings_require_a_submitted_or_previously_approved_profile():
    draft = SimpleNamespace(moderation_status="draft", has_approved_version=False)
    pending = SimpleNamespace(moderation_status="pending", has_approved_version=False)
    approved = SimpleNamespace(moderation_status="approved", has_approved_version=True)
    previously_approved = SimpleNamespace(moderation_status="rejected", has_approved_version=True)

    assert profiles._profile_setup_complete(None) is False
    assert profiles._profile_setup_complete(draft) is False
    assert profiles._profile_setup_complete(pending) is True
    assert profiles._profile_setup_complete(approved) is True
    assert profiles._profile_setup_complete(previously_approved) is True


def test_creator_onboarding_has_no_age_confirmation_gate():
    keyboard = profiles.creator_intro_keyboard()
    button = keyboard.inline_keyboard[0][0]

    assert "18" not in profiles.CREATOR_INTRO_TEXT
    assert "18" not in button.text
    assert button.callback_data == "creator:onboarding:agree"


@pytest.mark.parametrize(
    ("status", "has_approved_version", "is_blocked", "is_admin", "expected"),
    [
        ("approved", True, False, False, True),
        ("pending", True, False, False, False),
        ("pending", False, False, False, False),
        ("draft", False, False, False, False),
        ("rejected", True, False, False, False),
        ("suspended", True, False, False, False),
        ("approved", True, True, False, False),
        ("approved", True, False, True, False),
    ],
)
def test_only_currently_approved_non_admin_creators_can_publish(
    monkeypatch,
    status,
    has_approved_version,
    is_blocked,
    is_admin,
    expected,
):
    from app.services.marketplace import creator_can_publish

    monkeypatch.setenv("ADMIN_IDS", "999" if is_admin else "")
    user = SimpleNamespace(
        id=1,
        telegram_id=999 if is_admin else 123,
        is_blocked=is_blocked,
        is_anonymous=True,
    )
    profile = SimpleNamespace(
        moderation_status=status,
        has_approved_version=has_approved_version,
        is_hidden=True,
    )

    assert creator_can_publish(user, profile) is expected


def test_approved_author_upload_right_is_independent_from_profile_visibility_and_feed_anonymity(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    from app.services.marketplace import creator_can_publish

    user = SimpleNamespace(
        id=1,
        telegram_id=123,
        is_blocked=False,
        is_anonymous=True,
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        is_hidden=True,
    )

    assert creator_can_publish(user, profile) is True


def test_unapproved_profile_keyboard_does_not_expose_upload_callback():
    profile = SimpleNamespace(
        moderation_status="pending",
        has_approved_version=False,
    )
    keyboard = profiles.profile_keyboard(profile, own=True)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "publish:start" not in callbacks
    assert "profile_manage" in callbacks


@pytest.mark.asyncio
async def test_start_publication_denies_unapproved_profile_and_clears_old_state(monkeypatch):
    from app.handlers import publish

    user = SimpleNamespace(
        id=1,
        telegram_id=123,
        is_blocked=False,
    )
    profile = SimpleNamespace(
        moderation_status="pending",
        has_approved_version=False,
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def __init__(self):
            self.values = [user, profile]

        async def scalar(self, _statement):
            return self.values.pop(0)

    monkeypatch.setattr(publish, "AsyncSessionLocal", Session)
    state = SimpleNamespace(
        clear=AsyncMock(),
        update_data=AsyncMock(),
        set_state=AsyncMock(),
    )

    allowed = await publish._start_publication(state, telegram_id=123)

    assert allowed is False
    state.clear.assert_awaited_once()
    state.update_data.assert_not_awaited()
    state.set_state.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirm_publication_rechecks_approval_before_creating_circle(monkeypatch):
    from app.handlers import publish
    from app.handlers.states import PublishCircle

    user = SimpleNamespace(
        id=1,
        telegram_id=123,
        is_blocked=False,
        full_name="Test creator",
    )
    profile = SimpleNamespace(
        moderation_status="pending",
        has_approved_version=False,
    )

    class Session:
        def __init__(self):
            self.values = [user, profile]
            self.added = []
            self.rolled_back = False
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

        def add(self, value):
            self.added.append(value)

        async def rollback(self):
            self.rolled_back = True

        async def commit(self):
            self.committed = True

        async def flush(self):
            raise AssertionError("Circle must not be inserted for an unapproved creator")

    session = Session()
    monkeypatch.setattr(publish, "AsyncSessionLocal", lambda: session)
    application = AsyncMock()
    monkeypatch.setattr(publish, "_show_creator_application", application)

    state = SimpleNamespace(
        get_state=AsyncMock(return_value=PublishCircle.confirming.state),
        get_data=AsyncMock(return_value={
            "publish_owner_id": 123,
            "publish_file_id": "test-file",
        }),
        clear=AsyncMock(),
    )
    message = SimpleNamespace(edit_text=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=message,
        answer=AsyncMock(),
    )

    await publish.confirm_publication(callback, state)

    assert session.rolled_back is True
    assert session.committed is False
    assert session.added == []
    state.clear.assert_awaited_once()
    callback.answer.assert_awaited_once_with(
        "Загрузка доступна только авторам с одобренной анкетой.",
        show_alert=True,
    )
    application.assert_awaited_once_with(message, 123)


def test_insufficient_balance_actions_do_not_bypass_creator_approval():
    from app.handlers.feed import _insufficient_balance_keyboard

    keyboard = _insufficient_balance_keyboard()
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "profile" in callbacks
    assert "publish:start" not in callbacks


@pytest.mark.asyncio
async def test_confirm_publication_does_not_create_duplicate_circle_after_double_tap(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    from app.handlers import publish
    from app.handlers.states import PublishCircle

    user = SimpleNamespace(
        id=1,
        telegram_id=123,
        is_blocked=False,
        full_name="Test creator",
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
    )

    class Session:
        def __init__(self):
            self.values = [user, profile, 77]
            self.added = []
            self.rolled_back = False
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.values.pop(0)

        def add(self, value):
            self.added.append(value)

        async def rollback(self):
            self.rolled_back = True

        async def commit(self):
            self.committed = True

        async def flush(self):
            raise AssertionError("A duplicate circle must not be inserted")

    session = Session()
    monkeypatch.setattr(publish, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(publish, "_show_creator_application", AsyncMock())

    state = SimpleNamespace(
        get_state=AsyncMock(return_value=PublishCircle.confirming.state),
        get_data=AsyncMock(return_value={
            "publish_owner_id": 123,
            "publish_file_id": "already-used-file",
        }),
        clear=AsyncMock(),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await publish.confirm_publication(callback, state)

    assert session.rolled_back is True
    assert session.committed is False
    assert session.added == []
    state.clear.assert_awaited_once()
    callback.answer.assert_awaited_once_with(
        "Этот кружок уже отправлен на модерацию или опубликован.",
        show_alert=True,
    )


@pytest.mark.asyncio
async def test_admin_author_entry_never_offers_public_creator_onboarding(monkeypatch):
    user = SimpleNamespace(
        id=1,
        telegram_id=999,
        balance=0,
        premium_until=None,
    )
    session = IntroSession([user, user, None, 0, 0, 0, 0])
    monkeypatch.setenv("ADMIN_IDS", "999")
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    message = SimpleNamespace(answer=AsyncMock())

    await profiles._send_creator_intro(message, telegram_id=999)

    body = message.answer.await_args.args[0]
    assert "Анкета администратора всегда анонимна" in body
    assert profiles.CREATOR_INTRO_TEXT not in body
    markup = message.answer.await_args.kwargs["reply_markup"]
    callbacks = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]
    assert "admin:main" in callbacks
    assert "creator:onboarding:agree" not in callbacks


@pytest.mark.asyncio
async def test_admin_cannot_start_public_creator_onboarding(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "999")
    state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=999),
        answer=AsyncMock(),
        message=SimpleNamespace(answer=AsyncMock()),
    )

    await profiles.creator_onboarding_agree(callback, state)

    state.clear.assert_awaited_once()
    state.set_state.assert_not_awaited()
    callback.answer.assert_awaited_once_with(
        "Анкета администратора всегда анонимна. Используйте доверенный импорт.",
        show_alert=True,
    )


def test_admin_profile_keyboard_only_links_to_admin_panel():
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
    )
    keyboard = profiles.profile_keyboard(profile, own=True, is_admin=True)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "admin:main" in callbacks
    assert "publish:start" not in callbacks
    assert "profile_manage" not in callbacks
