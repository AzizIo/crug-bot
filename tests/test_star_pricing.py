import asyncio

import pytest

from app.handlers.premium import _balance_keyboard, _coins_keyboard, _premium_keyboard, _premium_text
from app.services.star_pricing import (
    DEFAULT_STAR_PRICES,
    MAX_STAR_PRICE,
    set_star_price,
)


def test_coin_and_premium_menus_show_configured_star_prices():
    prices = {
        **DEFAULT_STAR_PRICES,
        "coins:small": 23,
        "premium:month": 45,
        "premium:year": 67,
    }

    coin_labels = [
        button.text
        for row in _coins_keyboard(prices).inline_keyboard
        for button in row
    ]
    premium_labels = [
        button.text
        for row in _premium_keyboard(prices).inline_keyboard
        for button in row
    ]

    assert "1 000 CC · 23 ⭐" in coin_labels
    assert "🔥 Популярное: 5 500 CC · 500 ⭐" in coin_labels
    assert "12 000 CC · 1 000 ⭐" in coin_labels
    assert "💎  1 месяц · 45 ⭐" in premium_labels
    assert "💎  1 год · 67 ⭐" in premium_labels
    assert "безлимитные просмотры кружков" in _premium_text().lower()
    assert "ежедневная награда" not in _premium_text().lower()


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("coins:small:123", ("coins:small", "coins:small", 123)),
        ("premium:year:456", ("premium:year", "premium:year", 456)),
        ("coins:small", ("coins:small", "coins:small", None)),
        ("coins:small:0", None),
        ("coins:small:1000001", None),
        ("coins:other:10", None),
        ("premium:month:1:extra", None),
    ],
)
def test_invoice_payload_parsing_preserves_product_and_price_snapshot(
    payload,
    expected,
):
    from app.handlers.premium import _parse_star_invoice_payload

    assert _parse_star_invoice_payload(payload) == expected


@pytest.mark.parametrize(
    ("setting_key", "value"),
    [
        ("invalid:product", 10),
        ("coins:small", 0),
        ("coins:small", MAX_STAR_PRICE + 1),
        ("coins:small", True),
        ("coins:small", 2.5),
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


def test_balance_screen_buttons_open_existing_earning_shop_and_referral_flows():
    rows = _balance_keyboard().inline_keyboard
    callbacks = {
        button.callback_data
        for row in rows
        for button in row
    }

    assert callbacks == {"daily", "coins", "referral", "premium", "menu"}
    assert len(rows[0]) == 2
