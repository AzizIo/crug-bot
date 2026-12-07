from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import premium
from app.models.user import User


class PreCheckoutSession:
    def __init__(self, user):
        self.user = user

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def scalar(self, _statement):
        return self.user


def _pre_checkout(*, user_id=1, payload="coins:small", currency="XTR", amount=100):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        invoice_payload=payload,
        currency=currency,
        total_amount=amount,
        answer=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_pre_checkout_rejects_unknown_user(monkeypatch):
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(None),
    )
    query = _pre_checkout()

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(
        ok=False,
        error_message="Сначала запустите бота через /start.",
    )


@pytest.mark.asyncio
async def test_pre_checkout_accepts_registered_user_with_exact_stars(monkeypatch):
    user = User(id=1, telegram_id=1)
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(user),
    )
    query = _pre_checkout()

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(ok=True)


@pytest.mark.asyncio
async def test_pre_checkout_rejects_stars_amount_mismatch_without_database_lookup(monkeypatch):
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: pytest.fail("Invalid amount must be rejected before database access"),
    )
    query = _pre_checkout(amount=99)

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(
        ok=False,
        error_message="Некорректная сумма оплаты",
    )
