from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from aiogram.types import User as TelegramUser

from app.models.user import User


async def get_or_create_user(session: AsyncSession, telegram_user: TelegramUser, referrer_id: int | None = None) -> User:
    user = await session.scalar(select(User).where(User.telegram_id == telegram_user.id))
    if user:
        changed = False
        from datetime import datetime, timezone
        if user.is_premium and user.premium_until:
            until = user.premium_until
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if until <= datetime.now(timezone.utc):
                user.is_premium = False
                changed = True
        username = telegram_user.username
        full_name = telegram_user.full_name
        if user.username != username:
            user.username = username
            changed = True
        if user.full_name != full_name:
            user.full_name = full_name
            changed = True
        if changed:
            await session.flush()
        return user

    referrer = None
    if referrer_id:
        referrer = await session.scalar(select(User).where(User.telegram_id == referrer_id))

    user = User(
        telegram_id=telegram_user.id,
        username=telegram_user.username,
        full_name=telegram_user.full_name,
        referrer_id=referrer.id if referrer else None,
    )
    session.add(user)
    await session.flush()

    if referrer:
        from app.services.economy import change_balance
        await change_balance(session, referrer, 25, "referral", "Бонус за приглашенного друга")
        await change_balance(session, user, 10, "welcome", "Стартовый реферальный бонус")
    return user
