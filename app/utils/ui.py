import os

from aiogram.enums import ButtonStyle
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


LOGO = "🎬"
NAME = "Circle Nova"
CATEGORIES = ["Юмор", "Обучение", "Музыка", "Спорт", "Life", "Разное"]
CATEGORY_ICONS = {
    "Юмор": "😄",
    "Обучение": "🧠",
    "Музыка": "🎵",
    "Спорт": "🏆",
    "Life": "✨",
    "Разное": "🎲",
}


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
        return f"{value / 1_000_000:.1f}M".replace(".0M", "M")
    if value >= 1_000:
        return f"{value / 1_000:.1f}K".replace(".0K", "K")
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
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="👀 Смотреть кружки", style=ButtonStyle.PRIMARY)],
            [
                KeyboardButton(text="👤 Профиль", style=ButtonStyle.PRIMARY),
                KeyboardButton(
                    text=premium_label,
                    style=ButtonStyle.SUCCESS,
                    icon_custom_emoji_id=emoji_id or None,
                ),
            ],
            [
                KeyboardButton(text="⭐ Избранное"),
                KeyboardButton(text="➕ Публикация", style=ButtonStyle.SUCCESS),
            ],
            [
                KeyboardButton(text="🎁 Бонус", style=ButtonStyle.SUCCESS),
                KeyboardButton(text="☰ Ещё"),
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Выберите раздел",
    )


def more_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🔥  Популярное", callback_data="feed:popular", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton(text="🏷  Категории", callback_data="categories", style=ButtonStyle.PRIMARY),
        ],
        [InlineKeyboardButton(text="🔗  Пригласить друга", callback_data="referral")],
        [InlineKeyboardButton(text="⌂  Главное меню", callback_data="menu")],
    ])


def back_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="◀️  Назад в ленту", callback_data="feed:new")],
        [InlineKeyboardButton(text="⌂  Главное меню", callback_data="menu")],
    ])
