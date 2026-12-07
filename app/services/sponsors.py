import logging
import time

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.sponsor import SponsorChannel

logger = logging.getLogger(__name__)
_CACHE_SECONDS = 30
_membership_cache: dict[int, tuple[float, bool]] = {}
_sponsor_cache: tuple[float, list[SponsorChannel]] | None = None


class SponsorCheckUnavailable(Exception):
    pass


async def get_sponsors(*, force_refresh: bool = False) -> list[SponsorChannel]:
    global _sponsor_cache
    now = time.monotonic()
    if not force_refresh and _sponsor_cache and _sponsor_cache[0] > now:
        return _sponsor_cache[1]
    async with AsyncSessionLocal() as session:
        sponsors = list((await session.scalars(
            select(SponsorChannel).order_by(SponsorChannel.id)
        )).all())
    _sponsor_cache = (now + _CACHE_SECONDS, sponsors)
    if force_refresh:
        _membership_cache.clear()
    return sponsors


def invalidate_sponsor_cache() -> None:
    global _sponsor_cache
    _sponsor_cache = None
    _membership_cache.clear()


def sponsor_keyboard(sponsors: list[SponsorChannel]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"Подписаться: {sponsor.title}", url=sponsor.invite_url)]
        for sponsor in sponsors
    ]
    rows.append([
        InlineKeyboardButton(text="✅ Проверить подписку", callback_data="sponsors:check")
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def is_sponsor_member(member: object) -> bool:
    status = getattr(member, "status", None)
    return status in {
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER,
    } or (
        status == ChatMemberStatus.RESTRICTED
        and bool(getattr(member, "is_member", False))
    )


async def check_sponsor_membership(
    bot: Bot,
    telegram_id: int,
    *,
    force: bool = False,
) -> tuple[bool, list[SponsorChannel]]:
    sponsors = await get_sponsors(force_refresh=force)
    if not sponsors:
        return True, []

    now = time.monotonic()
    cached = _membership_cache.get(telegram_id)
    if not force and cached and cached[0] > now:
        return cached[1], sponsors

    for sponsor in sponsors:
        try:
            member = await bot.get_chat_member(
                chat_id=sponsor.chat_id,
                user_id=telegram_id,
            )
        except TelegramAPIError as exc:
            logger.warning(
                "Could not check sponsor membership for channel %s",
                sponsor.chat_id,
                exc_info=exc,
            )
            raise SponsorCheckUnavailable from exc
        if not is_sponsor_member(member):
            _membership_cache[telegram_id] = (now + _CACHE_SECONDS, False)
            return False, sponsors

    _membership_cache[telegram_id] = (now + _CACHE_SECONDS, True)
    return True, sponsors
