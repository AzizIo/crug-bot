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
from sqlalchemy import func, or_, select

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
    "admin_import": 10,
}
CAMPAIGN_CLAIM_TTL = timedelta(minutes=5)
CAMPAIGN_RECIPIENT_BATCH_SIZE = 200
CAMPAIGN_CHECK_INTERVAL_SECONDS = 15
MAX_RATE_LIMIT_RETRIES = 5


async def register_published_circle(
    session,
    circle_id: int,
    *,
    source: str,
) -> int | None:
    """Record a published circle and queue notifications at the source threshold.

    Community publications are grouped in threshold-sized campaigns as they
    arrive. Trusted admin imports are deliberately only recorded here: the
    admin's explicit "finish upload" action finalizes the whole import batch,
    so a batch of 100 circles creates one campaign rather than ten.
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

    if source == "admin_import":
        # The admin importer commits each incoming video separately. Do not
        # create a campaign on every threshold crossing; wait until the admin
        # explicitly finishes this upload batch.
        pending_count = await session.scalar(
            select(func.count()).select_from(ContentNotificationEvent).where(
                ContentNotificationEvent.source == source,
                ContentNotificationEvent.campaign_id.is_(None),
            )
        )
        counter.pending_count = int(pending_count or 0)
        await session.flush()
        return None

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


async def finalize_published_circle_batch(
    session,
    *,
    source: str,
) -> tuple[int | None, int]:
    """Turn all pending published circles for a completed batch into one campaign.

    Returns the created campaign ID (or None below threshold) and the number
    of pending circles included/retained. The source counter serializes this
    operation with concurrent publishers and repeated finish-button clicks.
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

    pending = list((await session.scalars(
        select(ContentNotificationEvent)
        .where(
            ContentNotificationEvent.source == source,
            ContentNotificationEvent.campaign_id.is_(None),
        )
        .order_by(ContentNotificationEvent.id.asc())
        .with_for_update()
    )).all())
    pending_count = len(pending)
    counter.pending_count = pending_count
    if pending_count < threshold:
        await session.flush()
        return None, pending_count

    max_user_id = int(await session.scalar(select(func.max(User.id))) or 0)
    first_id, last_id = pending[0].id, pending[-1].id
    campaign = ContentNotificationCampaign(
        source=source,
        circle_count=pending_count,
        idempotency_key=f"{source}:{first_id}:{last_id}",
        recipient_max_user_id=max_user_id,
    )
    session.add(campaign)
    await session.flush()

    for item in pending:
        item.campaign_id = campaign.id
    counter.pending_count = 0
    await session.flush()
    return campaign.id, pending_count


def new_content_notification_keyboard(grant_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="🎬 Смотреть бесплатно",
            callback_data=f"feed:free:{grant_id}",
        )
    ]])


def new_content_notification_text() -> str:
    return (
        "🎉 <b>НОВЫЕ КРУЖКИ УЖЕ В ЛЕНТЕ!</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "👀 Загляни посмотреть свежие видео и оцени публикации.\n\n"
        "🎁 <b>Тебя ждёт 1 бесплатный просмотр!</b>"
    )


async def _claim_next_campaign(now: datetime) -> tuple[int, int] | None:
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(ContentNotificationCampaign)
            .where(
                ContentNotificationCampaign.completed_at.is_(None),
                or_(
                    ContentNotificationCampaign.claimed_at.is_(None),
                    ContentNotificationCampaign.claimed_at <= now - CAMPAIGN_CLAIM_TTL,
                ),
            )
            .order_by(ContentNotificationCampaign.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if campaign is None:
            return None
        campaign.claimed_at = now
        result = (campaign.id, campaign.recipient_max_user_id)
        await session.commit()
        return result


async def _prepare_next_recipient(
    campaign_id: int,
    recipient_max_user_id: int,
) -> tuple[int, int, int, bool] | None:
    """Reserve one recipient attempt durably before calling Telegram."""
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(ContentNotificationCampaign)
            .where(ContentNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        if campaign is None or campaign.completed_at is not None:
            await session.rollback()
            return None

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
        row = recipient.first()
        if row is None:
            campaign.completed_at = now
            campaign.claimed_at = None
            await session.commit()
            return None

        user_id, telegram_id = row
        grant = await session.scalar(
            select(FreeViewGrant)
            .where(
                FreeViewGrant.campaign_id == campaign_id,
                FreeViewGrant.user_id == user_id,
            )
            .with_for_update()
        )
        if grant is None:
            grant = FreeViewGrant(
                campaign_id=campaign_id,
                user_id=user_id,
            )
            session.add(grant)
            await session.flush()

        should_send = False
        if grant.sent_at is not None or grant.delivery_failed:
            # This recipient was already completed or permanently failed.
            pass
        elif grant.delivery_started_at is not None:
            if grant.delivery_started_at > now - CAMPAIGN_CLAIM_TTL:
                # Another worker may still be inside Telegram's send call.
                # Yield the campaign rather than racing that in-flight attempt.
                campaign.claimed_at = None
                await session.commit()
                return None
            # A prior worker died during an ambiguous network operation. Do not
            # send a second notification to this user after the attempt went stale.
            grant.delivery_failed = True
            campaign.failed_count += 1
        else:
            grant.delivery_started_at = now
            should_send = True

        campaign.last_recipient_user_id = user_id if not should_send else campaign.last_recipient_user_id
        campaign.claimed_at = now
        await session.commit()
        return user_id, telegram_id, grant.id, should_send


async def _refresh_campaign_claim(campaign_id: int, grant_id: int) -> None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(ContentNotificationCampaign)
            .where(ContentNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        grant = await session.scalar(
            select(FreeViewGrant)
            .where(FreeViewGrant.id == grant_id)
            .with_for_update()
        )
        if campaign and grant and campaign.completed_at is None:
            # Keep both the campaign claim and this in-flight delivery fresh.
            # Otherwise a long Telegram retry_after could be mistaken for a
            # crashed worker by another scheduler process.
            campaign.claimed_at = now
            grant.delivery_started_at = now
            await session.commit()


async def _sleep_with_campaign_claim_refresh(
    campaign_id: int,
    grant_id: int,
    delay_seconds: float,
) -> None:
    """Sleep through long Telegram rate limits without letting the lease expire."""
    remaining = max(0.0, float(delay_seconds))
    heartbeat_interval = max(1.0, CAMPAIGN_CLAIM_TTL.total_seconds() / 3)
    while remaining > 0:
        interval = min(remaining, heartbeat_interval)
        await asyncio.sleep(interval)
        remaining -= interval
        if remaining > 0:
            await _refresh_campaign_claim(campaign_id, grant_id)


async def _finish_delivery(
    *,
    campaign_id: int,
    user_id: int,
    grant_id: int,
    delivered: bool,
) -> None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(ContentNotificationCampaign)
            .where(ContentNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        grant = await session.scalar(
            select(FreeViewGrant)
            .where(FreeViewGrant.id == grant_id)
            .with_for_update()
        )
        if campaign is None or grant is None:
            raise RuntimeError("New-content notification delivery record disappeared")
        if delivered:
            if grant.sent_at is None:
                grant.sent_at = now
                campaign.delivered_count += 1
        elif not grant.delivery_failed:
            grant.delivery_failed = True
            campaign.failed_count += 1
        campaign.last_recipient_user_id = max(
            campaign.last_recipient_user_id,
            user_id,
        )
        campaign.claimed_at = now
        await session.commit()


async def _send_one_grant(
    bot: Bot,
    *,
    campaign_id: int,
    user_id: int,
    telegram_id: int,
    grant_id: int,
) -> bool:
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
            if attempts > MAX_RATE_LIMIT_RETRIES:
                logger.warning(
                    "New-content delivery exhausted rate-limit retries campaign=%s user=%s",
                    campaign_id,
                    user_id,
                )
                await _finish_delivery(
                    campaign_id=campaign_id,
                    user_id=user_id,
                    grant_id=grant_id,
                    delivered=False,
                )
                return False
            await _refresh_campaign_claim(campaign_id, grant_id)
            await _sleep_with_campaign_claim_refresh(
                campaign_id,
                grant_id,
                float(exc.retry_after) + 0.1,
            )
            continue
        except TelegramForbiddenError:
            logger.info(
                "New-content recipient cannot receive messages campaign=%s user=%s",
                campaign_id,
                user_id,
            )
            await _finish_delivery(
                campaign_id=campaign_id,
                user_id=user_id,
                grant_id=grant_id,
                delivered=False,
            )
            return False
        except TelegramBadRequest as exc:
            logger.warning(
                "New-content message rejected campaign=%s user=%s: %s",
                campaign_id,
                user_id,
                exc.message,
            )
            await _finish_delivery(
                campaign_id=campaign_id,
                user_id=user_id,
                grant_id=grant_id,
                delivered=False,
            )
            return False
        except TelegramAPIError:
            # A network/server error can happen after Telegram accepted the
            # request. Mark the attempt final rather than risking a duplicate.
            logger.warning(
                "Ambiguous new-content delivery result campaign=%s user=%s",
                campaign_id,
                user_id,
                exc_info=True,
            )
            await _finish_delivery(
                campaign_id=campaign_id,
                user_id=user_id,
                grant_id=grant_id,
                delivered=False,
            )
            return False
        else:
            await _finish_delivery(
                campaign_id=campaign_id,
                user_id=user_id,
                grant_id=grant_id,
                delivered=True,
            )
            return True


async def dispatch_one_content_campaign(bot: Bot) -> dict[str, int] | None:
    """Deliver one campaign with a durable, at-most-once per-user send attempt."""
    claimed = await _claim_next_campaign(datetime.now(timezone.utc))
    if claimed is None:
        return None
    campaign_id, recipient_max_user_id = claimed
    stats = {"delivered": 0, "failed": 0, "processed": 0}

    while stats["processed"] < CAMPAIGN_RECIPIENT_BATCH_SIZE:
        recipient = await _prepare_next_recipient(
            campaign_id,
            recipient_max_user_id,
        )
        if recipient is None:
            break

        user_id, telegram_id, grant_id, should_send = recipient
        if should_send:
            delivered = await _send_one_grant(
                bot,
                campaign_id=campaign_id,
                user_id=user_id,
                telegram_id=telegram_id,
                grant_id=grant_id,
            )
            stats["delivered" if delivered else "failed"] += 1
        else:
            stats["failed"] += 1

        stats["processed"] += 1
        await asyncio.sleep(0.1)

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
