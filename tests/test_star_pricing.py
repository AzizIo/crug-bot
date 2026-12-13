import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers.premium import (
    _balance_keyboard,
    _coins_keyboard,
    _premium_keyboard,
    _premium_text,
)
from app.services.star_pricing import (
    COIN_PACKS,
    DEFAULT_STAR_PRICES,
    MAX_COIN_PACK_AMOUNT,
    MAX_STAR_PRICE,
    coin_pack_amount_from_token,
    get_coin_pack_amounts,
    set_coin_pack_amount,
    set_star_price,
)


def test_coin_and_premium_menus_show_prices_and_discount_value():
    coin_labels = [
        button.text
        for row in _coins_keyboard().inline_keyboard
        for button in row
    ]
    premium_labels = [
        button.text
        for row in _premium_keyboard().inline_keyboard
        for button in row
    ]

    assert "25 CC · 50 ⭐" in coin_labels
    assert "50 CC · 100 ⭐" in coin_labels
    assert "🔥 100 CC · 180 ⭐ · выгода 10%" in coin_labels
    assert "💎 250 CC · 400 ⭐ · выгода 20%" in coin_labels
    assert "🚀 500 CC · 750 ⭐ · выгода 25%" in coin_labels
    assert "✍️ Своя сумма" in coin_labels
    assert "💎  1 месяц · 500 ⭐" in premium_labels
    assert not any("год" in label.lower() for label in premium_labels)
    from app.handlers.premium import _balance_text
    assert "2 CC за кружок" in _balance_text(4, [])
    assert "безлимитные просмотры кружков" in _premium_text().lower()
    assert "ежедневная награда" not in _premium_text().lower()


def test_premium_periods_are_monthly_only_but_legacy_annual_payloads_remain_parseable():
    from app.services.star_pricing import PURCHASABLE_PREMIUM_PERIODS
    from app.handlers.premium import _parse_star_invoice_payload

    assert PURCHASABLE_PREMIUM_PERIODS == ("month",)
    assert _parse_star_invoice_payload("premium:year:4000") == (
        "premium:year",
        "premium:year",
        4000,
    )


@pytest.mark.asyncio
async def test_yearly_premium_checkout_is_rejected(monkeypatch):
    from app.handlers import premium

    query = SimpleNamespace(
        invoice_payload="premium:year:4000",
        answer=AsyncMock(),
    )
    monkeypatch.setattr(
        premium,
        "AsyncSessionLocal",
        lambda: pytest.fail("Annual checkout must be rejected before DB access"),
    )

    await premium.pre_checkout(query)

    query.answer.assert_awaited_once_with(
        ok=False,
        error_message="Годовая подписка больше недоступна.",
    )


@pytest.mark.asyncio
async def test_buy_yearly_premium_callback_is_rejected():
    from app.handlers.premium import buy_premium

    callback = SimpleNamespace(
        data="buy_premium:year",
        answer=AsyncMock(),
    )

    await buy_premium(callback)

    callback.answer.assert_awaited_once_with(
        "Годовая подписка больше недоступна.",
        show_alert=True,
    )


def test_coin_menu_uses_admin_configured_price_and_coin_amount():
    prices = {**DEFAULT_STAR_PRICES, "coins:popular": 150}
    coin_amounts = {**COIN_PACKS, "popular": 125}

    labels = [
        button.text
        for row in _coins_keyboard(prices, coin_amounts).inline_keyboard
        for button in row
    ]

    assert "🔥 125 CC · 150 ⭐ · выгода 40%" in labels


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("coins:small:123", ("coins:small", "coins:small", 123)),
        ("premium:year:456", ("premium:year", "premium:year", 456)),
        ("coins:small", ("coins:small", "coins:small", None)),
        ("coins:starter:50:25", ("coins:starter", "coins:starter:25", 50)),
        ("coins:custom:100:50", ("coins:custom", "coins:custom:50", 100)),
        ("coins:small:0", None),
        ("coins:small:1000001", None),
        ("coins:starter:1000001:25", None),
        ("coins:starter:50:0", None),
        ("coins:custom:99:50", None),
        ("coins:other:10", None),
        ("premium:month:1:extra", None),
    ],
)
def test_invoice_payload_parsing_preserves_product_price_and_coin_snapshots(
    payload,
    expected,
):
    from app.handlers.premium import _parse_star_invoice_payload

    assert _parse_star_invoice_payload(payload) == expected


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("starter", 25),
        ("popular:125", 125),
        ("custom:500", 500),
        ("small", 1_000),
        ("medium", 5_500),
        ("starter:0", None),
        ("unknown:25", None),
        ("custom:500001", None),
    ],
)
def test_coin_amount_from_payment_token(token, expected):
    assert coin_pack_amount_from_token(token) == expected


@pytest.mark.parametrize(
    ("setting_key", "value"),
    [
        ("invalid:product", 10),
        ("coins:starter", 0),
        ("coins:starter", MAX_STAR_PRICE + 1),
        ("coins:starter", True),
        ("coins:starter", 2.5),
        ("premium:year", 5000),
    ],
)
def test_invalid_star_prices_are_rejected_before_database_write(
    setting_key,
    value,
):
    class Session:
        async def execute(self, _statement):
            pytest.fail("Invalid configuration must not reach the database")

    with pytest.raises(ValueError):
        asyncio.run(set_star_price(Session(), setting_key, value, 42))


@pytest.mark.parametrize(
    ("pack_id", "value"),
    [
        ("unknown", 10),
        ("starter", 0),
        ("starter", MAX_COIN_PACK_AMOUNT + 1),
        ("starter", True),
        ("starter", 2.5),
    ],
)
def test_invalid_coin_pack_amounts_are_rejected_before_database_write(pack_id, value):
    class Session:
        async def execute(self, _statement):
            pytest.fail("Invalid configuration must not reach the database")

    with pytest.raises(ValueError):
        asyncio.run(set_coin_pack_amount(Session(), pack_id, value, 42))


def test_coin_pack_amounts_load_admin_overrides():
    class Session:
        async def scalars(self, _statement):
            return [
                SimpleNamespace(
                    setting_key="coins_amount:popular",
                    setting_value=125,
                )
            ]

    amounts = asyncio.run(get_coin_pack_amounts(Session()))

    assert amounts["starter"] == 25
    assert amounts["popular"] == 125
    assert amounts["mega"] == 500


def test_balance_screen_buttons_open_existing_earning_shop_and_referral_flows():
    rows = _balance_keyboard().inline_keyboard
    callbacks = {
        button.callback_data
        for row in rows
        for button in row
    }

    assert callbacks == {"daily", "coins", "referral", "premium", "menu"}
    assert len(rows[0]) == 2
