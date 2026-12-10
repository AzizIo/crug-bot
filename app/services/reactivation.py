import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import and_, or_, select, update

from app.db import AsyncSessionLocal
from app.models.user import User

logger = logging.getLogger(__name__)

DEFAULT_INACTIVE_HOURS = 1
DEFAULT_REPEAT_HOURS = 1
DEFAULT_INTERVAL_SECONDS = 3600
DEFAULT_BATCH_SIZE = 100
CLAIM_TTL = timedelta(hours=2)


@dataclass(frozen=True)
class ReactivationConfig:
    enabled: bool
    inactive_hours: int
    repeat_hours: int
    interval_seconds: int
    batch_size: int


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def get_reactivation_config() -> ReactivationConfig:
    return ReactivationConfig(
        enabled=_env_bool("REACTIVATION_ENABLED", True),
        inactive_hours=_env_int("REACTIVATION_INACTIVE_HOURS", DEFAULT_INACTIVE_HOURS, 1, 8760),
        repeat_hours=_env_int("REACTIVATION_REPEAT_HOURS", DEFAULT_REPEAT_HOURS, 1, 8760),
        interval_seconds=_env_int(
            "REACTIVATION_CHECK_INTERVAL_SECONDS",
            DEFAULT_INTERVAL_SECONDS,
            60,
            86400,
        ),
        batch_size=_env_int("REACTIVATION_BATCH_SIZE", DEFAULT_BATCH_SIZE, 1, 5000),
    )


def reactivation_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🎬 Смотреть кружки",
            callback_data="feed:new",
        )],
        [InlineKeyboardButton(
            text="🔕 Отключить напоминания",
            callback_data="notifications:reactivation:disable",
        )],
    ])


async def send_reactivation_test(bot: Bot, telegram_id: int) -> None:
    """Send the real reactivation message immediately for an admin delivery check."""
    await bot.send_message(
        telegram_id,
        _notification_text(),
        reply_markup=reactivation_keyboard(),
    )


def _notification_text() -> str:
    return "Кружки ждут тебя 😘"


async def send_due_reactivation_notifications(
    bot: Bot,
    *,
    now: datetime | None = None,
    batch_size: int | None = None,
) -> dict[str, int]:
    """Claim and send one bounded batch of due reactivation messages.

    Successful sends are recorded separately from user activity. A normal user
    interaction clears any outstanding claim and restarts the inactivity clock.
    """
    config = get_reactivation_config()
    if not config.enabled:
        return {"claimed": 0, "delivered": 0, "blocked": 0, "failed": 0}

    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    inactivity_cutoff = now - timedelta(hours=config.inactive_hours)
    repeat_cutoff = now - timedelta(hours=config.repeat_hours)
    stale_claim_cutoff = now - CLAIM_TTL
    limit = batch_size if batch_size is not None else config.batch_size
    limit = max(1, min(int(limit), 5000))

    eligible = and_(
        User.is_blocked.is_(False),
        User.disable_reactivation.is_(False),
        User.last_activity_at <= inactivity_cutoff,
        or_(
            User.last_reactivation_at.is_(None),
            User.last_activity_at > User.last_reactivation_at,
            User.last_reactivation_at <= repeat_cutoff,
        ),
        or_(
            User.reactivation_claimed_at.is_(None),
            User.reactivation_claimed_at <= stale_claim_cutoff,
        ),
    )

    async with AsyncSessionLocal() as session:
        users = list((await session.scalars(
            select(User)
            .where(eligible)
            .order_by(User.last_activity_at.asc(), User.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )).all())
        recipient_ids = [user.id for user in users]
        for user in users:
            user.reactivation_claimed_at = now
        await session.commit()

    stats = {
        "claimed": len(recipient_ids),
        "delivered": 0,
        "blocked": 0,
        "failed": 0,
    }
    for index, user_id in enumerate(recipient_ids):
        # Stay comfortably below Telegram's global message throughput limit.
        if index:
            await asyncio.sleep(0.05)

        # Recheck the claim and activity immediately before sending. If the user
        # became active or opted out after the batch was selected, skip delivery.
        async with AsyncSessionLocal() as session:
            user = await session.scalar(
                select(User)
                .where(
                    User.id == user_id,
                    User.reactivation_claimed_at == now,
                    User.is_blocked.is_(False),
                    User.disable_reactivation.is_(False),
                    User.last_activity_at <= inactivity_cutoff,
                )
                .with_for_update()
            )
            telegram_id = user.telegram_id if user else None
            if not user:
                await session.rollback()
                continue
            await session.commit()

        try:
            await bot.send_message(
                telegram_id,
                _notification_text(),
                reply_markup=reactivation_keyboard(),
            )
        except TelegramForbiddenError:
            # Do not set the administrative is_blocked flag: this user may
            # unblock the bot and return later. Record the attempt to avoid
            # retrying the same unreachable chat on every scheduler cycle.
            async with AsyncSessionLocal() as session:
                await session.execute(
                    update(User)
                    .where(
                        User.id == user_id,
                        User.reactivation_claimed_at == now,
                    )
                    .values(
                        last_reactivation_at=now,
                        reactivation_claimed_at=None,
                    )
                )
                await session.commit()
            stats["blocked"] += 1
            continue
        except TelegramAPIError:
            # Keep the claim for CLAIM_TTL to avoid hammering a user when
            # Telegram is temporarily rejecting messages.
            stats["failed"] += 1
            logger.warning(
                "Could not send reactivation message to user id=%s",
                user_id,
                exc_info=True,
            )
            continue

        async with AsyncSessionLocal() as session:
            result = await session.execute(
                update(User)
                .where(
                    User.id == user_id,
                    User.reactivation_claimed_at == now,
                )
                .values(
                    last_reactivation_at=now,
                    reactivation_claimed_at=None,
                )
            )
            await session.commit()
            if result.rowcount:
                stats["delivered"] += 1

    return stats


async def run_reactivation_scheduler(bot: Bot) -> None:
    """Long-running scheduler loop. Cancellation is handled by the bot entrypoint."""
    config = get_reactivation_config()
    logger.info(
        "Reactivation scheduler started: enabled=%s inactive_hours=%s repeat_hours=%s interval_seconds=%s",
        config.enabled,
        config.inactive_hours,
        config.repeat_hours,
        config.interval_seconds,
    )
    while True:
        interval_seconds = DEFAULT_INTERVAL_SECONDS
        try:
            config = get_reactivation_config()
            interval_seconds = config.interval_seconds
            if config.enabled:
                stats = await send_due_reactivation_notifications(bot)
                if stats["claimed"]:
                    logger.info("Reactivation batch: %s", stats)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Reactivation scheduler iteration failed")

        await asyncio.sleep(interval_seconds)
