"""Durable broadcasts for newly created advertising tasks."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import AsyncSessionLocal
from app.models.profile_support import AdvertisingTask
from app.models.advertising_task_notification import (
    AdvertisingTaskNotificationCampaign,
    AdvertisingTaskNotificationDelivery,
)
from app.models.user import User

logger = logging.getLogger(__name__)

CAMPAIGN_CLAIM_TTL = timedelta(minutes=5)
RECIPIENT_BATCH_SIZE = 200
CHECK_INTERVAL_SECONDS = 15
MAX_RATE_LIMIT_RETRIES = 5


def advertising_task_notification_text(
    title: str,
    description: str,
    reward_amount: int,
) -> str:
    return (
        "📢 <b>НОВОЕ РЕКЛАМНОЕ ЗАДАНИЕ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Подпишись и получи награду! 🎁\n\n"
        f"<b>{escape(title)}</b>\n"
        f"{escape(description)}\n\n"
        f"Награда: <b>+{reward_amount} CC</b>.\n"
        "Подпишись на канал и нажми кнопку проверки."
    )


def advertising_task_notification_keyboard(
    task_id: int,
    title: str,
    url: str,
    reward_amount: int,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"📢 Подписаться · {title[:45]}",
            url=url,
        )],
        [InlineKeyboardButton(
            text=f"🎁 Проверить подписку · +{reward_amount} CC",
            callback_data=f"ads:checkid:{task_id}",
        )],
    ])


async def queue_advertising_task_notification(
    session: AsyncSession,
    advertising_task_id: int,
) -> AdvertisingTaskNotificationCampaign:
    """Snapshot the current user range and queue a one-time task announcement."""
    max_user_id = int(await session.scalar(select(func.max(User.id))) or 0)
    campaign = AdvertisingTaskNotificationCampaign(
        advertising_task_id=advertising_task_id,
        recipient_max_user_id=max_user_id,
    )
    session.add(campaign)
    await session.flush()
    return campaign


async def _claim_next_campaign(now: datetime) -> int | None:
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(AdvertisingTaskNotificationCampaign)
            .where(
                AdvertisingTaskNotificationCampaign.completed_at.is_(None),
                or_(
                    AdvertisingTaskNotificationCampaign.claimed_at.is_(None),
                    AdvertisingTaskNotificationCampaign.claimed_at <= now - CAMPAIGN_CLAIM_TTL,
                ),
            )
            .order_by(AdvertisingTaskNotificationCampaign.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if campaign is None:
            return None
        campaign.claimed_at = now
        campaign_id = campaign.id
        await session.commit()
        return campaign_id


async def _prepare_next_recipient(
    campaign_id: int,
) -> tuple[int, int, int, str, str, str, int, bool] | None:
    """Persist a send attempt before contacting Telegram."""
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(AdvertisingTaskNotificationCampaign)
            .where(AdvertisingTaskNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        if campaign is None or campaign.completed_at is not None:
            await session.rollback()
            return None

        task = await session.scalar(
            select(AdvertisingTask).where(
                AdvertisingTask.id == campaign.advertising_task_id
            )
        )
        if task is None or not task.is_active:
            campaign.completed_at = now
            campaign.claimed_at = None
            await session.commit()
            return None

        row = (await session.execute(
            select(User.id, User.telegram_id)
            .where(
                User.id > campaign.last_recipient_user_id,
                User.id <= campaign.recipient_max_user_id,
                User.is_blocked.is_(False),
                User.disable_ads.is_(False),
            )
            .order_by(User.id.asc())
            .limit(1)
        )).first()
        if row is None:
            campaign.completed_at = now
            campaign.claimed_at = None
            await session.commit()
            return None

        user_id, telegram_id = row
        delivery = await session.scalar(
            select(AdvertisingTaskNotificationDelivery)
            .where(
                AdvertisingTaskNotificationDelivery.campaign_id == campaign_id,
                AdvertisingTaskNotificationDelivery.user_id == user_id,
            )
            .with_for_update()
        )
        if delivery is None:
            delivery = AdvertisingTaskNotificationDelivery(
                campaign_id=campaign_id,
                user_id=user_id,
                delivery_started_at=now,
            )
            session.add(delivery)
            await session.flush()
        elif delivery.sent_at is not None or delivery.delivery_failed:
            campaign.last_recipient_user_id = user_id
            await session.commit()
            return (
                user_id, telegram_id, task.id, task.title, task.description,
                task.url, task.reward_amount, False,
            )
        elif delivery.delivery_started_at is not None:
            if delivery.delivery_started_at > now - CAMPAIGN_CLAIM_TTL:
                campaign.claimed_at = None
                await session.commit()
                return None
            # A stale in-flight attempt has an ambiguous Telegram outcome.
            # Mark it failed rather than risk sending a duplicate DM.
            delivery.delivery_failed = True
            campaign.failed_count += 1
            campaign.last_recipient_user_id = user_id
            await session.commit()
            return (
                user_id, telegram_id, task.id, task.title, task.description,
                task.url, task.reward_amount, False,
            )
        else:
            delivery.delivery_started_at = now

        campaign.claimed_at = now
        result = (
            user_id, telegram_id, task.id, task.title, task.description,
            task.url, task.reward_amount, True,
        )
        await session.commit()
        return result


async def _refresh_campaign_claim(campaign_id: int, user_id: int) -> None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(AdvertisingTaskNotificationCampaign)
            .where(AdvertisingTaskNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        delivery = await session.scalar(
            select(AdvertisingTaskNotificationDelivery)
            .where(
                AdvertisingTaskNotificationDelivery.campaign_id == campaign_id,
                AdvertisingTaskNotificationDelivery.user_id == user_id,
            )
            .with_for_update()
        )
        if campaign and delivery and campaign.completed_at is None:
            campaign.claimed_at = now
            delivery.delivery_started_at = now
            await session.commit()


async def _finish_delivery(
    *,
    campaign_id: int,
    user_id: int,
    delivered: bool,
) -> None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(AdvertisingTaskNotificationCampaign)
            .where(AdvertisingTaskNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        delivery = await session.scalar(
            select(AdvertisingTaskNotificationDelivery)
            .where(
                AdvertisingTaskNotificationDelivery.campaign_id == campaign_id,
                AdvertisingTaskNotificationDelivery.user_id == user_id,
            )
            .with_for_update()
        )
        if campaign is None or delivery is None:
            raise RuntimeError("Advertising task notification delivery record disappeared")
        if delivered:
            if delivery.sent_at is None:
                delivery.sent_at = now
                campaign.delivered_count += 1
        elif not delivery.delivery_failed:
            delivery.delivery_failed = True
            campaign.failed_count += 1
        campaign.last_recipient_user_id = max(
            campaign.last_recipient_user_id,
            user_id,
        )
        campaign.claimed_at = now
        await session.commit()


async def _send_one(
    bot: Bot,
    *,
    campaign_id: int,
    user_id: int,
    telegram_id: int,
    task_id: int,
    title: str,
    description: str,
    url: str,
    reward_amount: int,
) -> bool:
    attempts = 0
    while True:
        try:
            await bot.send_message(
                telegram_id,
                advertising_task_notification_text(title, description, reward_amount),
                reply_markup=advertising_task_notification_keyboard(
                    task_id, title, url, reward_amount
                ),
            )
        except TelegramRetryAfter as exc:
            attempts += 1
            if attempts > MAX_RATE_LIMIT_RETRIES:
                logger.warning(
                    "Advertising task campaign rate-limit retries exhausted campaign=%s user=%s",
                    campaign_id,
                    user_id,
                )
                await _finish_delivery(
                    campaign_id=campaign_id,
                    user_id=user_id,
                    delivered=False,
                )
                return False
            await _refresh_campaign_claim(campaign_id, user_id)
            await asyncio.sleep(float(exc.retry_after) + 0.1)
            continue
        except (TelegramForbiddenError, TelegramBadRequest):
            await _finish_delivery(
                campaign_id=campaign_id,
                user_id=user_id,
                delivered=False,
            )
            return False
        except TelegramAPIError:
            logger.warning(
                "Advertising task notification result is ambiguous campaign=%s user=%s",
                campaign_id,
                user_id,
                exc_info=True,
            )
            await _finish_delivery(
                campaign_id=campaign_id,
                user_id=user_id,
                delivered=False,
            )
            return False
        else:
            await _finish_delivery(
                campaign_id=campaign_id,
                user_id=user_id,
                delivered=True,
            )
            return True


async def dispatch_one_advertising_task_campaign(bot: Bot) -> dict[str, int] | None:
    campaign_id = await _claim_next_campaign(datetime.now(timezone.utc))
    if campaign_id is None:
        return None

    stats = {"delivered": 0, "failed": 0, "processed": 0}
    while stats["processed"] < RECIPIENT_BATCH_SIZE:
        recipient = await _prepare_next_recipient(campaign_id)
        if recipient is None:
            break
        (
            user_id, telegram_id, task_id, title, description,
            url, reward_amount, should_send,
        ) = recipient
        if should_send:
            delivered = await _send_one(
                bot,
                campaign_id=campaign_id,
                user_id=user_id,
                telegram_id=telegram_id,
                task_id=task_id,
                title=title,
                description=description,
                url=url,
                reward_amount=reward_amount,
            )
            stats["delivered" if delivered else "failed"] += 1
        else:
            stats["failed"] += 1
        stats["processed"] += 1
        await asyncio.sleep(0.1)

    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(AdvertisingTaskNotificationCampaign)
            .where(AdvertisingTaskNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        if campaign and campaign.completed_at is None:
            campaign.claimed_at = None
            await session.commit()
    return stats


async def run_advertising_task_notification_scheduler(bot: Bot) -> None:
    logger.info("Advertising task notification scheduler started")
    while True:
        try:
            stats = await dispatch_one_advertising_task_campaign(bot)
            if stats and stats["processed"]:
                logger.info("Advertising task notification campaign delivery: %s", stats)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Advertising task notification scheduler iteration failed")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
