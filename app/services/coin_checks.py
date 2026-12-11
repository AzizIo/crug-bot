from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.models.coin_check import CoinCheck, CoinCheckRedemption
from app.models.user import User
from app.services.economy import change_balance


async def redeem_coin_check(session, user: User, code: str) -> int:
    """Redeem one promotional check atomically within the caller's transaction."""
    if not code or len(code) > 32:
        raise ValueError("ссылка на чек некорректна или устарела.")

    check = await session.scalar(
        select(CoinCheck)
        .where(CoinCheck.code == code)
        .with_for_update()
    )
    if check is None or not check.is_active:
        raise ValueError("чек не найден или отключён.")
    existing = await session.scalar(
        select(CoinCheckRedemption).where(
            CoinCheckRedemption.coin_check_id == check.id,
            CoinCheckRedemption.user_id == user.id,
        )
    )
    if existing:
        raise ValueError("вы уже активировали этот чек.")
    if check.activations_used >= check.max_activations:
        raise ValueError("все активации этого чека уже использованы.")

    redeemed_at = datetime.now(timezone.utc)
    await change_balance(
        session,
        user,
        int(check.amount),
        "coin_check",
        f"Активация промо-чека #{check.id}",
        idempotency_key=f"coin-check:{check.id}:{user.id}",
    )
    # A user may have a negative balance from a payment reversal. The
    # portion of this reward that first covers that debt is not spendable and
    # must not be recorded as an expiring lot.
    balance_after_credit = int(
        await session.scalar(select(User.balance).where(User.id == user.id)) or 0
    )
    remaining_amount = min(int(check.amount), max(0, balance_after_credit))

    check.activations_used += 1
    session.add(CoinCheckRedemption(
        coin_check_id=check.id,
        user_id=user.id,
        amount=check.amount,
        remaining_amount=remaining_amount,
        redeemed_at=redeemed_at,
        expires_at=redeemed_at + timedelta(hours=2),
    ))
    await session.flush()
    return int(check.amount)
