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
