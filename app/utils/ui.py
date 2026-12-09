import os

from aiogram.enums import ButtonStyle
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from app.features import monetization_enabled


LOGO = "🎬"
NAME = "Circle Nova"
FEED_BUTTON_TEXT = "🎲 Смотреть кружки"
BALANCE_BUTTON_TEXT = "💰 Баланс"


def premium_button(text: str, callback_data: str) -> InlineKeyboardButton:
    emoji_id = os.getenv("PREMIUM_EMOJI_ID", "").strip()
    return InlineKeyboardButton(
        text=text,
        callback_data=callback_data,
        style=ButtonStyle.SUCCESS,
        icon_custom_emoji_id=emoji_id or None,
    )


def format_number(value: int) -> str:
    value = max(0, int(value))
    if value >= 1_000_000:
        tenths = (value * 10 + 500_000) // 1_000_000
        return f"{tenths // 10}.{tenths % 10}M".replace(".0M", "M")
    if value >= 1_000:
        tenths = (value * 10 + 500) // 1_000
        return f"{tenths // 10}.{tenths % 10}K".replace(".0K", "K")
    return str(value)


def progress_bar(current: int, total: int, length: int = 8) -> str:
    if total <= 0:
        return "─" * length
    filled = round((current / total) * length)
    return "▓" * filled + "░" * (length - filled)


def main_menu(is_premium: bool = False) -> ReplyKeyboardMarkup:
    emoji_id = os.getenv("PREMIUM_EMOJI_ID", "").strip()
    premium_label = "Premium активен" if is_premium else "Premium"
    if not emoji_id:
        premium_label = f"💎 {premium_label}"
    if monetization_enabled():
        keyboard = [
            [KeyboardButton(text=FEED_BUTTON_TEXT, style=ButtonStyle.PRIMARY)],
            [KeyboardButton(text="👥 Смотреть анкеты", style=ButtonStyle.PRIMARY)],
            [
                KeyboardButton(text="👤 Мой профиль", style=ButtonStyle.PRIMARY),
                KeyboardButton(text="➕ Загрузить кружок", style=ButtonStyle.SUCCESS),
            ],
            [
                KeyboardButton(text=BALANCE_BUTTON_TEXT, style=ButtonStyle.SUCCESS),
                KeyboardButton(text="🎁 Бонусы", style=ButtonStyle.SUCCESS),
            ],
            [
                KeyboardButton(text="🔗 Пригласить друга", style=ButtonStyle.PRIMARY),
                KeyboardButton(text=premium_label, style=ButtonStyle.SUCCESS, icon_custom_emoji_id=emoji_id or None),
            ],
        ]
    else:
        keyboard = [
            [KeyboardButton(text=FEED_BUTTON_TEXT, style=ButtonStyle.PRIMARY)],
            [KeyboardButton(text="➕ Загрузить кружок", style=ButtonStyle.SUCCESS)],
        ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите раздел",
    )

def more_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔗  Пригласить друга", callback_data="referral")],
        [InlineKeyboardButton(text="⌂  Главное меню", callback_data="menu")],
    ])


def back_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️  Назад в ленту", callback_data="feed:new")],
        [InlineKeyboardButton(text="⌂  Главное меню", callback_data="menu")],
    ])
