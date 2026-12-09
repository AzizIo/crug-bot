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
