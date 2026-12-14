from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import admin, categories_admin, premium, profiles, withdrawals


@pytest.mark.asyncio
async def test_legacy_withdrawal_amount_step_redirects_to_stars_finance():
    message = SimpleNamespace(text="9" * 4096, from_user=SimpleNamespace(id=123))
    state = SimpleNamespace(get_data=AsyncMock(), clear=AsyncMock())
    redirect = AsyncMock()
    from unittest.mock import patch

    with patch.object(withdrawals, "_redirect_legacy_withdrawal_to_stars", redirect):
        await withdrawals.receive_withdrawal_amount(message, state)

    redirect.assert_awaited_once_with(message, state)
    state.get_data.assert_not_awaited()


@pytest.mark.asyncio
async def test_creator_price_rejects_huge_amount_before_database_access():
    message = SimpleNamespace(text="9" * 4096, answer=AsyncMock())
    state = SimpleNamespace(get_data=AsyncMock())

    await profiles.creator_onboarding_price(message, state)

    message.answer.assert_awaited_once_with("Максимальная цена — 2147483647 CC.")
    state.get_data.assert_not_awaited()


@pytest.mark.asyncio
async def test_custom_coin_purchase_rejects_huge_amount_before_invoice():
    message = SimpleNamespace(
        text="9" * 4096,
        answer=AsyncMock(),
        answer_invoice=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock())

    await premium.receive_custom_coin_amount(message, state)

    message.answer.assert_awaited_once()
    message.answer_invoice.assert_not_awaited()
    state.clear.assert_not_awaited()


@pytest.mark.asyncio
async def test_category_sort_order_rejects_huge_amount_before_database_access(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    message = SimpleNamespace(
        text="9" * 4096,
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(get_data=AsyncMock())

    await categories_admin.receive_category_order(message, state)

    message.answer.assert_awaited_once_with("Число превышает допустимый диапазон.")
    state.get_data.assert_not_awaited()



@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler",
    [
        admin.receive_admin_coin_pack_amount,
        admin.receive_admin_star_price,
    ],
)
async def test_admin_pricing_rejects_huge_amount_before_reading_fsm(
    monkeypatch,
    handler,
):
    monkeypatch.setenv("ADMIN_IDS", "42")
    message = SimpleNamespace(
        text="9" * 4096,
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(
        clear=AsyncMock(),
        get_data=AsyncMock(),
    )

    await handler(message, state)

    message.answer.assert_awaited_once()
    state.get_data.assert_not_awaited()



@pytest.mark.asyncio
async def test_advertising_task_reward_rejects_huge_amount_before_database_access(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    message = SimpleNamespace(
        text="9" * 4096,
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(),
        clear=AsyncMock(),
    )

    await admin.receive_advertising_task_reward(message, state)

    message.answer.assert_awaited_once_with("Введите целое число от 1 до 1000000 CC.")
    state.get_data.assert_not_awaited()
