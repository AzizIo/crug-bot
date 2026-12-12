"""Durable sponsor announcements and idempotent subscription rewards."""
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
from app.models.sponsor import (
    SponsorChannel,
    SponsorNotificationCampaign,
    SponsorNotificationDelivery,
    SponsorSubscriptionReward,
)
from app.models.user import User
from app.services.economy import change_balance

logger = logging.getLogger(__name__)

CAMPAIGN_CLAIM_TTL = timedelta(minutes=5)
RECIPIENT_BATCH_SIZE = 200
CHECK_INTERVAL_SECONDS = 15
MAX_RATE_LIMIT_RETRIES = 5
SPONSOR_SUBSCRIPTION_REWARD_CC = 1


def sponsor_notification_text(title: str) -> str:
    return (
        "🤝 <b>НОВЫЙ СПОНСОР KRUGIO</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"📢 Канал: <b>{escape(title)}</b>\n\n"
        "Подпишись на канал и получи награду "
        f"<b>+{SPONSOR_SUBSCRIPTION_REWARD_CC} CC</b>.\n"
        "После подписки нажми кнопку проверки."
    )


def sponsor_notification_keyboard(
    sponsor_id: int,
    invite_url: str,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=invite_url)],
        [InlineKeyboardButton(
            text=f"🎁 Проверить подписку · +{SPONSOR_SUBSCRIPTION_REWARD_CC} CC",
            callback_data=f"sponsor:reward:check:{sponsor_id}",
        )],
    ])


async def queue_sponsor_notification(
    session: AsyncSession,
    sponsor_channel_id: int,
) -> SponsorNotificationCampaign:
    """Snapshot all currently registered users into a durable campaign window."""
    max_user_id = int(await session.scalar(select(func.max(User.id))) or 0)
    campaign = SponsorNotificationCampaign(
        sponsor_channel_id=sponsor_channel_id,
        recipient_max_user_id=max_user_id,
    )
    session.add(campaign)
    await session.flush()
    return campaign


async def award_sponsor_subscription_reward(
    session: AsyncSession,
    *,
    telegram_id: int,
    sponsor_channel_id: int,
) -> bool:
    """Award one CC for a verified sponsor subscription, idempotent per channel/user."""
    user = await session.scalar(
        select(User)
        .where(User.telegram_id == telegram_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise ValueError("Пользователь не найден. Сначала откройте /start.")

    sponsor = await session.scalar(
        select(SponsorChannel).where(SponsorChannel.id == sponsor_channel_id)
    )
    if sponsor is None:
        raise ValueError("Канал спонсора больше недоступен.")

    existing = await session.scalar(
        select(SponsorSubscriptionReward.id).where(
            SponsorSubscriptionReward.sponsor_chat_id == sponsor.chat_id,
            SponsorSubscriptionReward.user_id == user.id,
        )
    )
    if existing is not None:
        return False

    idempotency_key = f"sponsor-subscription:{sponsor.chat_id}:{user.id}"
    session.add(SponsorSubscriptionReward(
        sponsor_chat_id=sponsor.chat_id,
        user_id=user.id,
        reward_amount=SPONSOR_SUBSCRIPTION_REWARD_CC,
        idempotency_key=idempotency_key,
    ))
    await session.flush()
    await change_balance(
        session,
        user,
        SPONSOR_SUBSCRIPTION_REWARD_CC,
        "sponsor_subscription",
        f"Награда за подписку на канал спонсора",
        idempotency_key=idempotency_key,
    )
    return True


async def _claim_next_campaign(now: datetime) -> int | None:
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(SponsorNotificationCampaign)
            .where(
                SponsorNotificationCampaign.completed_at.is_(None),
                or_(
                    SponsorNotificationCampaign.claimed_at.is_(None),
                    SponsorNotificationCampaign.claimed_at <= now - CAMPAIGN_CLAIM_TTL,
                ),
            )
            .order_by(SponsorNotificationCampaign.id.asc())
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
) -> tuple[int, int, int, str, str] | None:
    """Persist an at-most-once send attempt before calling Telegram."""
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(SponsorNotificationCampaign)
            .where(SponsorNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        if campaign is None or campaign.completed_at is not None:
            await session.rollback()
            return None

        sponsor = await session.scalar(
            select(SponsorChannel).where(
                SponsorChannel.id == campaign.sponsor_channel_id
            )
        )
        if sponsor is None:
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
            select(SponsorNotificationDelivery)
            .where(
                SponsorNotificationDelivery.campaign_id == campaign_id,
                SponsorNotificationDelivery.user_id == user_id,
            )
            .with_for_update()
        )
        if delivery is None:
            delivery = SponsorNotificationDelivery(
                campaign_id=campaign_id,
                user_id=user_id,
                delivery_started_at=now,
            )
            session.add(delivery)
            await session.flush()
        elif delivery.sent_at is not None or delivery.delivery_failed:
            campaign.last_recipient_user_id = user_id
            await session.commit()
            return user_id, telegram_id, sponsor.id, sponsor.title, sponsor.invite_url
        elif delivery.delivery_started_at is not None:
            if delivery.delivery_started_at > now - CAMPAIGN_CLAIM_TTL:
                campaign.claimed_at = None
                await session.commit()
                return None
            delivery.delivery_failed = True
            campaign.failed_count += 1
            campaign.last_recipient_user_id = user_id
            await session.commit()
            return user_id, telegram_id, sponsor.id, sponsor.title, sponsor.invite_url
        else:
            delivery.delivery_started_at = now

        campaign.claimed_at = now
        result = (user_id, telegram_id, sponsor.id, sponsor.title, sponsor.invite_url)
        await session.commit()
        return result


async def _refresh_campaign_claim(campaign_id: int, user_id: int) -> None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(SponsorNotificationCampaign)
            .where(SponsorNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        delivery = await session.scalar(
            select(SponsorNotificationDelivery)
            .where(
                SponsorNotificationDelivery.campaign_id == campaign_id,
                SponsorNotificationDelivery.user_id == user_id,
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
            select(SponsorNotificationCampaign)
            .where(SponsorNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        delivery = await session.scalar(
            select(SponsorNotificationDelivery)
            .where(
                SponsorNotificationDelivery.campaign_id == campaign_id,
                SponsorNotificationDelivery.user_id == user_id,
            )
            .with_for_update()
        )
        if campaign is None or delivery is None:
            raise RuntimeError("Sponsor notification delivery record disappeared")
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
    sponsor_id: int,
    title: str,
    invite_url: str,
) -> bool:
    attempts = 0
    while True:
        try:
            await bot.send_message(
                telegram_id,
                sponsor_notification_text(title),
                reply_markup=sponsor_notification_keyboard(sponsor_id, invite_url),
            )
        except TelegramRetryAfter as exc:
            attempts += 1
            if attempts > MAX_RATE_LIMIT_RETRIES:
                logger.warning(
                    "Sponsor campaign rate-limit retries exhausted campaign=%s user=%s",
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
            # Delivery may have succeeded despite a network/server response.
            # Do not retry an ambiguous attempt and risk duplicate sponsor DMs.
            logger.warning(
                "Sponsor notification delivery result is ambiguous campaign=%s user=%s",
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


async def dispatch_one_sponsor_campaign(bot: Bot) -> dict[str, int] | None:
    campaign_id = await _claim_next_campaign(datetime.now(timezone.utc))
    if campaign_id is None:
        return None

    stats = {"delivered": 0, "failed": 0, "processed": 0}
    while stats["processed"] < RECIPIENT_BATCH_SIZE:
        recipient = await _prepare_next_recipient(campaign_id)
        if recipient is None:
            break
        user_id, telegram_id, sponsor_id, title, invite_url = recipient
        # A stale or previously completed row may be returned only to advance
        # the cursor. The durable delivery state prevents a second Telegram DM.
        async with AsyncSessionLocal() as session:
            delivery = await session.scalar(
                select(SponsorNotificationDelivery).where(
                    SponsorNotificationDelivery.campaign_id == campaign_id,
                    SponsorNotificationDelivery.user_id == user_id,
                )
            )
            should_send = bool(
                delivery
                and delivery.sent_at is None
                and not delivery.delivery_failed
                and delivery.delivery_started_at is not None
                and delivery.delivery_started_at > datetime.now(timezone.utc) - CAMPAIGN_CLAIM_TTL
            )
        if should_send:
            delivered = await _send_one(
                bot,
                campaign_id=campaign_id,
                user_id=user_id,
                telegram_id=telegram_id,
                sponsor_id=sponsor_id,
                title=title,
                invite_url=invite_url,
            )
            stats["delivered" if delivered else "failed"] += 1
        else:
            stats["failed"] += 1
        stats["processed"] += 1
        await asyncio.sleep(0.1)

    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(SponsorNotificationCampaign)
            .where(SponsorNotificationCampaign.id == campaign_id)
            .with_for_update()
        )
        if campaign and campaign.completed_at is None:
            campaign.claimed_at = None
            await session.commit()
    return stats


async def run_sponsor_notification_scheduler(bot: Bot) -> None:
    logger.info("Sponsor notification scheduler started")
    while True:
        try:
            stats = await dispatch_one_sponsor_campaign(bot)
            if stats and stats["processed"]:
                logger.info("Sponsor notification campaign delivery: %s", stats)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Sponsor notification scheduler iteration failed")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
