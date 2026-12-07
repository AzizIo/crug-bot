from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.user import User


class BlockedUserMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        telegram_user = getattr(event, "from_user", None)
        if telegram_user:
            async with AsyncSessionLocal() as session:
                user = await session.scalar(select(User).where(User.telegram_id == telegram_user.id))
                if user and user.is_blocked:
                    if isinstance(event, CallbackQuery):
                        await event.answer("⛔ Аккаунт заблокирован", show_alert=True)
                    elif isinstance(event, Message):
                        await event.answer("⛔ Ваш аккаунт заблокирован администрацией.")
                    return None
        return await handler(event, data)
