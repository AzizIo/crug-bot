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
    assert {"feed:popular", "referral", "menu"} <= set(callbacks)
    assert "categories" not in callbacks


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


def test_feed_keyboard_preserves_mode_within_telegram_limit():
    from app.handlers.feed import feed_keyboard

    keyboard = feed_keyboard(987654321, 99, mode="popular")
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "feed:next:99:popular" in callbacks
    assert all(len(callback.encode("utf-8")) <= 64 for callback in callbacks)


def test_circle_card_details_hide_description_and_category():
    from app.handlers.feed import _feed_details
    from app.models.videocircle import VideoCircle

    circle = VideoCircle(
        id=1,
        description="Подпись, которую нельзя показывать",
        category="Спорт",
        views=12,
        likes=3,
    )
    details = _feed_details(circle, 0, 1, "НОВИНКИ", "Автор Circle Nova")
    assert "Подпись, которую нельзя показывать" not in details
    assert "Спорт" not in details
    assert "Автор Circle Nova" in details


def test_admin_circle_details_hide_description_and_category():
    from app.handlers.admin import _circle_details
    from app.models.videocircle import VideoCircle

    circle = VideoCircle(
        id=1,
        description="Служебное старое описание",
        category="Старая категория",
    )
    details = _circle_details(circle, "ПРОВЕРКА ПУБЛИКАЦИИ")
    assert "Служебное старое описание" not in details
    assert "Старая категория" not in details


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
