import pytest
from aiogram.types import User as TelegramUser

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
    def __init__(self, referrer: User | None = None):
        self.referrer = referrer
        self.items = []
        self.scalar_calls = 0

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

    user = await get_or_create_user(session, telegram_user)

    assert user.balance == 60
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
async def test_referral_rewards_are_configurable_and_idempotent(monkeypatch):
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

    assert referrer.balance == 25
    assert user.balance == 110
    assert user.referrer_id == referrer.id
    assert {reward[3] for reward in rewards} == {
        "welcome:2",
        "referral:2",
        "referral-welcome:2",
    }
