from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import moderation


class RewardSession:
    def __init__(self, scalar_values):
        self.scalar_values = list(scalar_values)
        self.author = self.scalar_values[0]

    async def scalar(self, _statement):
        return self.scalar_values.pop(0)

    async def scalars(self, _statement):
        users = [self.author]
        if self.author.referrer_id is not None:
            users.append(SimpleNamespace(id=self.author.referrer_id))
        return users


@pytest.mark.asyncio
async def test_first_circle_approval_grants_creator_and_referral_rewards_once(monkeypatch):
    author = SimpleNamespace(id=5, referrer_id=7)
    circle = SimpleNamespace(id=88)
    session = RewardSession([author, None, 777])

    change_balance = AsyncMock()
    reward_referrer = AsyncMock(return_value=True)
    monkeypatch.setattr(moderation, "change_balance", change_balance)
    monkeypatch.setattr(
        moderation,
        "reward_referrer_for_first_publication",
        reward_referrer,
    )
    monkeypatch.setattr(moderation, "configured_reward", lambda *_args: 3)

    result = await moderation.award_circle_approval_rewards(
        session,
        circle,
        author,
    )

    assert result == (6, 777, 3)
    change_balance.assert_awaited_once()
    assert change_balance.await_args.args[2] == 6
    assert change_balance.await_args.kwargs["idempotency_key"] == (
        "circle-approval-reward:88"
    )
    reward_referrer.assert_awaited_once_with(session, 5)


@pytest.mark.asyncio
async def test_resubmitted_circle_does_not_repeat_creator_or_referral_rewards(monkeypatch):
    author = SimpleNamespace(id=5, referrer_id=7)
    circle = SimpleNamespace(id=88)
    session = RewardSession([author, 123])

    change_balance = AsyncMock()
    reward_referrer = AsyncMock(return_value=False)
    monkeypatch.setattr(moderation, "change_balance", change_balance)
    monkeypatch.setattr(
        moderation,
        "reward_referrer_for_first_publication",
        reward_referrer,
    )

    result = await moderation.award_circle_approval_rewards(
        session,
        circle,
        author,
    )

    assert result == (0, None, 0)
    change_balance.assert_not_awaited()
    reward_referrer.assert_awaited_once_with(session, 5)
