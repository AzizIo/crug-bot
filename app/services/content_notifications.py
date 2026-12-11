import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, select

from app.db import AsyncSessionLocal
from app.models.content_engagement import (
    ContentNotificationCampaign,
    ContentNotificationCounter,
    ContentNotificationEvent,
    FreeViewGrant,
)
from app.models.user import User

logger = logging.getLogger(__name__)

CAMPAIGN_THRESHOLDS = {
    "community": 10,
    "admin_import": 20,
}
CAMPAIGN_CLAIM_TTL = timedelta(minutes=5)
CAMPAIGN_RECIPIENT_BATCH_SIZE = 200
CAMPAIGN_CHECK_INTERVAL_SECONDS = 15


async def register_published_circle(
    session,
    circle_id: int,
    *,
    source: str,
) -> int | None:
    """Add a newly published circle to a thresholded notification campaign.

    The caller must invoke this in the same DB transaction as the publication
    status change. A unique event per circle makes re-approval and callback
    retries harmless.
    """
    threshold = CAMPAIGN_THRESHOLDS.get(source)
    if threshold is None:
        raise ValueError("Unsupported content notification source")

    counter = await session.scalar(
        select(ContentNotificationCounter)
        .where(ContentNotificationCounter.source == source)
        .with_for_update()
    )
    if counter is None:
        raise RuntimeError(f"Missing content notification counter: {source}")

    existing = await session.scalar(
        select(ContentNotificationEvent.id).where(
            ContentNotificationEvent.videocircle_id == circle_id
        )
    )
    if existing is not None:
        return None

    event = ContentNotificationEvent(videocircle_id=circle_id, source=source)
    session.add(event)
    await session.flush()

    pending = list((await session.scalars(
        select(ContentNotificationEvent)
        .where(
            ContentNotificationEvent.source == source,
            ContentNotificationEvent.campaign_id.is_(None),
        )
        .order_by(ContentNotificationEvent.id.asc())
        .limit(threshold)
        .with_for_update()
    )).all())
    counter.pending_count = len(pending)
    if len(pending) < threshold:
        await session.flush()
        return None

    max_user_id = int(await session.scalar(select(func.max(User.id))) or 0)
    first_id, last_id = pending[0].id, pending[-1].id
    campaign = ContentNotificationCampaign(
        source=source,
        circle_count=threshold,
        idempotency_key=f"{source}:{first_id}:{last_id}",
        recipient_max_user_id=max_user_id,
    )
    session.add(campaign)
    await session.flush()
    for item in pending:
        item.campaign_id = campaign.id

    counter.pending_count = int(await session.scalar(
        select(func.count()).select_from(ContentNotificationEvent).where(
            ContentNotificationEvent.source == source,
            ContentNotificationEvent.campaign_id.is_(None),
        )
    ) or 0)
    await session.flush()
    return campaign.id


def new_content_notification_keyboard(grant_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="🎬 Смотреть бесплатно",
            callback_data=f"feed:free:{grant_id}",
        )
    ]])


def new_content_notification_text(circle_count: int) -> str:
    return (
        "В боте пополнились новые кружки! Время смотреть!\n\n"
        f"Жми кнопку — 1 кружок бесплатно 👀"
    )


async def dispatch_one_content_campaign(bot: Bot) -> dict[str, int] | None:
    """Deliver one pending campaign, creating one unique free-view grant per user."""
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(ContentNotificationCampaign)
            .where(
                ContentNotificationCampaign.completed_at.is_(None),
                (
                    ContentNotificationCampaign.claimed_at.is_(None)
                    | (
                        ContentNotificationCampaign.claimed_at
                        <= now - CAMPAIGN_CLAIM_TTL
                    )
                ),
            )
            .order_by(ContentNotificationCampaign.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if campaign is None:
            return None
        campaign.claimed_at = now
        campaign_id = campaign.id
        recipient_max_user_id = campaign.recipient_max_user_id
        await session.commit()

    stats = {"delivered": 0, "failed": 0, "processed": 0}
    while stats["processed"] < CAMPAIGN_RECIPIENT_BATCH_SIZE:
        async with AsyncSessionLocal() as session:
            campaign = await session.scalar(
                select(ContentNotificationCampaign)
                .where(ContentNotificationCampaign.id == campaign_id)
                .with_for_update()
            )
            if campaign is None or campaign.completed_at is not None:
                await session.rollback()
                return stats
            recipient = await session.execute(
                select(User.id, User.telegram_id)
                .where(
                    User.id > campaign.last_recipient_user_id,
                    User.id <= recipient_max_user_id,
                    User.is_blocked.is_(False),
                    User.disable_new_circle_notifications.is_(False),
                )
                .order_by(User.id.asc())
                .limit(1)
            )
            recipient_row = recipient.first()
            if recipient_row is None:
                campaign.completed_at = datetime.now(timezone.utc)
                campaign.claimed_at = None
                await session.commit()
                return stats

            user_id, telegram_id = recipient_row
            grant = await session.scalar(
                select(FreeViewGrant).where(
                    FreeViewGrant.campaign_id == campaign_id,
                    FreeViewGrant.user_id == user_id,
                )
            )
            if grant is None:
                grant = FreeViewGrant(
                    campaign_id=campaign_id,
                    user_id=user_id,
                )
                session.add(grant)
                await session.flush()
            grant_id = grant.id
            already_delivered = grant.sent_at is not None or grant.delivery_failed
            await session.commit()

        if not already_delivered:
            attempts = 0
            while True:
                try:
                    await bot.send_message(
                        telegram_id,
                        new_content_notification_text(),
                        reply_markup=new_content_notification_keyboard(grant_id),
                    )
                except TelegramRetryAfter as exc:
                    attempts += 1
                    if attempts > 5:
                        logger.warning(
                            "New-content campaign delivery rate-limited campaign=%s user=%s",
                            campaign_id,
                            user_id,
                        )
                        async with AsyncSessionLocal() as session:
                            campaign = await session.scalar(
                                select(ContentNotificationCampaign)
                                .where(ContentNotificationCampaign.id == campaign_id)
                                .with_for_update()
                            )
                            if campaign:
                                campaign.claimed_at = None
                            await session.commit()
                        return stats
                    await asyncio.sleep(float(exc.retry_after) + 0.1)
                    continue
                except TelegramForbiddenError:
                    async with AsyncSessionLocal() as session:
                        grant = await session.scalar(
                            select(FreeViewGrant).where(FreeViewGrant.id == grant_id)
                        )
                        campaign = await session.scalar(
                            select(ContentNotificationCampaign)
                            .where(ContentNotificationCampaign.id == campaign_id)
                            .with_for_update()
                        )
                        if grant:
                            grant.delivery_failed = True
                        if campaign:
                            campaign.failed_count += 1
                            campaign.last_recipient_user_id = user_id
                        await session.commit()
                    stats["failed"] += 1
                    break
                except TelegramBadRequest as exc:
                    logger.warning(
                        "New-content campaign message rejected campaign=%s user=%s: %s",
                        campaign_id,
                        user_id,
                        exc.message,
                    )
                    async with AsyncSessionLocal() as session:
                        grant = await session.scalar(
                            select(FreeViewGrant).where(FreeViewGrant.id == grant_id)
                        )
                        campaign = await session.scalar(
                            select(ContentNotificationCampaign)
                            .where(ContentNotificationCampaign.id == campaign_id)
                            .with_for_update()
                        )
                        if grant:
                            grant.delivery_failed = True
                        if campaign:
                            campaign.failed_count += 1
                            campaign.last_recipient_user_id = user_id
                        await session.commit()
                    stats["failed"] += 1
                    break
                except TelegramAPIError:
                    logger.warning(
                        "Transient new-content campaign delivery error campaign=%s user=%s",
                        campaign_id,
                        user_id,
                        exc_info=True,
                    )
                    async with AsyncSessionLocal() as session:
                        campaign = await session.scalar(
                            select(ContentNotificationCampaign)
                            .where(ContentNotificationCampaign.id == campaign_id)
                            .with_for_update()
                        )
                        if campaign:
                            campaign.claimed_at = None
                        await session.commit()
                    return stats
                else:
                    async with AsyncSessionLocal() as session:
                        grant = await session.scalar(
                            select(FreeViewGrant).where(FreeViewGrant.id == grant_id)
                        )
                        campaign = await session.scalar(
                            select(ContentNotificationCampaign)
                            .where(ContentNotificationCampaign.id == campaign_id)
                            .with_for_update()
                        )
                        if grant and grant.sent_at is None:
                            grant.sent_at = datetime.now(timezone.utc)
                        if campaign:
                            campaign.delivered_count += 1
                            campaign.last_recipient_user_id = user_id
                        await session.commit()
                    stats["delivered"] += 1
                    break
                break
        else:
            async with AsyncSessionLocal() as session:
                campaign = await session.scalar(
                    select(ContentNotificationCampaign)
                    .where(ContentNotificationCampaign.id == campaign_id)
                    .with_for_update()
                )
                if campaign:
                    campaign.last_recipient_user_id = user_id
                    await session.commit()

        stats["processed"] += 1
        await asyncio.sleep(0.05)

    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(ContentNotificationCampaign)
            .where(ContentNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        if campaign and campaign.completed_at is None:
            campaign.claimed_at = None
            await session.commit()
    return stats


async def run_content_notification_scheduler(bot: Bot) -> None:
    logger.info("New-content notification scheduler started")
    while True:
        try:
            stats = await dispatch_one_content_campaign(bot)
            if stats and stats["processed"]:
                logger.info("New-content campaign delivery: %s", stats)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("New-content notification scheduler iteration failed")
        await asyncio.sleep(CAMPAIGN_CHECK_INTERVAL_SECONDS)
