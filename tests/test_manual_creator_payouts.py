from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import creator_finance


class SessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return None


@pytest.mark.asyncio
async def test_creator_manual_withdrawal_creates_reserved_request_and_notifies_admin(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "9001")
    request = SimpleNamespace(
        id=91,
        amount_stars=250,
        destination_username="@creator_name",
        status="pending",
        review_note=None,
    )
    session = SimpleNamespace(commit=AsyncMock())
    create_request = AsyncMock(return_value=request)
    notify = AsyncMock()
    reconcile = AsyncMock()

    monkeypatch.setattr(creator_finance, "manual_payouts_enabled", lambda: True)
    monkeypatch.setattr(creator_finance, "creator_withdrawals_enabled", lambda: True)
    monkeypatch.setattr(creator_finance, "AsyncSessionLocal", lambda: SessionContext(session))
    monkeypatch.setattr(creator_finance, "create_creator_stars_withdrawal", create_request)
    monkeypatch.setattr(creator_finance, "notify_admins", notify)
    monkeypatch.setattr(creator_finance, "reconcile_creator_stars_withdrawal", reconcile)

    message = SimpleNamespace(
        chat=SimpleNamespace(type="private"),
        answer=AsyncMock(),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(
            id=123,
            username="creator_name",
            full_name="Creator Name",
        ),
        message=message,
        bot=SimpleNamespace(),
        answer=AsyncMock(),
    )

    await creator_finance.request_creator_payout(callback)

    create_request.assert_awaited_once_with(
        session,
        callback.from_user.id,
        telegram_username="creator_name",
    )
    session.commit.assert_awaited_once()
    assert request.status == "manual_review"
    assert request.review_note == creator_finance.MANUAL_PAYOUT_PENDING_NOTE
    notify.assert_awaited_once()
    assert notify.await_args.kwargs["button_text"] == "✅ Я уже отправил Stars"
    assert notify.await_args.kwargs["callback_data"] == "admin:creator_payout:paid:91"
    assert "250 Stars" in notify.await_args.args[1]
    assert "Подарить Stars" in notify.await_args.args[1]
    assert "из личного баланса напрямую не переводятся" in notify.await_args.args[1]
    assert "creator_name" in notify.await_args.args[1]
    reconcile.assert_not_awaited()
    callback.answer.assert_awaited_once_with("Заявка передана администратору.")
    assert "проводится вручную" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_manual_withdrawal_requires_an_admin_before_reserving_creator_balance(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setattr(creator_finance, "manual_payouts_enabled", lambda: True)
    monkeypatch.setattr(
        creator_finance,
        "AsyncSessionLocal",
        lambda: pytest.fail("No reservation should be created without an admin"),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(
            chat=SimpleNamespace(type="private"),
            answer=AsyncMock(),
        ),
        answer=AsyncMock(),
    )

    await creator_finance.request_creator_payout(callback)

    callback.answer.assert_awaited_once_with(
        "Ручной вывод пока не настроен: администратор не указан.",
        show_alert=True,
    )
    callback.message.answer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "expected_status", "expected_note", "expected_notice"),
    [
        (
            "paid",
            "paid",
            "manual_stars_sent_by_admin",
            "Администратор подтвердил ручную выплату 250 Stars",
        ),
        (
            "refunded",
            "refunded",
            "manual_payout_cancelled_by_admin",
            "Заявка отменена. Сумма снова доступна к выводу.",
        ),
    ],
)
async def test_admin_resolves_manual_stars_payout_once(
    monkeypatch,
    action,
    expected_status,
    expected_note,
    expected_notice,
):
    monkeypatch.setenv("ADMIN_IDS", "9001")
    request = SimpleNamespace(
        id=91,
        user_id=123,
        amount_stars=250,
        status="manual_review",
        review_note=creator_finance.MANUAL_PAYOUT_PENDING_NOTE,
        provider_order_id=None,
        reviewed_by_telegram_id=None,
    )
    creator = SimpleNamespace(telegram_id=456)
    scalar_calls = 0

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            nonlocal scalar_calls
            scalar_calls += 1
            return request if scalar_calls == 1 else creator

        async def commit(self):
            return None

    async def finish(_session, current, *, paid):
        current.status = "paid" if paid else "refunded"

    monkeypatch.setattr(creator_finance, "AsyncSessionLocal", lambda: Session())
    monkeypatch.setattr(creator_finance, "_finish_withdrawal", finish)

    callback = SimpleNamespace(
        data=f"admin:creator_payout:{action}:91",
        from_user=SimpleNamespace(id=9001),
        message=SimpleNamespace(edit_reply_markup=AsyncMock()),
        bot=SimpleNamespace(send_message=AsyncMock()),
        answer=AsyncMock(),
    )

    await creator_finance.resolve_creator_payout_review(callback)

    assert request.status == expected_status
    assert request.review_note == expected_note
    assert request.reviewed_by_telegram_id == 9001
    callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
    callback.bot.send_message.assert_awaited_once()
    assert expected_notice in callback.bot.send_message.await_args.args[1]


@pytest.mark.asyncio
async def test_non_admin_cannot_confirm_manual_creator_payout(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "9001")
    monkeypatch.setattr(
        creator_finance,
        "AsyncSessionLocal",
        lambda: pytest.fail("Unauthorized callback must not read payout data"),
    )
    callback = SimpleNamespace(
        data="admin:creator_payout:paid:91",
        from_user=SimpleNamespace(id=9002),
        message=None,
        answer=AsyncMock(),
    )

    await creator_finance.resolve_creator_payout_review(callback)

    callback.answer.assert_awaited_once_with("Недостаточно прав.", show_alert=True)
