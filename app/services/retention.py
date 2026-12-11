from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile_support import AdvertisingTask, AdvertisingTaskCompletion
from app.models.user import User
from app.services.economy import change_balance, lock_user_balances


async def complete_advertising_task(
    session: AsyncSession,
    user: User,
    task_code: str,
    *,
    membership_verified: bool = False,
) -> tuple[AdvertisingTask, bool]:
    # Serialize completion against the user's opt-out action. The flag must
    # be read from the locked, refreshed row, not from a potentially stale
    # User object loaded before Telegram membership verification.
    locked_users = await lock_user_balances(session, [user.id])
    if not locked_users:
        raise ValueError("Пользователь не найден")
    user = locked_users[0]
    if user.disable_ads:
        raise ValueError("Рекламные задания отключены")

    task = await session.scalar(
        select(AdvertisingTask).where(
            AdvertisingTask.code == task_code,
            AdvertisingTask.is_active.is_(True),
        ).with_for_update()
    )
    if not task:
        raise ValueError("Задание недоступно")
    if not task.channel_id or not membership_verified:
        raise ValueError("Не удалось подтвердить подписку на канал")

    idempotency_key = f"advertising-task:{user.id}:{task.code}"
    existing = await session.scalar(
        select(AdvertisingTaskCompletion).where(
            AdvertisingTaskCompletion.idempotency_key == idempotency_key
        )
    )
    if existing:
        return task, False

    session.add(AdvertisingTaskCompletion(
        user_id=user.id,
        task_id=task.id,
        idempotency_key=idempotency_key,
    ))
    await session.flush()
    if task.reward_kind == "cc" and task.reward_amount > 0:
        await change_balance(
            session,
            user,
            task.reward_amount,
            "advertising_task",
            f"Награда за задание #{task.code}",
            idempotency_key=idempotency_key,
        )
    return task, True


async def set_advertising_enabled(
    session: AsyncSession,
    user: User,
    enabled: bool,
) -> None:
    locked_users = await lock_user_balances(session, [user.id])
    if not locked_users:
        raise ValueError("Пользователь не найден")
    locked_user = locked_users[0]
    locked_user.disable_ads = not enabled
    await session.flush()


async def disable_advertising_forever(session: AsyncSession, user: User) -> None:
    await set_advertising_enabled(session, user, False)
