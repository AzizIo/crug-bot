from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.services import retention


@pytest.mark.asyncio
async def test_advertising_task_completion_uses_locked_opt_out_state(monkeypatch):
    stale_user = SimpleNamespace(id=7, disable_ads=False)
    locked_user = SimpleNamespace(id=7, disable_ads=True)
    lock_users = AsyncMock(return_value=[locked_user])
    monkeypatch.setattr(retention, "lock_user_balances", lock_users)

    session = SimpleNamespace(scalar=AsyncMock())

    with pytest.raises(ValueError, match="Рекламные задания отключены"):
        await retention.complete_advertising_task(
            session,
            stale_user,
            "daily-channel",
            membership_verified=True,
        )

    lock_users.assert_awaited_once_with(session, [stale_user.id])
    session.scalar.assert_not_awaited()


@pytest.mark.asyncio
async def test_advertising_task_completion_awards_locked_user(monkeypatch):
    stale_user = SimpleNamespace(id=7, disable_ads=False)
    locked_user = SimpleNamespace(id=7, disable_ads=False)
    task = SimpleNamespace(
        id=11,
        code="daily-channel",
        is_active=True,
        channel_id="@example",
        reward_kind="cc",
        reward_amount=5,
    )
    lock_users = AsyncMock(return_value=[locked_user])
    monkeypatch.setattr(retention, "lock_user_balances", lock_users)
    credit = AsyncMock()
    monkeypatch.setattr(retention, "change_balance", credit)

    session = SimpleNamespace(
        scalar=AsyncMock(side_effect=[task, None]),
        add=Mock(),
        flush=AsyncMock(),
    )

    result = await retention.complete_advertising_task(
        session,
        stale_user,
        task.code,
        membership_verified=True,
    )

    assert result == (task, True)
    lock_users.assert_awaited_once_with(session, [stale_user.id])
    session.add.assert_called_once()
    session.flush.assert_awaited_once()
    credit.assert_awaited_once_with(
        session,
        locked_user,
        task.reward_amount,
        "advertising_task",
        f"Награда за задание #{task.code}",
        idempotency_key=f"advertising-task:{locked_user.id}:{task.code}",
    )


@pytest.mark.asyncio
async def test_advertising_opt_out_updates_the_locked_user_row(monkeypatch):
    stale_user = SimpleNamespace(id=7, disable_ads=False)
    locked_user = SimpleNamespace(id=7, disable_ads=False)
    lock_users = AsyncMock(return_value=[locked_user])
    monkeypatch.setattr(retention, "lock_user_balances", lock_users)
    session = SimpleNamespace(flush=AsyncMock())

    await retention.set_advertising_enabled(session, stale_user, False)

    lock_users.assert_awaited_once_with(session, [stale_user.id])
    assert locked_user.disable_ads is True
    assert stale_user.disable_ads is False
    session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_advertising_opt_out_rejects_missing_user(monkeypatch):
    stale_user = SimpleNamespace(id=7, disable_ads=False)
    lock_users = AsyncMock(return_value=[])
    monkeypatch.setattr(retention, "lock_user_balances", lock_users)
    session = SimpleNamespace(flush=AsyncMock())

    with pytest.raises(ValueError, match="Пользователь не найден"):
        await retention.set_advertising_enabled(session, stale_user, False)

    session.flush.assert_not_awaited()
