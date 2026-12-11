import pytest
from datetime import datetime, timedelta, timezone
from sqlalchemy import select

from app.models.coin_check import CoinCheck, CoinCheckRedemption
from app.models.transaction import Transaction
from app.models.user import User
from app.services.coin_checks import redeem_coin_check
from app.services.economy import change_balance, expire_due_coin_check_credits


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



@pytest.mark.asyncio
async def test_expired_check_coins_remove_only_unspent_remainder(pg_db):
    user_id = await pg_db.create_user(balance=10)
    code = f"pg-expire-check-{user_id}"

    async with pg_db.sessions.begin() as session:
        check = CoinCheck(
            code=code,
            amount=5,
            max_activations=1,
            created_by_telegram_id=user_id,
        )
        session.add(check)
        await session.flush()
        check_id = check.id
    pg_db.track_coin_check(check_id)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await redeem_coin_check(session, user, code)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await change_balance(session, user, -3, "feed_view", "test spend")
        lot = await session.scalar(
            select(CoinCheckRedemption).where(
                CoinCheckRedemption.coin_check_id == check_id,
                CoinCheckRedemption.user_id == user_id,
            )
        )
        assert lot.remaining_amount == 2
        lot.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    async with pg_db.sessions.begin() as session:
        expired = await expire_due_coin_check_credits(
            session,
            now=datetime.now(timezone.utc),
        )
        assert expired == 2

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        lot = await session.scalar(
            select(CoinCheckRedemption).where(
                CoinCheckRedemption.coin_check_id == check_id,
                CoinCheckRedemption.user_id == user_id,
            )
        )
        expiry_tx = await session.scalar(
            select(Transaction).where(
                Transaction.user_id == user_id,
                Transaction.type == "coin_check_expired",
            )
        )

    assert user.balance == 10  # 10 permanent + 5 check - 3 spent - 2 expired
    assert lot.remaining_amount == 0
    assert expiry_tx.amount == -2


@pytest.mark.asyncio
async def test_check_coins_are_spent_before_permanent_balance(pg_db):
    user_id = await pg_db.create_user(balance=10)
    code = f"pg-spend-check-{user_id}"

    async with pg_db.sessions.begin() as session:
        check = CoinCheck(
            code=code,
            amount=5,
            max_activations=1,
            created_by_telegram_id=user_id,
        )
        session.add(check)
        await session.flush()
        check_id = check.id
    pg_db.track_coin_check(check_id)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await redeem_coin_check(session, user, code)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await change_balance(session, user, -7, "feed_view", "test spend")
        lot = await session.scalar(
            select(CoinCheckRedemption).where(
                CoinCheckRedemption.coin_check_id == check_id,
                CoinCheckRedemption.user_id == user_id,
            )
        )
        assert lot.remaining_amount == 0
        lot.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    async with pg_db.sessions.begin() as session:
        expired = await expire_due_coin_check_credits(
            session,
            now=datetime.now(timezone.utc),
        )
        assert expired == 0

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
    assert user.balance == 8  # Only 2 permanent coins were used after all 5 check coins.

@pytest.mark.asyncio
async def test_negative_refund_adjustment_consumes_check_lot_before_later_top_up(pg_db):
    user_id = await pg_db.create_user(balance=0)
    code = f"pg-check-refund-{user_id}"

    async with pg_db.sessions.begin() as session:
        check = CoinCheck(
            code=code,
            amount=5,
            max_activations=1,
            created_by_telegram_id=user_id,
        )
        session.add(check)
        await session.flush()
        check_id = check.id
    pg_db.track_coin_check(check_id)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await redeem_coin_check(session, user, code)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await change_balance(
            session,
            user,
            -7,
            "refund_reversal",
            "test refund reversal",
            allow_negative=True,
        )
        lot = await session.scalar(
            select(CoinCheckRedemption).where(
                CoinCheckRedemption.coin_check_id == check_id,
                CoinCheckRedemption.user_id == user_id,
            )
        )
        assert user.balance == -2
        assert lot.remaining_amount == 0
        lot.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await change_balance(session, user, 10, "stars_pack", "later top-up")

    async with pg_db.sessions.begin() as session:
        expired = await expire_due_coin_check_credits(
            session,
            now=datetime.now(timezone.utc),
        )
        assert expired == 0

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)

    assert user.balance == 8

@pytest.mark.asyncio
async def test_check_reward_used_to_cover_existing_debt_is_not_expirable(pg_db):
    user_id = await pg_db.create_user(balance=0)
    code = f"pg-check-existing-debt-{user_id}"

    async with pg_db.sessions.begin() as session:
        check = CoinCheck(
            code=code,
            amount=5,
            max_activations=1,
            created_by_telegram_id=user_id,
        )
        session.add(check)
        await session.flush()
        check_id = check.id
    pg_db.track_coin_check(check_id)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await change_balance(
            session,
            user,
            -2,
            "refund_reversal",
            "existing refund debt",
            allow_negative=True,
        )

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await redeem_coin_check(session, user, code)
        lot = await session.scalar(
            select(CoinCheckRedemption).where(
                CoinCheckRedemption.coin_check_id == check_id,
                CoinCheckRedemption.user_id == user_id,
            )
        )
        assert user.balance == 3
        assert lot.remaining_amount == 3
        lot.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await change_balance(session, user, 10, "stars_pack", "later top-up")

    async with pg_db.sessions.begin() as session:
        expired = await expire_due_coin_check_credits(
            session,
            now=datetime.now(timezone.utc),
        )
        assert expired == 3

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)

    assert user.balance == 10

@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("refund_amount", "expected_balance", "expected_check_remainder"),
    [(-10, 5, 5), (-12, 3, 3)],
)
async def test_payment_refund_reverses_permanent_coins_before_check_rewards(
    pg_db,
    refund_amount,
    expected_balance,
    expected_check_remainder,
):
    user_id = await pg_db.create_user(balance=10)
    code = f"pg-check-refund-priority-{user_id}"

    async with pg_db.sessions.begin() as session:
        check = CoinCheck(
            code=code,
            amount=5,
            max_activations=1,
            created_by_telegram_id=user_id,
        )
        session.add(check)
        await session.flush()
        check_id = check.id
    pg_db.track_coin_check(check_id)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await redeem_coin_check(session, user, code)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await change_balance(
            session,
            user,
            refund_amount,
            "stars_pack_refund",
            "refund purchased coins",
            allow_negative=True,
        )
        lot = await session.scalar(
            select(CoinCheckRedemption).where(
                CoinCheckRedemption.coin_check_id == check_id,
                CoinCheckRedemption.user_id == user_id,
            )
        )
        assert user.balance == expected_balance
        assert lot.remaining_amount == expected_check_remainder
        lot.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)

    async with pg_db.sessions.begin() as session:
        expired = await expire_due_coin_check_credits(
            session,
            now=datetime.now(timezone.utc),
        )
        assert expired == expected_check_remainder

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        lot = await session.scalar(
            select(CoinCheckRedemption).where(
                CoinCheckRedemption.coin_check_id == check_id,
                CoinCheckRedemption.user_id == user_id,
            )
        )

    assert user.balance == 0
    assert lot.remaining_amount == 0
