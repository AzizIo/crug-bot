from app.services.economy import configured_first_purchase_bonus, first_purchase_bonus_preview
from app.services.marketplace import (
    default_profile_nickname,
)
from app.services.bundles import validate_bundle_price


def test_default_profile_nickname_falls_back_when_legacy_name_is_invalid():
    assert default_profile_nickname(".", 12345) == "Автор 12345"


def test_author_bundle_price_is_set_by_the_creator():
    assert validate_bundle_price(15) == 15
    assert validate_bundle_price(0) == 0


def test_author_bundle_price_rejects_invalid_values():
    for value in (-1, True, 1.5, "12"):
        try:
            validate_bundle_price(value)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid author bundle price was accepted")


def test_first_purchase_bonus_preview(monkeypatch):
    monkeypatch.setenv("FIRST_PURCHASE_BONUS_ENABLED", "true")
    monkeypatch.setenv("FIRST_PURCHASE_BONUS_PERCENT", "100")
    monkeypatch.setenv("FIRST_PURCHASE_BONUS_HOURS", "24")
    assert configured_first_purchase_bonus()["enabled"] is True
    assert first_purchase_bonus_preview(1000) == {
        "enabled": True,
        "bonus": 1000,
        "total": 2000,
        "hours": 24,
    }

def test_manual_author_bundle_composition_is_rejected():
    import asyncio

    from app.services.bundles import update_author_bundle_items

    async def run():
        try:
            await update_author_bundle_items(None, 1, 1, [10, 11])
        except ValueError as exc:
            assert "автоматически" in str(exc)
        else:
            raise AssertionError("Manual bundle composition must be disabled")

    asyncio.run(run())


def test_full_author_bundle_migration_is_present():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "0014_full_author_bundle.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0014_full_author_bundle"' in migration
    assert "is_full_collection" in migration
    assert "uq_author_bundle_full_collection_author" in migration
    assert "author_bundle_purchases" in migration
    assert "NOT EXISTS" in migration


def test_reactivation_configuration_has_safe_defaults_and_valid_overrides(monkeypatch):
    from app.services.reactivation import get_reactivation_config

    for key in (
        "REACTIVATION_ENABLED",
        "REACTIVATION_INACTIVE_DAYS",
        "REACTIVATION_REPEAT_DAYS",
        "REACTIVATION_INACTIVE_HOURS",
        "REACTIVATION_REPEAT_HOURS",
        "REACTIVATION_REPEAT_MIN_SECONDS",
        "REACTIVATION_REPEAT_MAX_SECONDS",
        "REACTIVATION_CHECK_INTERVAL_SECONDS",
        "REACTIVATION_BATCH_SIZE",
    ):
        monkeypatch.delenv(key, raising=False)

    config = get_reactivation_config()
    assert config.enabled is True
    assert config.inactive_hours == 1
    assert config.min_repeat_seconds == 1800
    assert config.max_repeat_seconds == 18000
    assert config.interval_seconds == 60
    assert config.batch_size == 100

    monkeypatch.setenv("REACTIVATION_ENABLED", "false")
    monkeypatch.setenv("REACTIVATION_INACTIVE_HOURS", "14")
    monkeypatch.setenv("REACTIVATION_REPEAT_MIN_SECONDS", "5400")
    monkeypatch.setenv("REACTIVATION_REPEAT_MAX_SECONDS", "16200")
    monkeypatch.setenv("REACTIVATION_CHECK_INTERVAL_SECONDS", "600")
    monkeypatch.setenv("REACTIVATION_BATCH_SIZE", "250")
    config = get_reactivation_config()
    assert config.enabled is False
    assert config.inactive_hours == 14
    assert config.min_repeat_seconds == 5400
    assert config.max_repeat_seconds == 16200
    assert config.interval_seconds == 60
    assert config.batch_size == 250


def test_reactivation_configuration_rejects_invalid_values(monkeypatch):
    from app.services.reactivation import get_reactivation_config

    monkeypatch.setenv("REACTIVATION_INACTIVE_HOURS", "0")
    try:
        get_reactivation_config()
    except ValueError as exc:
        assert "REACTIVATION_INACTIVE_HOURS" in str(exc)
    else:
        raise AssertionError("Invalid reactivation inactivity window was accepted")


def test_reactivation_migration_is_chained_after_full_author_bundle():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "0015_user_reactivation.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0015_user_reactivation"' in migration
    assert 'down_revision = "0014_full_author_bundle"' in migration
    assert "last_activity_at" in migration
    assert "disable_reactivation" in migration
    assert "ix_users_reactivation_candidates" in migration


def test_reactivation_reminders_migration_enables_every_existing_user():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "0016_reactivation_always_enabled.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0016_reactivation_always_enabled"' in migration
    assert 'down_revision = "0015_user_reactivation"' in migration
    assert "UPDATE users SET disable_reactivation = false" in migration


def test_user_anonymity_migration_follows_reactivation_migration():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "0017_user_anonymity.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0017_user_anonymity"' in migration
    assert 'down_revision = "0016_reactivation_always_enabled"' in migration
    assert '"is_anonymous"' in migration


def test_anonymous_profile_hides_telegram_identity_and_contact_button(monkeypatch):
    from types import SimpleNamespace

    from app.handlers.profiles import _privacy_content

    profile = SimpleNamespace(
        allow_contact_purchase=False,
        moderation_status="approved",
        has_approved_version=True,
    )
    user = SimpleNamespace(is_anonymous=True, telegram_id=789)
    text, keyboard = _privacy_content(profile, user)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "Анонимность в ленте: <b>включена</b>" in text
    assert "Telegram-имя и @username скрыты в ленте" in text
    assert "privacy_anonymous_set:0" in callbacks
    assert "privacy_contact_set:1" in callbacks


def test_admin_identity_is_never_publicly_linked_from_feed(monkeypatch):
    from app.handlers.feed import _is_admin_telegram_user

    monkeypatch.setenv("ADMIN_IDS", "123, 456")
    assert _is_admin_telegram_user(123) is True
    assert _is_admin_telegram_user(456) is True
    assert _is_admin_telegram_user(789) is False


def test_reactivation_test_sender_uses_the_same_reminder_message():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.services.reactivation import send_reactivation_test

    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(send_reactivation_test(bot, 123))

    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.args[0] == 123
    assert bot.send_message.await_args.args[1] == "Кружки ждут тебя 😘"
    keyboard = bot.send_message.await_args.kwargs["reply_markup"]
    button = keyboard.inline_keyboard[0][0]
    assert button.text == "🎬 Смотреть кружки"
    assert button.callback_data == "feed:new"


def test_admin_circle_anonymity_migration_follows_user_anonymity():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "0018_anonymous_admin_circles.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0018_anonymous_admin_circles"' in migration
    assert 'down_revision = "0017_user_anonymity"' in migration
    assert '"is_anonymous"' in migration
    assert "action = 'trusted_import'" in migration


def test_creator_onboarding_uses_one_complete_moderation_submission():
    from app.handlers.profiles import CREATOR_INTRO_TEXT, LEGACY_CREATOR_PAYOUT_COPY, creator_intro_keyboard

    callbacks = [
        button.callback_data
        for row in creator_intro_keyboard().inline_keyboard
        for button in row
    ]
    assert "creator:onboarding:agree" in callbacks
    assert "18 лет" not in CREATOR_INTRO_TEXT
    assert "несовершеннолетними" in CREATOR_INTRO_TEXT
    assert "уникальный просмотр" not in CREATOR_INTRO_TEXT.lower()
    assert "авторский доход" not in CREATOR_INTRO_TEXT.lower()
    assert "разовый бонус 6 cc" in CREATOR_INTRO_TEXT.lower()
    assert "40%" in CREATOR_INTRO_TEXT
    assert "бонусные и промо-cc не учитываются" in CREATOR_INTRO_TEXT.lower()
    assert "вывод доступен от <b>200 stars</b>" in CREATOR_INTRO_TEXT.lower()
    assert "переводятся вручную после заявки" in CREATOR_INTRO_TEXT.lower()
    assert "40% по умолчанию" in LEGACY_CREATOR_PAYOUT_COPY
    assert "бонусные и промо-cc не создают выводимый доход" in LEGACY_CREATOR_PAYOUT_COPY.lower()
    assert "цена набора" in CREATOR_INTRO_TEXT.lower()
    assert "Старый баланс VC сохраняется отдельно." in LEGACY_CREATOR_PAYOUT_COPY
    assert "Доступность автоматического вывода зависит от платёжного партнёра." in LEGACY_CREATOR_PAYOUT_COPY
    assert "можно вывести вручную" not in CREATOR_INTRO_TEXT
    assert "перевод на карту" not in CREATOR_INTRO_TEXT
    assert "@vivod_krug" not in CREATOR_INTRO_TEXT
    assert "@vivid_crug" not in CREATOR_INTRO_TEXT
    assert "t.me/" not in CREATOR_INTRO_TEXT


def test_withdrawable_balance_migration_follows_anonymity_migration():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "0019_withdrawable_creator_balance.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0019_creator_withdrawal"' in migration
    assert 'down_revision = "0018_anonymous_admin_circles"' in migration
    assert '"withdrawable_balance"' in migration


def test_pending_bundle_price_migration_follows_withdrawable_balance():
    from pathlib import Path

    migration = (
        Path(__file__).parents[1]
        / "migrations"
        / "versions"
        / "0020_pending_bundle_price.py"
    ).read_text(encoding="utf-8")
    assert 'revision = "0020_pending_bundle_price"' in migration
    assert 'down_revision = "0019_creator_withdrawal"' in migration
    assert '"pending_collection_price"' in migration


def test_creator_onboarding_requests_bundle_price_before_moderation():
    from app.handlers.states import CreatorOnboarding
    from app.handlers.profiles import CREATOR_INTRO_TEXT

    assert CreatorOnboarding.price is not None
    assert "цена набора" in CREATOR_INTRO_TEXT.lower()


def test_creator_profile_moderation_keeps_photo_description_nickname_and_price_together():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.services.marketplace import submit_profile_for_moderation, set_profile_moderation

    profile = SimpleNamespace(
        id=7,
        user_id=70,
        nickname="Old name",
        description="Old description",
        photo_file_id="old-photo",
        collection_price=10,
        pending_nickname=None,
        pending_description=None,
        pending_photo_file_id=None,
        pending_collection_price=None,
        moderation_status="draft",
        moderation_note=None,
        submitted_at=None,
        reviewed_at=None,
        has_approved_version=False,
    )
    session = SimpleNamespace(
        add=lambda _item: None,
        flush=AsyncMock(),
        scalar=AsyncMock(return_value=None),
    )

    asyncio.run(submit_profile_for_moderation(
        session,
        profile,
        nickname="New name",
        description="New description",
        photo_file_id="new-photo",
        collection_price=125,
    ))
    assert profile.moderation_status == "pending"
    assert profile.pending_nickname == "New name"
    assert profile.pending_description == "New description"
    assert profile.pending_photo_file_id == "new-photo"
    assert profile.pending_collection_price == 125

    asyncio.run(set_profile_moderation(session, profile, "approved"))
    assert profile.nickname == "New name"
    assert profile.description == "New description"
    assert profile.photo_file_id == "new-photo"
    assert profile.collection_price == 125
    assert profile.pending_collection_price is None
