import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services.payouts import (
    DisabledPayoutProvider,
    PayoutConfigurationError,
    PayoutProviderError,
    get_payout_config,
    get_payout_provider,
    payouts_enabled,
    manual_payouts_enabled,
    creator_withdrawals_enabled,
)
from app.services.withdrawals import create_withdrawal_request


def _clear_payout_env(monkeypatch):
    for key in (
        "CREATOR_EARNINGS_ENABLED",
        "CREATOR_PAYOUTS_ENABLED",
        "CREATOR_PAYOUT_MODE",
        "CREATOR_PAYOUT_MIN_STARS",
        "PAYOUT_PROVIDER",
        "PAYOUT_API_BASE_URL",
        "PAYOUT_API_KEY",
        "PAYOUT_WEBHOOK_SECRET",
        "PAYOUT_HTTP_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(key, raising=False)


def test_payouts_are_disabled_by_default(monkeypatch):
    _clear_payout_env(monkeypatch)

    config = get_payout_config()

    assert config.enabled is False
    assert config.provider == "disabled"
    assert config.credentials_configured is False


def test_unknown_provider_cannot_enable_payouts_even_with_credentials(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "future-provider")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", "https://payments.example/v1")
    monkeypatch.setenv("PAYOUT_API_KEY", "test-api-key")
    monkeypatch.setenv("PAYOUT_WEBHOOK_SECRET", "test-webhook-secret")

    config = get_payout_config()
    assert config.credentials_configured is True
    assert payouts_enabled() is False


def test_manual_stars_payouts_are_available_without_api_credentials(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "manual")
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "false")

    assert manual_payouts_enabled() is True
    assert creator_withdrawals_enabled() is True
    assert payouts_enabled() is False
    assert isinstance(get_payout_provider(), DisabledPayoutProvider)


def test_manual_mode_ignores_dormant_api_timeout(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "manual")
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_HTTP_TIMEOUT_SECONDS", "not-configured-yet")

    assert manual_payouts_enabled() is True
    assert creator_withdrawals_enabled() is True


def test_manual_mode_ignores_dormant_provider_url_and_secrets(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "manual")
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "false")
    monkeypatch.setenv("PAYOUT_PROVIDER", "tgsuperstars")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", "http://legacy-invalid.example")
    monkeypatch.setenv("PAYOUT_API_KEY", "old-key")

    assert manual_payouts_enabled() is True
    assert creator_withdrawals_enabled() is True
    assert payouts_enabled() is False


def test_manual_mode_ignores_saved_api_credentials_and_never_activates_api(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "manual")
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "tgsuperstars")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", "https://pay.tgsuperstars.com/api/partner/v1")
    monkeypatch.setenv("PAYOUT_API_KEY", "not-a-real-key")

    assert manual_payouts_enabled() is True
    assert payouts_enabled() is False
    assert isinstance(get_payout_provider(), DisabledPayoutProvider)


def test_unknown_payout_mode_fails_closed(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "automatic-maybe")

    with pytest.raises(PayoutConfigurationError, match="CREATOR_PAYOUT_MODE"):
        get_payout_config()


def test_invalid_payout_boolean_fails_closed(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "sometimes")

    with pytest.raises(PayoutConfigurationError, match="must be a boolean"):
        get_payout_config()


def test_disabled_mode_returns_noop_provider(monkeypatch):
    _clear_payout_env(monkeypatch)

    assert isinstance(get_payout_provider(), DisabledPayoutProvider)


def test_unregistered_provider_cannot_be_instantiated(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "future-provider")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", "https://payments.example/v1")
    monkeypatch.setenv("PAYOUT_API_KEY", "test-api-key")
    monkeypatch.setenv("PAYOUT_WEBHOOK_SECRET", "test-webhook-secret")

    with pytest.raises(PayoutConfigurationError, match="No reviewed payout adapter"):
        get_payout_provider()


def test_enabled_payouts_fail_closed_without_provider_credentials(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "future-provider")

    with pytest.raises(PayoutConfigurationError, match="require"):
        get_payout_config()


def test_payout_provider_requires_https_and_no_embedded_credentials(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", "http://payments.example")
    with pytest.raises(PayoutConfigurationError, match="HTTPS"):
        get_payout_config()

    monkeypatch.setenv("PAYOUT_API_BASE_URL", "https://user:password@payments.example")
    with pytest.raises(PayoutConfigurationError, match="HTTPS"):
        get_payout_config()


def test_enabled_payout_config_requires_all_secrets_and_bounded_timeout(monkeypatch):
    _clear_payout_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "future-provider")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", "https://payments.example/v1")
    monkeypatch.setenv("PAYOUT_API_KEY", "test-api-key")
    monkeypatch.setenv("PAYOUT_WEBHOOK_SECRET", "test-webhook-secret")
    monkeypatch.setenv("PAYOUT_HTTP_TIMEOUT_SECONDS", "61")

    with pytest.raises(PayoutConfigurationError, match="between 1 and 60"):
        get_payout_config()

    monkeypatch.setenv("PAYOUT_HTTP_TIMEOUT_SECONDS", "15")
    config = get_payout_config()
    assert config.enabled is True
    assert config.credentials_configured is True
    assert payouts_enabled() is False  # credentials alone do not enable an unimplemented adapter
    assert config.timeout_seconds == 15


@pytest.mark.asyncio
async def test_disabled_provider_never_sends_or_accepts_webhooks():
    provider = DisabledPayoutProvider()

    with pytest.raises(PayoutProviderError, match="disabled"):
        await provider.create_transfer(
            amount_minor=100,
            currency="USD",
            destination="recipient",
            idempotency_key="creator-withdrawal:1",
        )

    assert provider.verify_webhook(payload=b"{}", headers={}) is False


@pytest.mark.asyncio
async def test_withdrawal_request_cannot_be_created_while_payouts_are_disabled(monkeypatch):
    _clear_payout_env(monkeypatch)
    session = SimpleNamespace(scalar=AsyncMock())

    with pytest.raises(ValueError, match="временно отключены"):
        await create_withdrawal_request(
            session,
            SimpleNamespace(id=1),
            100,
            "ton",
            "EQ-wallet-address",
        )

    session.scalar.assert_not_awaited()


@pytest.mark.asyncio
async def test_creator_withdrawal_entry_point_is_closed_while_disabled(monkeypatch):
    _clear_payout_env(monkeypatch)
    from app.handlers import withdrawals

    state = SimpleNamespace(clear=AsyncMock())
    callback = SimpleNamespace(
        answer=AsyncMock(),
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()),
    )
    redirect = AsyncMock()
    monkeypatch.setattr(withdrawals, "_redirect_legacy_withdrawal_to_stars", redirect)

    await withdrawals.start_withdrawal(callback, state)

    state.clear.assert_awaited_once()
    callback.answer.assert_awaited_once_with("Открываю новый баланс автора в Stars.")
    redirect.assert_awaited_once_with(callback.message, telegram_id=callback.from_user.id)
    callback.message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_manual_completion_is_blocked_while_provider_is_unavailable(monkeypatch):
    _clear_payout_env(monkeypatch)
    from app.services.withdrawals import complete_withdrawal

    session = SimpleNamespace(scalar=AsyncMock())
    with pytest.raises(ValueError, match="временно отключены"):
        await complete_withdrawal(
            session,
            1,
            SimpleNamespace(id=99),
        )
    session.scalar.assert_not_awaited()


def test_admin_cannot_mark_old_request_paid_while_payouts_are_disabled(monkeypatch):
    _clear_payout_env(monkeypatch)
    from app.handlers.withdrawals import _request_keyboard

    keyboard = _request_keyboard(123)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "admin:withdrawal:paid-confirm:123" not in callbacks
    assert "admin:withdrawal:reject:123" in callbacks
