from dataclasses import replace
import hashlib
import hmac
import json

import httpx
import pytest

from app.services.payouts import (
    MAX_CREATOR_PAYOUT_STARS,
    MIN_CREATOR_PAYOUT_STARS,
    PayoutConfigurationError,
    PayoutProviderError,
    creator_earnings_enabled,
    get_payout_config,
    get_payout_provider,
    payouts_enabled,
)
from app.services.payouts.tgsuperstars import (
    TGSUPERSTARS_API_BASE_URL,
    TgSuperstarsProvider,
    normalize_telegram_username,
    validate_stars_quantity,
)


def _clear_tgsuperstars_env(monkeypatch):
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


def _provider_config(monkeypatch):
    _clear_tgsuperstars_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("PAYOUT_PROVIDER", "tgsuperstars")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", TGSUPERSTARS_API_BASE_URL)
    monkeypatch.setenv("PAYOUT_API_KEY", "pk_test_not_real")
    monkeypatch.setenv("PAYOUT_WEBHOOK_SECRET", "test-webhook-secret")
    return get_payout_config()


def test_author_earnings_and_payouts_are_disabled_by_default(monkeypatch):
    _clear_tgsuperstars_env(monkeypatch)

    config = get_payout_config()

    assert config.earnings_enabled is False
    assert config.enabled is False
    assert config.minimum_stars == 200
    assert creator_earnings_enabled() is False
    assert payouts_enabled() is False


def test_legacy_and_custom_minimum_settings_never_lower_the_200_star_floor(monkeypatch):
    _clear_tgsuperstars_env(monkeypatch)

    monkeypatch.setenv("CREATOR_PAYOUT_MIN_STARS", "50")
    assert get_payout_config().minimum_stars == 200

    monkeypatch.setenv("CREATOR_PAYOUT_MIN_STARS", "250")
    assert get_payout_config().minimum_stars == 250


def test_minimum_creator_payout_is_200_stars_and_platform_max_is_50000():
    assert MIN_CREATOR_PAYOUT_STARS == 200
    assert MAX_CREATOR_PAYOUT_STARS == 50_000
    assert validate_stars_quantity(200) == 200
    assert validate_stars_quantity(50_000) == 50_000

    with pytest.raises(ValueError, match="от 200"):
        validate_stars_quantity(199)
    with pytest.raises(ValueError, match="до 50000"):
        validate_stars_quantity(50_001)
    with pytest.raises(ValueError):
        validate_stars_quantity(True)


@pytest.mark.parametrize("value", [0, 50_001, "fifty"])
def test_minimum_stars_environment_is_validated(monkeypatch, value):
    _clear_tgsuperstars_env(monkeypatch)
    monkeypatch.setenv("CREATOR_PAYOUT_MIN_STARS", str(value))

    with pytest.raises(PayoutConfigurationError):
        get_payout_config()


def test_username_validation_normalizes_at_sign():
    assert normalize_telegram_username("@creator_name") == "@creator_name"
    assert normalize_telegram_username("creator_name") == "@creator_name"

    for invalid in ("", "@ab", "https://t.me/creator_name", "@bad-name", "@user name"):
        with pytest.raises(ValueError):
            normalize_telegram_username(invalid)


@pytest.mark.asyncio
async def test_tgsuperstars_creates_stars_order_after_recipient_validation(monkeypatch):
    config = _provider_config(monkeypatch)
    seen = []

    async def handler(request):
        seen.append(request)
        if request.url.path.endswith("/validate/recipient"):
            assert request.method == "POST"
            assert request.headers["Authorization"] == "Bearer pk_test_not_real"
            assert json.loads(request.content) == {
                "type": "stars",
                "username": "@creator_name",
                "quantity": 200,
            }
            return httpx.Response(200, json={"valid": True, "username": "@creator_name"})
        assert request.url.path.endswith("/orders")
        body = json.loads(request.content)
        assert body == {
            "type": "stars",
            "idempotency_key": "creator-withdrawal:withdrawal-42",
            "params": {
                "quantity": 200,
                "recipient": "@creator_name",
            },
        }
        return httpx.Response(
            200,
            json={
                "order_id": "PA-12345",
                "type": "stars",
                "status": "processing",
                "quantity": 200,
                "recipient": "@creator_name",
                "refunded": False,
            },
            headers={"Idempotent-Replay": "true"},
        )

    provider = TgSuperstarsProvider(
        config,
        transport=httpx.MockTransport(handler),
    )
    result = await provider.create_transfer(
        amount_minor=200,
        currency="XTR",
        destination="creator_name",
        idempotency_key="creator-withdrawal:withdrawal-42",
    )

    assert result.provider_transfer_id == "PA-12345"
    assert result.status == "processing"
    assert result.raw_status == "processing"
    assert result.idempotent_replay is True
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_tgsuperstars_refuses_real_network_calls_while_features_are_disabled(monkeypatch):
    provider = TgSuperstarsProvider(_provider_config(monkeypatch))

    with pytest.raises(PayoutProviderError, match="disabled"):
        await provider.create_transfer(
            amount_minor=200,
            currency="XTR",
            destination="@creator_name",
            idempotency_key="withdrawal-live-disabled",
        )


@pytest.mark.asyncio
async def test_direct_tgsuperstars_adapter_cannot_send_in_manual_mode(monkeypatch):
    config = _provider_config(monkeypatch)
    manual_config = replace(
        config,
        mode="manual",
        enabled=True,
        earnings_enabled=True,
    )
    provider = TgSuperstarsProvider(manual_config)

    with pytest.raises(PayoutProviderError, match="disabled"):
        await provider.create_transfer(
            amount_minor=200,
            currency="XTR",
            destination="@creator_name",
            idempotency_key="manual-mode-must-not-call-api",
        )


@pytest.mark.asyncio
async def test_tgsuperstars_rejects_less_than_minimum_before_any_http_call(monkeypatch):
    config = _provider_config(monkeypatch)
    calls = []

    async def handler(_request):
        calls.append(True)
        return httpx.Response(200, json={})

    provider = TgSuperstarsProvider(config, transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="от 200"):
        await provider.create_transfer(
            amount_minor=199,
            currency="XTR",
            destination="@creator_name",
            idempotency_key="withdrawal-199",
        )
    assert calls == []


@pytest.mark.asyncio
async def test_tgsuperstars_rejects_non_stars_currency_and_invalid_destination(monkeypatch):
    provider = TgSuperstarsProvider(
        _provider_config(monkeypatch),
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
    )
    with pytest.raises(ValueError, match="XTR"):
        await provider.create_transfer(
            amount_minor=200,
            currency="USD",
            destination="@creator_name",
            idempotency_key="withdrawal-200",
        )
    with pytest.raises(ValueError, match="username"):
        await provider.create_transfer(
            amount_minor=200,
            currency="XTR",
            destination="https://t.me/creator_name",
            idempotency_key="withdrawal-200",
        )


@pytest.mark.asyncio
async def test_tgsuperstars_does_not_create_order_when_recipient_validation_fails(monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request.url.path)
        return httpx.Response(
            400,
            json={"detail": {"code": "recipient_not_found", "detail": "Recipient not found"}},
        )

    provider = TgSuperstarsProvider(
        _provider_config(monkeypatch),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(PayoutProviderError) as error:
        await provider.create_transfer(
            amount_minor=200,
            currency="XTR",
            destination="@creator_name",
            idempotency_key="withdrawal-bad-recipient",
        )

    assert error.value.code == "recipient_not_found"
    assert error.value.retryable is False
    assert len(calls) == 1
    assert calls[0].endswith("/validate/recipient")


@pytest.mark.asyncio
async def test_tgsuperstars_marks_rate_limit_as_retryable(monkeypatch):
    async def handler(request):
        if request.url.path.endswith("/validate/recipient"):
            return httpx.Response(200, json={"valid": True})
        return httpx.Response(429, json={"detail": {"code": "rate_limited"}})

    provider = TgSuperstarsProvider(
        _provider_config(monkeypatch),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(PayoutProviderError) as error:
        await provider.create_transfer(
            amount_minor=200,
            currency="XTR",
            destination="@creator_name",
            idempotency_key="withdrawal-rate-limit",
        )

    assert error.value.code == "rate_limited"
    assert error.value.retryable is True


@pytest.mark.parametrize(
    ("payload", "expected_status"),
    [
        ({"order_id": "PA-1", "status": "completed", "refunded": False}, "paid"),
        ({"order_id": "PA-2", "status": "processing", "refunded": False}, "processing"),
        ({"order_id": "PA-3", "status": "partial", "refunded": False}, "manual_review"),
        ({"order_id": "PA-4", "status": "failed", "refunded": True}, "refunded"),
        ({"order_id": "PA-5", "status": "canceled", "refunded": True}, "refunded"),
        ({"order_id": "PA-6", "status": "failed", "refunded": False}, "manual_review"),
    ],
)
def test_provider_order_status_never_marks_unconfirmed_order_paid(payload, expected_status, monkeypatch):
    from app.services.payouts.tgsuperstars import _map_order_result

    result = _map_order_result(payload)

    assert result.status == expected_status
    if payload["status"] in {"failed", "canceled"} and payload["refunded"] is False:
        assert result.status != "paid"


def test_provider_rejects_unknown_order_status(monkeypatch):
    from app.services.payouts.tgsuperstars import _map_order_result

    with pytest.raises(PayoutProviderError, match="unknown"):
        _map_order_result({"order_id": "PA-9", "status": "mystery"})


def test_tgsuperstars_webhook_verifies_v1_and_v2_signatures_and_replay_window(monkeypatch):
    import app.services.payouts.tgsuperstars as module

    config = _provider_config(monkeypatch)
    provider = TgSuperstarsProvider(config)
    now = 1_800_000_000
    monkeypatch.setattr(module.time, "time", lambda: now)
    payload = json.dumps(
        {"event": "order.completed", "order_id": "PA-12345", "data": {"status": "completed"}},
        separators=(",", ":"),
    ).encode()
    timestamp = str(now)
    key = config.webhook_secret.encode()
    headers = {
        "X-Signature": hmac.new(key, payload, hashlib.sha256).hexdigest(),
        "X-Signature-V2": hmac.new(
            key,
            timestamp.encode() + b"." + payload,
            hashlib.sha256,
        ).hexdigest(),
        "X-Timestamp": timestamp,
        "X-Signature-Version": "2",
        "X-Webhook-Event": "order.completed",
        "X-Webhook-Id": "a1" * 12,
    }

    assert provider.verify_webhook(payload=payload, headers=headers) is True
    assert provider.verify_webhook(payload=payload + b" ", headers=headers) is False

    stale_headers = dict(headers)
    stale_headers["X-Timestamp"] = str(now - 301)
    assert provider.verify_webhook(payload=payload, headers=stale_headers) is False

    bad_event = dict(headers)
    bad_event["X-Webhook-Event"] = "order.refunded"
    assert provider.verify_webhook(payload=payload, headers=bad_event) is False


def test_provider_adapter_cannot_be_activated_by_environment_alone(monkeypatch):
    _clear_tgsuperstars_env(monkeypatch)
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "false")
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "tgsuperstars")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", TGSUPERSTARS_API_BASE_URL)
    monkeypatch.setenv("PAYOUT_API_KEY", "pk_test_not_real")
    monkeypatch.setenv("PAYOUT_WEBHOOK_SECRET", "test-webhook-secret")

    config = get_payout_config()

    from app.services.payouts import DisabledPayoutProvider

    assert config.earnings_enabled is False
    assert payouts_enabled() is False
    assert isinstance(get_payout_provider(), DisabledPayoutProvider)
    assert creator_earnings_enabled() is False


def test_provider_requires_canonical_https_endpoint(monkeypatch):
    config = _provider_config(monkeypatch)
    with pytest.raises(PayoutConfigurationError, match="official TgSuperstars"):
        TgSuperstarsProvider(
            replace(config, api_base_url="https://attacker.example/api/partner/v1")
        )


def test_tgsuperstars_provider_can_poll_without_webhook_secret(monkeypatch):
    config = _provider_config(monkeypatch)
    monkeypatch.delenv("PAYOUT_WEBHOOK_SECRET", raising=False)
    config = get_payout_config()
    provider = TgSuperstarsProvider(
        config,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"ok": True})
        ),
    )
    assert provider.verify_webhook(payload=b"{}", headers={}) is False


def test_tgsuperstars_is_registered_when_both_switches_and_api_key_are_set(monkeypatch):
    _clear_tgsuperstars_env(monkeypatch)
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_PAYOUT_MODE", "tgsuperstars")
    monkeypatch.setenv("CREATOR_PAYOUTS_ENABLED", "true")
    monkeypatch.setenv("PAYOUT_PROVIDER", "tgsuperstars")
    monkeypatch.setenv("PAYOUT_API_BASE_URL", TGSUPERSTARS_API_BASE_URL)
    monkeypatch.setenv("PAYOUT_API_KEY", "pk_test_not_real")
    assert payouts_enabled() is True
