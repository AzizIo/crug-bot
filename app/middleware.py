import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import func, select, update

from app.db import AsyncSessionLocal
from app.features import monetization_enabled, monetization_disabled_message
from app.handlers.states import (
    AdminBalanceChange,
    AdminBulkAddCircles,
    AdminCampaign,
    AdminCircleDeleteConfirmation,
    AdminCircleRejectReason,
    AdminCategory,
    AdminStarPricing,
    AdminSponsor,
    AdminUserSearch,
    CreatorProfileEdit,
    CreatorBundle,
    PublishCircle,
)
from app.models.user import User
from app.services.sponsors import (
    SponsorCheckUnavailable,
    check_sponsor_membership,
    sponsor_keyboard,
)


_PUBLISH_NAVIGATION_LABELS = {
    "Смотреть кружки",
    "🎲 Смотреть кружки",
    "Смотреть анкеты",
    "👥 Смотреть анкеты",
    "Мой профиль",
    "👤 Мой профиль",
    "💸 Стать автором",
    "Загрузить кружок",
    "➕ Загрузить кружок",
    "Баланс",
    "💰 Баланс",
    "👀 Смотреть кружки",
    "Бонус",
    "Бонусы",
    "🎁 Бонус",
    "🎁 Бонусы",
    "🔔 Уведомления",
    "Пригласить друга",
    "🔗 Пригласить друга",
    "Premium",
    "Premium активен",
    "💎 Premium",
    "💎 Premium активен",
}


class PublishNavigationMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state = data.get("state")
        active_state = await state.get_state() if state else None
        should_clear = (
            active_state in {
                PublishCircle.waiting_for_category.state,
                PublishCircle.waiting_for_metadata.state,
                PublishCircle.waiting_for_video.state,
                PublishCircle.confirming.state,
            }
            and self._is_navigation(event)
        ) or (
            active_state in {
                CreatorProfileEdit.nickname.state,
                CreatorProfileEdit.description.state,
                CreatorProfileEdit.photo.state,
            }
            and self._is_navigation(event)
        ) or (
            active_state in {
                CreatorBundle.name.state,
                CreatorBundle.description.state,
                CreatorBundle.cover.state,
                CreatorBundle.circles.state,
                CreatorBundle.price.state,
                CreatorBundle.edit_name.state,
                CreatorBundle.edit_description.state,
                CreatorBundle.edit_cover.state,
                CreatorBundle.edit_price.state,
            }
            and self._is_navigation(event)
        ) or (
            active_state == AdminBulkAddCircles.waiting_for_video.state
            and self._is_admin_navigation(event)
        ) or (
            active_state
            in {
                AdminCampaign.waiting_for_content.state,
                AdminCampaign.waiting_for_button_url.state,
                AdminCampaign.confirming.state,
                AdminSponsor.waiting_for_channel.state,
                AdminUserSearch.waiting_for_query.state,
                AdminBalanceChange.waiting_for_amount.state,
                AdminBalanceChange.waiting_for_reason.state,
                AdminStarPricing.waiting_for_value.state,
                AdminCircleRejectReason.waiting_for_reason.state,
                AdminCircleDeleteConfirmation.waiting_for_confirmation.state,
                AdminCategory.creating_name.state,
                AdminCategory.creating_description.state,
                AdminCategory.creating_emoji.state,
                AdminCategory.editing_name.state,
                AdminCategory.editing_description.state,
                AdminCategory.editing_emoji.state,
                AdminCategory.changing_order.state,
            }
            and self._is_admin_flow_navigation(event, active_state)
        )
        if state and should_clear:
            await state.clear()
        return await handler(event, data)

    @staticmethod
    def _is_navigation(event: TelegramObject) -> bool:
        if isinstance(event, Message):
            text = (event.text or "").strip()
            return text.startswith("/") or text in _PUBLISH_NAVIGATION_LABELS
        if isinstance(event, CallbackQuery):
            data = event.data or ""
            return data == "menu" or data.startswith(
                (
                    "feed:",
                    "profile",
                    "collection_buy:",
                    "contact_buy:",
                    "notifications:",
                )
            )
        return False

    @staticmethod
    def _is_admin_navigation(event: TelegramObject) -> bool:
        if isinstance(event, Message):
            text = (event.text or "").strip()
            return (text.startswith("/") and text != "/skip") or text in _PUBLISH_NAVIGATION_LABELS
        if isinstance(event, CallbackQuery):
            return (event.data or "").startswith("admin:")
        return False

    @staticmethod
    def _is_admin_flow_navigation(event: TelegramObject, active_state: str) -> bool:
        if isinstance(event, Message):
            text = (event.text or "").strip()
            return (
                (text.startswith("/") and text != "/skip")
                or text in _PUBLISH_NAVIGATION_LABELS
            )
        if isinstance(event, CallbackQuery):
            data = event.data or ""
            if (
                active_state
                in {
                    AdminCircleRejectReason.waiting_for_reason.state,
                    AdminCircleDeleteConfirmation.waiting_for_confirmation.state,
                }
                and data.startswith("admin:preview:")
            ):
                return False
            if active_state.startswith("AdminCampaign:") and data in {
                "admin:campaign_send",
                "admin:campaign_cancel",
            }:
                return False
            if (
                active_state == AdminCircleDeleteConfirmation.waiting_for_confirmation.state
                and data.startswith("admin:preview:delete_confirm:")
            ):
                return False
            return data.startswith("admin:")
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


class ActivityTrackingMiddleware(BaseMiddleware):
    """Persist every human interaction as the user's latest activity."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        telegram_user = getattr(event, "from_user", None)
        if telegram_user:
            try:
                async with AsyncSessionLocal() as session:
                    await session.execute(
                        update(User)
                        .where(User.telegram_id == telegram_user.id)
                        .values(
                            last_activity_at=func.now(),
                            reactivation_claimed_at=None,
                        )
                    )
                    await session.commit()
            except Exception:
                logging.getLogger(__name__).exception(
                    "Could not update last activity for Telegram user %s",
                    telegram_user.id,
                )
        return await handler(event, data)



class RequiredSponsorsMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        telegram_user = getattr(event, "from_user", None)
        if not telegram_user or telegram_user.id in self._admin_ids():
            return await handler(event, data)
        if self._is_allowed_entry(event):
            return await handler(event, data)

        try:
            is_subscribed, sponsors = await check_sponsor_membership(
                event.bot,
                telegram_user.id,
            )
        except SponsorCheckUnavailable:
            await self._notify_unavailable(event)
            return None

        if is_subscribed:
            return await handler(event, data)

        markup = sponsor_keyboard(sponsors)
        text = "Чтобы пользоваться ботом, подпишитесь на каналы спонсоров и нажмите «Проверить подписку»."
        if isinstance(event, Message):
            await event.answer(text, reply_markup=markup)
        elif isinstance(event, CallbackQuery):
            await event.answer("Сначала подпишитесь на каналы спонсоров", show_alert=True)
            await event.bot.send_message(telegram_user.id, text, reply_markup=markup)
        return None

    @staticmethod
    def _admin_ids() -> set[int]:
        raw = os.getenv("ADMIN_IDS", "")
        return {int(item.strip()) for item in raw.split(",") if item.strip().isdigit()}

    @staticmethod
    def _is_allowed_entry(event: TelegramObject) -> bool:
        if isinstance(event, Message):
            parts = (event.text or "").split(maxsplit=1)
            return (
                (bool(parts) and parts[0].split("@", 1)[0] == "/start")
                or (event.text or "").strip() == "🔔 Уведомления"
            )
        if isinstance(event, CallbackQuery):
            data = event.data or ""
            return (
                data == "sponsors:check"
                or data == "notifications:settings"
                or data.startswith("notifications:reactivation:")
            )
        return False

    @staticmethod
    async def _notify_unavailable(event: TelegramObject) -> None:
        text = (
            "Сейчас не получается проверить подписку. Попробуйте позже. "
            "Администратор должен добавить бота в каналы спонсоров."
        )
        if isinstance(event, Message):
            await event.answer(text)
        elif isinstance(event, CallbackQuery):
            await event.answer("Не удалось проверить подписку. Попробуйте позже.", show_alert=True)



class MonetizationDisabledMiddleware(BaseMiddleware):
    """Hide profiles, bundle marketplace and Premium when monetization is off."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if monetization_enabled():
            return await handler(event, data)

        # A payment may have completed just before the feature was disabled.
        # Let the existing successful-payment handler settle it.
        if isinstance(event, Message) and event.successful_payment is not None:
            return await handler(event, data)

        state = data.get("state")
        if state is not None:
            await state.clear()

        if isinstance(event, CallbackQuery):
            await event.answer(monetization_disabled_message(), show_alert=True)
        elif isinstance(event, Message):
            await event.answer(monetization_disabled_message())
        return None
