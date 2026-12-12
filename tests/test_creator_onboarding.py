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
async def test_creator_intro_does_not_create_an_empty_profile(monkeypatch):
    user = SimpleNamespace(id=1, balance=12, premium_until=None)
    session = IntroSession([user, user, None, 0, 0, 0, 0])
    monkeypatch.setattr(profiles, "AsyncSessionLocal", lambda: session)
    create_profile = AsyncMock()
    monkeypatch.setattr(profiles, "get_or_create_profile", create_profile)
    message = SimpleNamespace(answer=AsyncMock())

    await profiles._send_creator_intro(message, telegram_id=123)

    message.answer.assert_awaited_once()
    assert profiles.CREATOR_INTRO_TEXT in message.answer.await_args.args[0]
    assert "📊 Твоя статистика" in message.answer.await_args.args[0]
    create_profile.assert_not_awaited()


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
