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
async def test_new_coin_pack_invoice_snapshots_configured_price_and_coin_amount(monkeypatch):
    class SettingsSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalars(self, _statement):
            return [
                SimpleNamespace(setting_key="coins:popular", setting_value=170),
                SimpleNamespace(setting_key="coins_amount:popular", setting_value=125),
            ]

    message = SimpleNamespace(answer_invoice=AsyncMock())
    callback = SimpleNamespace(
        data="buy_coins:popular",
        message=message,
        answer=AsyncMock(),
    )
    monkeypatch.setattr(premium, "AsyncSessionLocal", SettingsSession)

    await premium.buy_coins(callback)

    invoice = message.answer_invoice.await_args.kwargs
    assert invoice["payload"] == "coins:popular:170:125"
    assert invoice["prices"][0].amount == 170
    assert invoice["prices"][0].label == "125 Circles Coin"


@pytest.mark.asyncio
async def test_custom_coin_amount_creates_invoice_at_two_stars_per_coin():
    class State:
        clear = AsyncMock()

    message = SimpleNamespace(
        text="75",
        answer_invoice=AsyncMock(),
    )

    await premium.receive_custom_coin_amount(message, State())

    invoice = message.answer_invoice.await_args.kwargs
    assert invoice["payload"] == "coins:custom:150:75"
    assert invoice["prices"][0].amount == 150
    assert invoice["prices"][0].label == "75 Circles Coin"


@pytest.mark.asyncio
async def test_pre_checkout_accepts_valid_custom_coin_invoice(monkeypatch):
    user = User(id=1, telegram_id=1)
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: PreCheckoutSession(user),
    )
    query = _pre_checkout(
        payload="coins:custom:150:75",
        amount=150,
    )

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(ok=True)


@pytest.mark.asyncio
async def test_successful_payment_uses_coin_amount_snapshot_from_invoice(monkeypatch):
    user = User(id=1, telegram_id=1, balance=0)

    class Session(PreCheckoutSession):
        async def commit(self):
            return None

    session = Session(user)
    monkeypatch.setattr(premium, "AsyncSessionLocal", lambda: session)
    apply_payment = AsyncMock(return_value=(SimpleNamespace(id=77), True))
    monkeypatch.setattr(premium, "apply_stars_pack_payment", apply_payment)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        successful_payment=SimpleNamespace(
            invoice_payload="coins:popular:180:100",
            telegram_payment_charge_id="charge-pack-snapshot",
            currency="XTR",
            total_amount=180,
        ),
        answer=AsyncMock(),
    )

    await premium.successful_payment(message)

    apply_payment.assert_awaited_once_with(
        session,
        user,
        "charge-pack-snapshot",
        "popular:100",
        180,
        expected_stars=180,
    )
    assert message.answer.await_args.args[0] == "✅ +100 CC зачислено."


@pytest.mark.asyncio
async def test_successful_payment_receipt_includes_first_purchase_bonus(monkeypatch):
    user = User(id=1, telegram_id=1, balance=0)

    class Session(PreCheckoutSession):
        scalar_calls = 0

        async def commit(self):
            return None

        async def scalar(self, _statement):
            self.scalar_calls += 1
            if self.scalar_calls == 1:
                return user
            return SimpleNamespace(amount=25)

    session = Session(user)
    monkeypatch.setattr(premium, "AsyncSessionLocal", lambda: session)
    apply_payment = AsyncMock(return_value=(SimpleNamespace(id=77), True))
    monkeypatch.setattr(premium, "apply_stars_pack_payment", apply_payment)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=1),
        successful_payment=SimpleNamespace(
            invoice_payload="coins:popular:180:100",
            telegram_payment_charge_id="charge-first-bonus",
            currency="XTR",
            total_amount=180,
        ),
        answer=AsyncMock(),
    )

    await premium.successful_payment(message)

    assert message.answer.await_args.args[0] == (
        "✅ +100 CC зачислено.\n"
        "🎁 Бонус к первому пополнению: +25 CC."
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
    apply_payment = AsyncMock(return_value=(SimpleNamespace(id=77), True))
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
    apply_payment = AsyncMock(return_value=(SimpleNamespace(id=77), True))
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


@pytest.mark.asyncio
async def test_partially_spent_coin_pack_is_rejected_before_telegram_refund(monkeypatch):
    user = User(id=1, telegram_id=123, balance=499)
    payment = SimpleNamespace(
        id=77,
        user_id=user.id,
        telegram_charge_id="partially-spent-charge",
        stars=100,
        kind="currency_pack",
        payload="coins:custom:500",
        status="completed",
        refunded_at=None,
    )

    class Session:
        def __init__(self):
            self.scalar_calls = 0
            self.commits = 0

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return payment

        async def commit(self):
            self.commits += 1

    session = Session()
    locks = AsyncMock(return_value=[user])
    preflight = AsyncMock(
        side_effect=ValueError(
            "Пакет уже частично потрачен. Автоматический возврат остановлен "
            "для ручной финансовой сверки."
        )
    )
    monkeypatch.setattr(premium, "lock_user_balances", locks)
    monkeypatch.setattr(premium, "validate_currency_pack_refund", preflight)
    bot = SimpleNamespace(refund_star_payment=AsyncMock())

    with pytest.raises(ValueError, match="частично потрачен"):
        await premium.refund_telegram_payment(
            bot,
            session,
            user,
            payment.telegram_charge_id,
        )

    locks.assert_awaited_once_with(session, (user.id,))
    preflight.assert_awaited_once_with(session, user, payment)
    bot.refund_star_payment.assert_not_awaited()
    assert session.commits == 0
    assert payment.status == "completed"
