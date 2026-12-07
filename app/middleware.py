from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.handlers.states import PublishCircle
from app.models.user import User


_PUBLISH_NAVIGATION_LABELS = {
    "Смотреть кружки",
    "👀 Смотреть кружки",
    "Профиль",
    "👤 Профиль",
    "Premium",
    "Premium активен",
    "💎 Premium",
    "💎 Premium активен",
    "Избранное",
    "⭐ Избранное",
    "Публикация",
    "📹 Публикация",
    "➕ Публикация",
    "Бонус",
    "🎁 Бонус",
    "Ещё",
    "✨ Ещё",
    "☰ Ещё",
}


class PublishNavigationMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state = data.get("state")
        if (
            state
            and await state.get_state() == PublishCircle.waiting_for_video.state
            and self._is_navigation(event)
        ):
            await state.clear()
        return await handler(event, data)

    @staticmethod
    def _is_navigation(event: TelegramObject) -> bool:
        if isinstance(event, Message):
            text = (event.text or "").strip()
            return text.startswith("/") or text in _PUBLISH_NAVIGATION_LABELS
        if isinstance(event, CallbackQuery):
            data = event.data or ""
            return data == "menu" or data == "more" or data.startswith(
                ("feed:", "profile", "favorites")
            )
        return False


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
