import logging
import os

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)


def configured_admin_ids() -> tuple[int, ...]:
    raw = os.getenv("ADMIN_IDS", "")
    return tuple(sorted({
        int(item.strip())
        for item in raw.split(",")
        if item.strip().isascii() and item.strip().isdecimal()
    }))


async def notify_admins(
    bot: Bot,
    text: str,
    *,
    button_text: str,
    callback_data: str,
) -> None:
    """Send an event notification to every configured admin.

    Notification delivery is deliberately best-effort: a blocked bot or a
    temporary Telegram API failure must not roll back a user action.
    """
    admin_ids = configured_admin_ids()
    if not admin_ids:
        logger.warning("ADMIN_IDS is empty; admin event notification was not sent")
        return

    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=button_text, callback_data=callback_data)
    ]])
    for admin_id in admin_ids:
        try:
            await bot.send_message(
                admin_id,
                text,
                reply_markup=keyboard,
            )
        except TelegramAPIError:
            logger.warning(
                "Could not deliver admin notification to telegram_id=%s",
                admin_id,
                exc_info=True,
            )
