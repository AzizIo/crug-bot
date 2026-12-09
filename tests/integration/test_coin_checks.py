import pytest
from sqlalchemy import select

from app.models.coin_check import CoinCheck, CoinCheckRedemption
from app.models.transaction import Transaction
from app.models.user import User
from app.services.coin_checks import redeem_coin_check


@pytest.mark.asyncio
async def test_coin_check_awards_once_per_user_and_stops_at_activation_limit(pg_db):
    first_user_id = await pg_db.create_user(balance=0)
    second_user_id = await pg_db.create_user(balance=0)
    third_user_id = await pg_db.create_user(balance=0)
    code = f"pg-check-{first_user_id}"

    async with pg_db.sessions.begin() as session:
        check = CoinCheck(
            code=code,
            amount=5,
            max_activations=2,
            created_by_telegram_id=first_user_id,
        )
        session.add(check)
        await session.flush()
        check_id = check.id
    pg_db.track_coin_check(check_id)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, first_user_id)
        assert await redeem_coin_check(session, user, code) == 5

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, first_user_id)
        with pytest.raises(ValueError, match="уже активировали"):
            await redeem_coin_check(session, user, code)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, second_user_id)
        assert await redeem_coin_check(session, user, code) == 5

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, third_user_id)
        with pytest.raises(ValueError, match="все активации"):
            await redeem_coin_check(session, user, code)

    async with pg_db.sessions() as session:
        first_user = await session.get(User, first_user_id)
        second_user = await session.get(User, second_user_id)
        third_user = await session.get(User, third_user_id)
        redemptions = (await session.scalars(
            select(CoinCheckRedemption).where(CoinCheckRedemption.coin_check_id == check_id)
        )).all()
        ledger = (await session.scalars(
            select(Transaction).where(Transaction.idempotency_key.like(f"coin-check:{check_id}:%"))
        )).all()

    assert first_user.balance == 5
    assert second_user.balance == 5
    assert third_user.balance == 0
    assert len(redemptions) == 2
    assert len(ledger) == 2
