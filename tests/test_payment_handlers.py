from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import premium
from app.models.user import User


class PreCheckoutSession:
    def __init__(self, user, prices=None):
        self.user = user
        self.prices = prices or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def scalar(self, _statement):
        return self.user

    async def scalars(self, _statement):
        return [
            SimpleNamespace(
                setting_key=key,
                setting_value=value,
            )
            for key, value in self.prices.items()
        ]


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
@pytest.mark.parametrize(
    ("handler", "callback_data", "configured_key", "price", "payload"),
    [
        (premium.buy_coins, "buy_coins:small", "coins:small", 123, "coins:small:123"),
        (
            premium.buy_premium,
            "buy_premium:month",
            "premium:month",
            234,
            "premium:month:234",
        ),
    ],
)
async def test_purchase_invoice_uses_configured_price_snapshot(
    monkeypatch,
    handler,
    callback_data,
    configured_key,
    price,
    payload,
):
    class SettingsSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalars(self, _statement):
            return [SimpleNamespace(setting_key=configured_key, setting_value=price)]

    message = SimpleNamespace(answer_invoice=AsyncMock())
    callback = SimpleNamespace(
        data=callback_data,
        message=message,
        answer=AsyncMock(),
    )
    monkeypatch.setattr(premium, "AsyncSessionLocal", SettingsSession)

    await handler(callback)

    invoice = message.answer_invoice.await_args.kwargs
    assert invoice["payload"] == payload
    assert invoice["prices"][0].amount == price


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
async def test_pre_checkout_accepts_admin_configured_star_price(monkeypatch):
    user = User(id=1, telegram_id=1)
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(user, {"coins:small": 120}),
    )
    query = _pre_checkout(payload="coins:small:120", amount=120)

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(ok=True)


@pytest.mark.asyncio
async def test_pre_checkout_keeps_legacy_invoice_price_after_admin_change(monkeypatch):
    user = User(id=1, telegram_id=1)
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(user, {"coins:small": 120}),
    )
    query = _pre_checkout(payload="coins:small", amount=100)

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(ok=True)


@pytest.mark.asyncio
async def test_pre_checkout_honors_price_snapshot_after_admin_changes_price(monkeypatch):
    user = User(id=1, telegram_id=1)
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(user, {"coins:small": 120}),
    )
    query = _pre_checkout(
        payload="coins:small:100",
        amount=100,
    )

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(ok=True)


@pytest.mark.asyncio
async def test_pre_checkout_rejects_stars_amount_mismatch(monkeypatch):
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(
            User(id=1, telegram_id=1),
            {"coins:small": 120},
        ),
    )
    query = _pre_checkout(amount=99)

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(
        ok=False,
        error_message="Некорректная сумма оплаты",
    )


@pytest.mark.asyncio
async def test_successful_payment_validates_price_snapshot_and_records_canonical_product(
    monkeypatch,
):
    user = User(id=1, telegram_id=1, balance=0)

    class Session(PreCheckoutSession):
        async def commit(self):
            return None

    session = Session(user, {"coins:small": 120})
    monkeypatch.setattr(premium, "AsyncSessionLocal", lambda: session)
    apply_payment = AsyncMock(return_value=(SimpleNamespace(), True))
    monkeypatch.setattr(premium, "apply_stars_pack_payment", apply_payment)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        successful_payment=SimpleNamespace(
            invoice_payload="coins:small:100",
            telegram_payment_charge_id="charge-1",
            currency="XTR",
            total_amount=100,
        ),
        answer=AsyncMock(),
    )

    await premium.successful_payment(message)

    apply_payment.assert_awaited_once_with(
        session,
        user,
        "charge-1",
        "small",
        100,
        expected_stars=100,
    )
    assert "1 000" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_successful_payment_rejects_amount_not_matching_invoice_snapshot(monkeypatch):
    user = User(id=1, telegram_id=1)
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(user, {"coins:small": 120}),
    )
    apply_payment = AsyncMock()
    monkeypatch.setattr(premium, "apply_stars_pack_payment", apply_payment)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        successful_payment=SimpleNamespace(
            invoice_payload="coins:small:100",
            telegram_payment_charge_id="charge-2",
            currency="XTR",
            total_amount=101,
        ),
        answer=AsyncMock(),
    )

    await premium.successful_payment(message)

    apply_payment.assert_not_awaited()
    assert message.answer.await_args.args[0] == "❌ Некорректная сумма платежа"


@pytest.mark.asyncio
async def test_successful_legacy_invoice_uses_original_fixed_price(monkeypatch):
    user = User(id=1, telegram_id=1, balance=0)

    class Session(PreCheckoutSession):
        async def commit(self):
            return None

    session = Session(user, {"coins:small": 120})
    monkeypatch.setattr(premium, "AsyncSessionLocal", lambda: session)
    apply_payment = AsyncMock(return_value=(SimpleNamespace(), True))
    monkeypatch.setattr(premium, "apply_stars_pack_payment", apply_payment)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        successful_payment=SimpleNamespace(
            invoice_payload="coins:small",
            telegram_payment_charge_id="legacy-charge",
            currency="XTR",
            total_amount=100,
        ),
        answer=AsyncMock(),
    )

    await premium.successful_payment(message)

    apply_payment.assert_awaited_once_with(
        session,
        user,
        "legacy-charge",
        "small",
        100,
        expected_stars=100,
    )
