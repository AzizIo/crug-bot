"""Regression tests for the centralized Telegram Premium Emoji layer."""
import asyncio

from aiogram.methods import AnswerCallbackQuery
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.utils.premium_emoji import (
    EMOJI_IDS,
    premium_emoji_middleware,
    premiumize_markup,
    premiumize_text,
)


def test_custom_emoji_ids_are_numeric_values_from_project_catalog():
    assert EMOJI_IDS
    assert all(value.isdecimal() for value in EMOJI_IDS.values())
    assert all(len(value) >= 10 for value in EMOJI_IDS.values())


def test_html_text_uses_catalogued_custom_emoji_and_keeps_fallbacks():
    rendered = premiumize_text("✅ Готово. 🎲")
    assert EMOJI_IDS["✅"] in rendered
    assert "<tg-emoji" in rendered
    assert rendered.endswith("🎲")
    assert rendered.count("<tg-emoji") == rendered.count("</tg-emoji>")


def test_keyboard_uses_project_id_and_retains_unicode_fallback_for_unknown_emoji():
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💎 Premium", callback_data="premium"),
        InlineKeyboardButton(text="🎲 Новые", callback_data="feed:new"),
    ]])
    transformed, changed = premiumize_markup(markup)
    assert changed
    first, second = transformed.inline_keyboard[0]
    assert first.icon_custom_emoji_id == EMOJI_IDS["💎"]
    assert first.text == "Premium"
    assert second.text == "🎲 Новые"
    assert second.icon_custom_emoji_id is None


def test_non_html_callback_toast_preserves_unicode_emoji():
    async def run():
        method = AnswerCallbackQuery(callback_query_id="test-query", text="✅ Готово")

        async def make_request(_bot, outgoing):
            return outgoing.text

        result = await premium_emoji_middleware(make_request, None, method)
        assert result == "✅ Готово"
        assert method.text == "✅ Готово"

    asyncio.run(run())
