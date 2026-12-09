import pytest

from app.features import monetization_disabled_message, monetization_enabled


def test_monetization_defaults_to_previous_behavior_when_flag_is_missing(monkeypatch):
    monkeypatch.delenv("MONETIZATION_ENABLED", raising=False)

    assert monetization_enabled() is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off", ""])
def test_monetization_can_be_disabled(monkeypatch, value):
    monkeypatch.setenv("MONETIZATION_ENABLED", value)

    assert monetization_enabled() is False


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", " TRUE "])
def test_monetization_can_be_enabled_explicitly(monkeypatch, value):
    monkeypatch.setenv("MONETIZATION_ENABLED", value)

    assert monetization_enabled() is True


def test_disabled_message_explains_available_features():
    message = monetization_disabled_message()

    assert "временно отключены" in message
    assert "просмотр и публикация кружков" in message



@pytest.mark.asyncio
async def test_feed_views_are_free_when_monetization_is_disabled(monkeypatch):
    from types import SimpleNamespace

    from app.services.economy import charge_feed_view

    monkeypatch.setenv("MONETIZATION_ENABLED", "false")
    user = SimpleNamespace(balance=42)

    assert await charge_feed_view(None, user, 123) == (0, 42)


@pytest.mark.asyncio
async def test_daily_rewards_are_rejected_when_monetization_is_disabled(monkeypatch):
    from app.services.economy import daily_reward

    monkeypatch.setenv("MONETIZATION_ENABLED", "false")

    with pytest.raises(ValueError, match="временно отключены"):
        await daily_reward(None, None)


@pytest.mark.asyncio
async def test_creator_earnings_are_rejected_when_monetization_is_disabled(monkeypatch):
    from app.services.economy import credit_withdrawable_balance

    monkeypatch.setenv("MONETIZATION_ENABLED", "false")

    with pytest.raises(ValueError, match="Начисление заработка временно отключено"):
        await credit_withdrawable_balance(None, None, 5, "reward", "test", "test-key")
