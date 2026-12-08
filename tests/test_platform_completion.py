from app.services.economy import configured_first_purchase_bonus, first_purchase_bonus_preview
from app.services.marketplace import (
    collection_max_price_cc,
    collection_min_price_cc,
    default_profile_nickname,
    validate_collection_price,
)


def test_default_profile_nickname_falls_back_when_legacy_name_is_invalid():
    assert default_profile_nickname(".", 12345) == "Автор 12345"


def test_collection_price_validation_is_configurable(monkeypatch):
    monkeypatch.setenv("COLLECTION_MIN_PRICE_CC", "10")
    monkeypatch.setenv("COLLECTION_MAX_PRICE_CC", "500")
    assert collection_min_price_cc() == 10
    assert collection_max_price_cc() == 500
    assert validate_collection_price(10) == 10
    assert validate_collection_price(500) == 500


def test_collection_price_rejects_negative_and_out_of_range(monkeypatch):
    monkeypatch.setenv("COLLECTION_MIN_PRICE_CC", "0")
    monkeypatch.setenv("COLLECTION_MAX_PRICE_CC", "100")
    for value in (-1, 101, "bad"):
        try:
            validate_collection_price(value)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid collection price was accepted")


def test_collection_price_rejects_non_integer_values():
    for value in (True, 1.5, "12"):
        try:
            validate_collection_price(value)
        except ValueError:
            pass
        else:
            raise AssertionError("Non-integer collection price was accepted")


def test_zero_collection_price_is_free():
    assert validate_collection_price(0) == 0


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
