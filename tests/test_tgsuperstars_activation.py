from decimal import Decimal

import pytest

from scripts.activate_tgsuperstars import (
    ActivationError,
    minimum_payout_stars,
    minimum_star_unit_price,
    update_env_text,
)


def test_minimum_payout_stars_never_drops_below_200():
    assert minimum_payout_stars("") == 200
    assert minimum_payout_stars("CREATOR_PAYOUT_MIN_STARS=50\n") == 200
    assert minimum_payout_stars("CREATOR_PAYOUT_MIN_STARS=350\n") == 350


@pytest.mark.parametrize("value", ["not-a-number", "0", "50001"])
def test_minimum_payout_stars_rejects_invalid_values(value):
    with pytest.raises(ActivationError):
        minimum_payout_stars(f"CREATOR_PAYOUT_MIN_STARS={value}\n")


def test_minimum_star_unit_price_accepts_documented_price_per_star():
    assert minimum_star_unit_price(
        {"stars": {"price_per_star": "0.000700", "price_per_1000": "0.70"}}
    ) == Decimal("0.000700")


def test_minimum_star_unit_price_supports_price_per_1000_fallback():
    assert minimum_star_unit_price(
        {"stars": {"price_per_1000": "0.70"}}
    ) == Decimal("0.00070")


def test_minimum_star_unit_price_fails_closed_when_price_is_unavailable():
    with pytest.raises(ActivationError):
        minimum_star_unit_price({"stars": {"unavailable": True}})
    with pytest.raises(ActivationError):
        minimum_star_unit_price({"stars": {"price_per_star": "0"}})


def test_update_env_text_preserves_unrelated_values_and_replaces_duplicates():
    existing = (
        "BOT_TOKEN=keep-me\n"
        "CREATOR_PAYOUT_MODE=manual\n"
        "PAYOUT_API_KEY=old-key\n"
        "PAYOUT_API_KEY=stale-key\n"
        "# keep this comment\n"
    )
    updated = update_env_text(
        existing,
        {
            "CREATOR_PAYOUT_MODE": "tgsuperstars",
            "PAYOUT_API_KEY": "pk_live_example123456",
            "CREATOR_PAYOUTS_ENABLED": "true",
        },
    )

    assert "BOT_TOKEN=keep-me" in updated
    assert "# keep this comment" in updated
    assert updated.count("PAYOUT_API_KEY=") == 1
    assert "PAYOUT_API_KEY=pk_live_example123456" in updated
    assert "CREATOR_PAYOUT_MODE=tgsuperstars" in updated
    assert "CREATOR_PAYOUTS_ENABLED=true" in updated
