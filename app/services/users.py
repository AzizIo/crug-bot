import os
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from aiogram.types import User as TelegramUser

from app.features import monetization_enabled
from app.models.user import User


def configured_reward(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        amount = int(raw_value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a non-negative integer") from exc
    if not 0 <= amount <= 1_000_000:
        raise ValueError(f"{name} must be between 0 and 1000000")
    return amount


async def get_or_create_user(
    session: AsyncSession,
    telegram_user: TelegramUser,
    referrer_id: int | None = None,
) -> User:
    user = await session.scalar(select(User).where(User.telegram_id == telegram_user.id))
    if user:
        changed = False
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
    if monetization_enabled() and referrer_id and referrer_id != telegram_user.id:
        referrer = await session.scalar(select(User).where(User.telegram_id == referrer_id))

    user = User(
        telegram_id=telegram_user.id,
        username=telegram_user.username,
        full_name=telegram_user.full_name,
        referrer_id=referrer.id if referrer else None,
    )
    session.add(user)
    await session.flush()

    if monetization_enabled():
        from app.services.economy import change_balance

        start_bonus = configured_reward("START_BONUS_CC", 3)
        if start_bonus:
            await change_balance(
                session,
                user,
                start_bonus,
                "welcome",
                "Стартовый бонус Circle Nova",
                idempotency_key=f"welcome:{user.id}",
            )
        if referrer:
            referral_welcome_bonus = configured_reward("REFERRAL_WELCOME_BONUS_CC", 2)
            if referral_welcome_bonus:
                await change_balance(
                    session,
                    user,
                    referral_welcome_bonus,
                    "referral_welcome",
                    "Бонус за регистрацию по приглашению",
                    idempotency_key=f"referral-welcome:{user.id}",
                )
    return user


async def reward_referrer_for_first_publication(
    session: AsyncSession,
    referred_user_id: int,
) -> bool:
    if not monetization_enabled():
        return False
    referred = await session.get(User, referred_user_id)
    if not referred or not referred.referrer_id:
        return False

    user_ids = sorted({referred_user_id, referred.referrer_id})
    locked_users = await session.scalars(
        select(User)
        .where(User.id.in_(user_ids))
        .order_by(User.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    users_by_id = {user.id: user for user in locked_users}
    referred = users_by_id.get(referred_user_id)
    referrer = users_by_id.get(referred.referrer_id) if referred else None
    if not referred or not referrer or referred.referral_rewarded_at:
        return False

    referred.referral_rewarded_at = datetime.now(timezone.utc)
    reward = configured_reward("REFERRAL_BONUS_CC", 3)
    if reward:
        from app.services.economy import change_balance

        await change_balance(
            session,
            referrer,
            reward,
            "referral",
            "Бонус за первую одобренную публикацию приглашенного друга",
            idempotency_key=f"referral:{referred.id}",
        )
    await session.flush()
    return reward > 0
