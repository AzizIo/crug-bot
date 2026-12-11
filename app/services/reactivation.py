import asyncio
import logging
import os
import random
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
DEFAULT_MIN_REPEAT_SECONDS = 30 * 60
DEFAULT_MAX_REPEAT_SECONDS = 5 * 60 * 60
DEFAULT_INTERVAL_SECONDS = 60
DEFAULT_BATCH_SIZE = 100
CLAIM_TTL = timedelta(hours=2)


@dataclass(frozen=True)
class ReactivationConfig:
    enabled: bool
    inactive_hours: int
    min_repeat_seconds: int
    max_repeat_seconds: int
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
    min_repeat = _env_int(
        "REACTIVATION_REPEAT_MIN_SECONDS",
        DEFAULT_MIN_REPEAT_SECONDS,
        1800,
        18000,
    )
    max_repeat = _env_int(
        "REACTIVATION_REPEAT_MAX_SECONDS",
        DEFAULT_MAX_REPEAT_SECONDS,
        1800,
        18000,
    )
    if min_repeat > max_repeat:
        raise ValueError("REACTIVATION_REPEAT_MIN_SECONDS cannot exceed REACTIVATION_REPEAT_MAX_SECONDS")
    return ReactivationConfig(
        enabled=_env_bool("REACTIVATION_ENABLED", True),
        inactive_hours=_env_int("REACTIVATION_INACTIVE_HOURS", DEFAULT_INACTIVE_HOURS, 1, 8760),
        min_repeat_seconds=min_repeat,
        max_repeat_seconds=max_repeat,
        interval_seconds=_env_int(
            "REACTIVATION_CHECK_INTERVAL_SECONDS",
            DEFAULT_INTERVAL_SECONDS,
            30,
            3600,
        ),
        batch_size=_env_int("REACTIVATION_BATCH_SIZE", DEFAULT_BATCH_SIZE, 1, 5000),
    )


def next_reactivation_at(
    now: datetime,
    config: ReactivationConfig,
    *,
    random_seconds: int | None = None,
) -> datetime:
    """Persist a per-user random interval, bounded to 30 minutes–5 hours."""
    seconds = (
        random_seconds
        if random_seconds is not None
        else random.randint(config.min_repeat_seconds, config.max_repeat_seconds)
    )
    if not config.min_repeat_seconds <= seconds <= config.max_repeat_seconds:
        raise ValueError("Random reactivation delay is outside the configured range")
    return now + timedelta(seconds=seconds)


def next_reactivation_at(
    now: datetime,
    config: ReactivationConfig,
    *,
    random_seconds: int | None = None,
) -> datetime:
    """Persist a per-user random interval, bounded to 30 minutes–5 hours."""
    seconds = next_reactivation_delay_seconds(config, random_seconds=random_seconds)
    return now + timedelta(seconds=seconds)


def next_reactivation_delay_seconds(
    config: ReactivationConfig,
    *,
    random_seconds: int | None = None,
) -> int:
    seconds = (
        random_seconds
        if random_seconds is not None
        else random.randint(config.min_repeat_seconds, config.max_repeat_seconds)
    )
    if not config.min_repeat_seconds <= seconds <= config.max_repeat_seconds:
        raise ValueError("Random reactivation delay is outside the configured range")
    return seconds


def reactivation_eligibility_filter(now: datetime, config: ReactivationConfig):
    inactivity_cutoff = now - timedelta(hours=config.inactive_hours)
    return and_(
        User.is_blocked.is_(False),
        User.disable_reactivation.is_(False),
        User.last_activity_at <= inactivity_cutoff,
        or_(
            User.next_reactivation_at.is_(None),
            User.next_reactivation_at <= now,
        ),
    )


def reactivation_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🎬 Смотреть кружки",
            callback_data="feed:new",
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
    stale_claim_cutoff = now - CLAIM_TTL
    limit = batch_size if batch_size is not None else config.batch_size
    limit = max(1, min(int(limit), 5000))

    eligible = and_(
        reactivation_eligibility_filter(now, config),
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
                    reactivation_eligibility_filter(now, config),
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
                        next_reactivation_at=next_reactivation_at(now, config),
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
                    next_reactivation_at=next_reactivation_at(now, config),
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
        "Reactivation scheduler started: enabled=%s inactive_hours=%s repeat_seconds=%s..%s interval_seconds=%s",
        config.enabled,
        config.inactive_hours,
        config.min_repeat_seconds,
        config.max_repeat_seconds,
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
