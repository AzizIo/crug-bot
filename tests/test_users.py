import pytest
import unittest.mock
from aiogram.types import User as TelegramUser
from unittest.mock import AsyncMock
from sqlalchemy.exc import IntegrityError

from app.handlers.start import _parse_referrer_id
from app.models.user import User
from app.services.users import get_or_create_user


@pytest.mark.parametrize(
    ("parameter", "expected"),
    [
        ("ref_123", 123),
        ("123", None),
        ("ref_0", None),
        ("ref_-1", None),
        ("ref_９", None),
        ("ref_9223372036854775808", None),
        ("ref_" + "9" * 5000, None),
        ("ref_not-a-number", None),
        (None, None),
    ],
)
def test_referrer_start_parameter_is_bounded(parameter, expected):
    assert _parse_referrer_id(parameter) == expected


class RegistrationSession:
    class Savepoint:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    def __init__(self, referrer: User | None = None):
        self.referrer = referrer
        self.items = []
        self.scalar_calls = 0

    def begin_nested(self):
        return self.Savepoint()

    async def scalar(self, _statement):
        self.scalar_calls += 1
        return None if self.scalar_calls == 1 else self.referrer

    def add(self, item):
        self.items.append(item)

    async def flush(self):
        for item in self.items:
            if item.id is None:
                item.id = 2
            if item.balance is None:
                item.balance = 0


@pytest.mark.asyncio
async def test_new_user_receives_configurable_start_bonus(monkeypatch):
    monkeypatch.setenv("START_BONUS_CC", "60")
    session = RegistrationSession()

    async def apply_balance(_session, user, amount, *_args, **_kwargs):
        user.balance += amount

    monkeypatch.setattr("app.services.economy.change_balance", apply_balance)
    telegram_user = TelegramUser(id=20, is_bot=False, first_name="New")

    user, created = await get_or_create_user(
        session,
        telegram_user,
        return_created=True,
    )

    assert user.balance == 60
    assert created is True
    assert session.scalar_calls == 1


@pytest.mark.asyncio
async def test_new_user_cannot_refer_themselves(monkeypatch):
    monkeypatch.setenv("START_BONUS_CC", "0")
    session = RegistrationSession()

    async def unexpected_balance_change(*_args, **_kwargs):
        pytest.fail("No rewards should be granted")

    monkeypatch.setattr("app.services.economy.change_balance", unexpected_balance_change)
    telegram_user = TelegramUser(id=20, is_bot=False, first_name="New")

    user = await get_or_create_user(session, telegram_user, referrer_id=telegram_user.id)

    assert user.referrer_id is None
    assert session.scalar_calls == 1


@pytest.mark.asyncio
async def test_referral_registration_awards_only_welcome_bonus(monkeypatch):
    monkeypatch.setenv("START_BONUS_CC", "100")
    monkeypatch.setenv("REFERRAL_BONUS_CC", "25")
    monkeypatch.setenv("REFERRAL_WELCOME_BONUS_CC", "10")
    referrer = User(id=1, telegram_id=10, balance=0)
    session = RegistrationSession(referrer)
    rewards = []

    async def apply_balance(_session, user, amount, kind, _description, idempotency_key):
        user.balance += amount
        rewards.append((user.id, amount, kind, idempotency_key))

    monkeypatch.setattr("app.services.economy.change_balance", apply_balance)
    telegram_user = TelegramUser(id=20, is_bot=False, first_name="Referred")

    user = await get_or_create_user(session, telegram_user, referrer_id=referrer.telegram_id)

    assert referrer.balance == 0
    assert user.balance == 110
    assert user.referrer_id == referrer.id
    assert {reward[3] for reward in rewards} == {
        "welcome:2",
        "referral-welcome:2",
    }


@pytest.mark.asyncio
async def test_start_notifies_inviter_when_new_referral_registers(monkeypatch):
    from types import SimpleNamespace

    from app.handlers import start

    inviter = User(id=1, telegram_id=10, balance=0)
    referred = User(id=2, telegram_id=20, referrer_id=inviter.id)

    class Session:
        scalar_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return inviter.telegram_id

        async def commit(self):
            return None

    bot = SimpleNamespace(send_message=AsyncMock())
    message = SimpleNamespace(
        text="/start ref_10",
        from_user=SimpleNamespace(
            id=20,
            username=None,
            full_name="New user",
        ),
        bot=bot,
        answer=AsyncMock(),
    )
    monkeypatch.setattr(start, "AsyncSessionLocal", Session)
    monkeypatch.setattr(start, "_clear_feed", AsyncMock())
    monkeypatch.setattr(start, "get_or_create_user", AsyncMock(return_value=(referred, True)))
    monkeypatch.setattr(
        start,
        "check_sponsor_membership",
        AsyncMock(return_value=(True, [])),
    )
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setenv("START_BONUS_CC", "100")
    monkeypatch.setenv("REFERRAL_WELCOME_BONUS_CC", "10")
    monkeypatch.setenv("REFERRAL_BONUS_CC", "25")

    await start.cmd_start(message, SimpleNamespace())

    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.args[0] == 10
    assert "зарегистрировался" in bot.send_message.await_args.args[1]
    assert "110 CC" in bot.send_message.await_args.args[1]
    assert "25 CC" in bot.send_message.await_args.args[1]
    message.answer.assert_awaited_once()



@pytest.mark.asyncio
async def test_concurrent_start_recovers_existing_user_without_duplicate_bonuses(monkeypatch):
    existing = User(
        id=2,
        telegram_id=20,
        username="new_name",
        full_name="Updated Name",
        balance=5,
    )

    class RaceSession:
        scalar_calls = 0
        added = None
        savepoint_rolled_back = False

        class Savepoint:
            def __init__(self, session):
                self.session = session

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, _exc, _tb):
                self.session.savepoint_rolled_back = exc_type is not None
                return False

        def begin_nested(self):
            return self.Savepoint(self)

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return None if self.scalar_calls == 1 else existing

        def add(self, user):
            self.added = user

        async def flush(self):
            raise IntegrityError(
                "INSERT INTO users",
                {},
                RuntimeError("duplicate telegram_id from concurrent /start"),
            )

    session = RaceSession()
    unexpected_bonus = AsyncMock(
        side_effect=AssertionError("Concurrent registration must not duplicate bonuses")
    )
    monkeypatch.setattr("app.services.economy.change_balance", unexpected_bonus)

    telegram_user = TelegramUser(
        id=20,
        is_bot=False,
        first_name="Updated",
        last_name="Name",
        username="new_name",
    )
    user, created = await get_or_create_user(
        session,
        telegram_user,
        return_created=True,
    )

    assert user is existing
    assert created is False
    assert user.username == "new_name"
    assert user.full_name == "Updated Name"
    assert session.savepoint_rolled_back is True
    assert session.scalar_calls == 2
    unexpected_bonus.assert_not_awaited()



@pytest.mark.asyncio
async def test_start_notifies_each_admin_about_only_a_new_user(monkeypatch):
    from types import SimpleNamespace

    from app.handlers import start

    new_user = User(
        id=2,
        telegram_id=20,
        username="new_user",
        full_name="<New & User>",
        balance=0,
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return None

        async def commit(self):
            return None

    bot = SimpleNamespace(send_message=AsyncMock())
    message = SimpleNamespace(
        text="/start",
        from_user=SimpleNamespace(
            id=20,
            username="new_user",
            full_name="<New & User>",
        ),
        bot=bot,
        answer=AsyncMock(),
    )
    monkeypatch.setattr(start, "AsyncSessionLocal", Session)
    monkeypatch.setattr(start, "_clear_feed", AsyncMock())
    register = AsyncMock(return_value=(new_user, True))
    monkeypatch.setattr(start, "get_or_create_user", register)
    monkeypatch.setattr(
        start,
        "check_sponsor_membership",
        AsyncMock(return_value=(True, [])),
    )
    monkeypatch.setenv("ADMIN_IDS", "42,43")

    await start.cmd_start(message, SimpleNamespace())

    assert bot.send_message.await_count == 2
    for call, admin_id in zip(bot.send_message.await_args_list, (42, 43)):
        assert call.args[0] == admin_id
        text = call.args[1]
        assert "Новый пользователь" in text
        assert "&lt;New &amp; User&gt;" in text
        assert "@new_user" in text
        assert "20" in text
        assert call.kwargs["parse_mode"] == "HTML"
    register.assert_awaited_once_with(
        unittest.mock.ANY,
        message.from_user,
        None,
        return_created=True,
    )
    message.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_start_does_not_notify_admin_for_existing_user(monkeypatch):
    from types import SimpleNamespace

    from app.handlers import start

    existing_user = User(id=2, telegram_id=20, username="member", full_name="Member")

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return None

        async def commit(self):
            return None

    bot = SimpleNamespace(send_message=AsyncMock())
    message = SimpleNamespace(
        text="/start",
        from_user=SimpleNamespace(id=20, username="member", full_name="Member"),
        bot=bot,
        answer=AsyncMock(),
    )
    monkeypatch.setattr(start, "AsyncSessionLocal", Session)
    monkeypatch.setattr(start, "_clear_feed", AsyncMock())
    monkeypatch.setattr(
        start,
        "get_or_create_user",
        AsyncMock(return_value=(existing_user, False)),
    )
    monkeypatch.setattr(
        start,
        "check_sponsor_membership",
        AsyncMock(return_value=(True, [])),
    )
    monkeypatch.setenv("ADMIN_IDS", "42")

    await start.cmd_start(message, SimpleNamespace())

    bot.send_message.assert_not_awaited()
