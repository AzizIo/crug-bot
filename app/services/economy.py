from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.models.transaction import Transaction


async def change_balance(
    session: AsyncSession,
    user: User,
    amount: int,
    kind: str,
    description: str,
    idempotency_key: str | None = None,
) -> Transaction:
    if idempotency_key:
        existing = await session.scalar(
            select(Transaction).where(Transaction.idempotency_key == idempotency_key)
        )
        if existing:
            return existing

    new_balance = user.balance + amount
    if new_balance < 0:
        raise ValueError("Недостаточно Circles Coin")

    user.balance = new_balance
    transaction = Transaction(
        user_id=user.id,
        amount=amount,
        type=kind,
        description=description,
        idempotency_key=idempotency_key,
    )
    session.add(transaction)
    await session.flush()
    return transaction


async def daily_reward(session: AsyncSession, user: User) -> tuple[int, int]:
    now = datetime.now(timezone.utc)
    last = user.last_daily_at
    if last:
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if (now - last).total_seconds() < 86400:
            raise ValueError("Ежедневная награда уже получена")
        if (now - last).total_seconds() < 172800:
            user.daily_streak += 1
        else:
            user.daily_streak = 1
    else:
        user.daily_streak = 1

    reward = min(50 + user.daily_streak * 5, 100)
    if user.is_premium:
        reward *= 2
    user.last_daily_at = now
    await change_balance(session, user, reward, "daily", f"Ежедневный бонус · серия {user.daily_streak}")
    return reward, user.daily_streak
