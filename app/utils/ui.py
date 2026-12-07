import os

from aiogram.enums import ButtonStyle
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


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


def main_menu(is_premium: bool = False) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👀  Смотреть кружки", callback_data="feed:new", style=ButtonStyle.PRIMARY)],
        [
            InlineKeyboardButton(text="👤  Профиль", callback_data="profile"),
            premium_button("💎  Premium" if not is_premium else "💎  Premium активен", "premium"),
        ],
        [
            InlineKeyboardButton(text="⭐  Избранное", callback_data="favorites"),
            InlineKeyboardButton(text="➕  Публикация", callback_data="publish:start", style=ButtonStyle.SUCCESS),
        ],
        [
            InlineKeyboardButton(text="🎁  Бонус", callback_data="daily", style=ButtonStyle.SUCCESS),
            InlineKeyboardButton(text="•••  Ещё", callback_data="more"),
        ],
    ])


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
