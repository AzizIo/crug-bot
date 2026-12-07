from aiogram.enums import ButtonStyle

from app.utils.ui import format_number, main_menu, premium_button, progress_bar


def test_format_number():
    assert format_number(999) == "999"
    assert format_number(1500) == "1.5K"
    assert format_number(2_000_000) == "2M"


def test_progress_bar():
    assert progress_bar(1, 4, 4) == "▓░░░"
    assert progress_bar(4, 4, 4) == "▓▓▓▓"


def test_main_menu_has_premium_button(monkeypatch):
    monkeypatch.delenv("PREMIUM_EMOJI_ID", raising=False)
    keyboard = main_menu(is_premium=True)
    buttons = [button for row in keyboard.keyboard for button in row]
    labels = [button.text for button in buttons]
    assert "👀 Смотреть кружки" in labels
    assert "💎 Premium активен" in labels
    premium = next(button for button in buttons if button.text == "💎 Premium активен")
    assert premium.style == ButtonStyle.SUCCESS
    assert premium.icon_custom_emoji_id is None
    assert len(keyboard.keyboard) == 4


def test_more_menu_exposes_secondary_actions():
    from app.utils.ui import more_menu

    keyboard = more_menu()
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert {"feed:popular", "categories", "referral", "menu"} <= set(callbacks)


def test_premium_button_uses_configured_emoji(monkeypatch):
    monkeypatch.setenv("PREMIUM_EMOJI_ID", "valid-emoji-id")
    button = premium_button("Premium", "premium")
    assert button.icon_custom_emoji_id == "valid-emoji-id"
    assert button.style == ButtonStyle.SUCCESS
    keyboard_button = next(
        button
        for row in main_menu().keyboard
        for button in row
        if button.text == "Premium"
    )
    assert keyboard_button.icon_custom_emoji_id == "valid-emoji-id"


def test_feed_keyboard_preserves_mode_and_category_within_telegram_limit():
    from app.handlers.feed import feed_keyboard
    from app.utils.ui import CATEGORIES

    for category in CATEGORIES:
        keyboard = feed_keyboard(987654321, 99, mode="category", category=category)
        callbacks = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]
        assert f"feed:next:99:category:{category}" in callbacks
        assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)


def test_complaint_reasons_are_available_and_callback_data_fits_telegram_limit():
    from app.handlers.feed import _complaint_reason_keyboard

    keyboard = _complaint_reason_keyboard(987654321)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert {
        "complain_reason:987654321:spam",
        "complain_reason:987654321:content",
        "complain_reason:987654321:rights",
        "complain_reason:987654321:other",
        "complain_cancel",
    } <= set(callbacks)
    assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)


def test_admin_review_keyboards_offer_decisions_and_report_resolution():
    from app.handlers.admin import _complaint_keyboard, _moderation_keyboard

    moderation_callbacks = {
        button.callback_data
        for row in _moderation_keyboard(42).inline_keyboard
        for button in row
    }
    complaint_callbacks = {
        button.callback_data
        for row in _complaint_keyboard(42).inline_keyboard
        for button in row
    }
    assert {"admin:approve:42", "admin:reject:42"} <= moderation_callbacks
    assert {"admin:remove:42", "admin:dismiss:42"} <= complaint_callbacks
