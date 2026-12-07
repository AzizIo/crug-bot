import pytest

from app.models.user import User
from app.services.economy import change_balance, daily_reward


class FakeSession:
    def __init__(self):
        self.items = []

    def add(self, item):
        self.items.append(item)

    async def flush(self):
        return None


@pytest.mark.asyncio
async def test_change_balance_rejects_negative():
    user = User(telegram_id=1, balance=10)
    with pytest.raises(ValueError, match="Недостаточно"):
        await change_balance(FakeSession(), user, -11, "spend", "test")


@pytest.mark.asyncio
async def test_change_balance_commits_transaction():
    user = User(telegram_id=1, balance=10)
    session = FakeSession()
    transaction = await change_balance(session, user, 25, "daily", "bonus")
    assert user.balance == 35
    assert transaction.amount == 25
    assert transaction in session.items


@pytest.mark.asyncio
async def test_daily_reward():
    user = User(telegram_id=1, balance=0)
    reward, streak = await daily_reward(FakeSession(), user)
    assert reward == 55
    assert streak == 1
