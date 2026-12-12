from collections import OrderedDict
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
_MEMBERSHIP_CACHE_MAX_ENTRIES = 10_000
_membership_cache: OrderedDict[int, tuple[float, bool]] = OrderedDict()
_membership_cache_next_cleanup = 0.0
_sponsor_cache: tuple[float, list[SponsorChannel]] | None = None


class SponsorCheckUnavailable(Exception):
    pass


def _clear_membership_cache() -> None:
    global _membership_cache_next_cleanup
    _membership_cache.clear()
    _membership_cache_next_cleanup = 0.0


def _cached_membership(telegram_id: int, now: float) -> bool | None:
    cached = _membership_cache.get(telegram_id)
    if cached is None:
        return None
    expires_at, is_member = cached
    if expires_at <= now:
        del _membership_cache[telegram_id]
        return None
    _membership_cache.move_to_end(telegram_id)
    return is_member


def _remember_membership(telegram_id: int, is_member: bool) -> None:
    global _membership_cache_next_cleanup
    now = time.monotonic()
    if now >= _membership_cache_next_cleanup:
        expired_ids = [
            user_id
            for user_id, (expires_at, _) in _membership_cache.items()
            if expires_at <= now
        ]
        for user_id in expired_ids:
            del _membership_cache[user_id]
        _membership_cache_next_cleanup = now + _CACHE_SECONDS

    _membership_cache.pop(telegram_id, None)
    _membership_cache[telegram_id] = (now + _CACHE_SECONDS, is_member)
    while len(_membership_cache) > _MEMBERSHIP_CACHE_MAX_ENTRIES:
        _membership_cache.popitem(last=False)


async def get_sponsors(*, force_refresh: bool = False) -> list[SponsorChannel]:
    global _sponsor_cache
    now = time.monotonic()
    if not force_refresh and _sponsor_cache and _sponsor_cache[0] > now:
        return _sponsor_cache[1]
    async with AsyncSessionLocal() as session:
        sponsors = list((await session.scalars(
            select(SponsorChannel).order_by(SponsorChannel.id)
        )).all())
    _sponsor_cache = (time.monotonic() + _CACHE_SECONDS, sponsors)
    if force_refresh:
        _clear_membership_cache()
    return sponsors


def invalidate_sponsor_cache() -> None:
    global _sponsor_cache
    _sponsor_cache = None
    _clear_membership_cache()


def sponsor_keyboard(sponsors: list[SponsorChannel]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for sponsor in sponsors:
        rows.append([
            InlineKeyboardButton(text=f"Подписаться: {sponsor.title}", url=sponsor.invite_url)
        ])
        rows.append([
            InlineKeyboardButton(
                text="🎁 Проверить подписку · +1 CC",
                callback_data=f"sponsor:reward:check:{sponsor.id}",
            )
        ])
    rows.append([
        InlineKeyboardButton(text="✅ Проверить все подписки", callback_data="sponsors:check")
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

    if not force:
        cached = _cached_membership(telegram_id, time.monotonic())
        if cached is not None:
            return cached, sponsors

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
            _remember_membership(telegram_id, False)
            return False, sponsors

    _remember_membership(telegram_id, True)
    return True, sponsors
