from sqlalchemy import select

import pytest

from app.models.creator_withdrawal import CreatorWithdrawal
from app.models.transaction import Transaction
from app.models.user import User
from app.services.withdrawals import (
    complete_withdrawal,
    create_withdrawal_request,
    reject_withdrawal,
)


@pytest.fixture(autouse=True)
def enable_legacy_withdrawal_tests(monkeypatch):
    # These integration tests exercise the already-reviewed manual workflow;
    # production remains fail-closed by default.
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "test")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", "https://payout-test.example")
    monkeypatch.setenv("PAYOUT_API_KEY", "test-only")
    monkeypatch.setenv("PAYOUT_WEBHOOK_SECRET", "test-only")


@pytest.mark.asyncio
async def test_withdrawal_request_reserves_vc_and_success_keeps_it_reserved(pg_db):
    author_id = await pg_db.create_user(withdrawable_balance=500)
    admin_id = await pg_db.create_user()
    async with pg_db.sessions.begin() as session:
        author = await session.get(User, author_id)
        request = await create_withdrawal_request(
            session, author, 300, "stars", "@creator"
        )
        request_id = request.id
        assert author.withdrawable_balance == 200

    async with pg_db.sessions.begin() as session:
        author = await session.get(User, author_id)
        with pytest.raises(ValueError, match="уже есть заявка"):
            await create_withdrawal_request(
                session, author, 100, "ton", "EQ-wallet-address"
            )

    async with pg_db.sessions.begin() as session:
        admin = await session.get(User, admin_id)
        request = await complete_withdrawal(
            session, request_id, admin, paid_reference="provider-order-123"
        )
        assert request.status == "paid"
        assert request.paid_reference == "provider-order-123"

    async with pg_db.sessions() as session:
        author = await session.get(User, author_id)
        request = await session.get(CreatorWithdrawal, request_id)
        reserve = await session.scalar(
            select(Transaction).where(
                Transaction.idempotency_key == f"creator-withdrawal:{request_id}:reserve"
            )
        )
    assert author.withdrawable_balance == 200
    assert request.status == "paid"
    assert reserve.amount == -300


@pytest.mark.asyncio
async def test_rejected_withdrawal_restores_vc_exactly_once(pg_db):
    author_id = await pg_db.create_user(withdrawable_balance=450)
    admin_id = await pg_db.create_user()
    async with pg_db.sessions.begin() as session:
        author = await session.get(User, author_id)
        request = await create_withdrawal_request(
            session, author, 250, "ton", "EQ-wallet-address"
        )
        request_id = request.id
        assert author.withdrawable_balance == 200

    async with pg_db.sessions.begin() as session:
        admin = await session.get(User, admin_id)
        request = await reject_withdrawal(
            session, request_id, admin, reason="Invalid wallet"
        )
        assert request.status == "rejected"

    async with pg_db.sessions() as session:
        author = await session.get(User, author_id)
        refund = await session.scalar(
            select(Transaction).where(
                Transaction.idempotency_key == f"creator-withdrawal:{request_id}:refund"
            )
        )
    assert author.withdrawable_balance == 450
    assert refund.amount == 250

    async with pg_db.sessions.begin() as session:
        admin = await session.get(User, admin_id)
        with pytest.raises(ValueError, match="уже обработана"):
            await reject_withdrawal(session, request_id, admin)

    async with pg_db.sessions() as session:
        author = await session.get(User, author_id)
    assert author.withdrawable_balance == 450


@pytest.mark.asyncio
async def test_withdrawal_rejects_insufficient_balance_and_invalid_method(pg_db):
    author_id = await pg_db.create_user(withdrawable_balance=100)
    async with pg_db.sessions.begin() as session:
        author = await session.get(User, author_id)
        with pytest.raises(ValueError, match="Недостаточно"):
            await create_withdrawal_request(
                session, author, 101, "stars", "@creator"
            )
        with pytest.raises(ValueError, match="не поддерживается"):
            await create_withdrawal_request(
                session, author, 50, "card", "card details"
            )
    async with pg_db.sessions() as session:
        author = await session.get(User, author_id)
    assert author.withdrawable_balance == 100
