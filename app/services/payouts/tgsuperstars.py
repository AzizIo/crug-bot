"""TgSuperstars Telegram Stars delivery adapter.

Live delivery remains fail-closed unless both creator earnings and payout
switches are enabled and valid provider credentials are configured.
Order status is reconciled by polling the provider API.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx

from .config import (
    MAX_CREATOR_PAYOUT_STARS,
    MIN_CREATOR_PAYOUT_STARS,
    PayoutConfig,
    PayoutConfigurationError,
)
from .providers import PayoutProviderError, PayoutResult


TGSUPERSTARS_API_BASE_URL = "https://pay.tgsuperstars.com/api/partner/v1"
TGSUPERSTARS_CURRENCY = "XTR"
_VALID_ORDER_STATUSES = {"processing", "completed", "partial", "canceled", "failed"}
_VALID_WEBHOOK_EVENTS = {"order.completed", "order.failed", "order.refunded"}
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_WEBHOOK_ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")


def validate_stars_quantity(quantity: int, minimum_stars: int = MIN_CREATOR_PAYOUT_STARS) -> int:
    """Validate a Stars quantity against the configured and provider limits."""
    if not isinstance(quantity, int) or isinstance(quantity, bool):
        raise ValueError("Количество Stars должно быть целым числом")
    if not MIN_CREATOR_PAYOUT_STARS <= minimum_stars <= MAX_CREATOR_PAYOUT_STARS:
        raise ValueError("Некорректный минимальный порог вывода Stars")
    if not minimum_stars <= quantity <= MAX_CREATOR_PAYOUT_STARS:
        raise ValueError(
            f"Вывод доступен от {minimum_stars} до {MAX_CREATOR_PAYOUT_STARS} Stars"
        )
    return quantity


def normalize_telegram_username(value: str) -> str:
    username = (value or "").strip()
    if username.startswith("@"):
        username = username[1:]
    if not _USERNAME_RE.fullmatch(username):
        raise ValueError("Для вывода Stars нужен корректный Telegram username автора")
    return f"@{username}"


def _provider_error_code(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    detail = payload.get("detail")
    if isinstance(detail, dict):
        code = detail.get("code")
    else:
        code = payload.get("code")
    return code if isinstance(code, str) and code else None


def _map_order_result(payload: Any, *, idempotent_replay: bool = False) -> PayoutResult:
    if not isinstance(payload, dict):
        raise PayoutProviderError(
            "TgSuperstars returned an invalid order response",
            code="invalid_response",
        )
    order_id = payload.get("order_id")
    raw_status = payload.get("status")
    if not isinstance(order_id, str) or not order_id or len(order_id) > 128:
        raise PayoutProviderError(
            "TgSuperstars response did not contain a valid order_id",
            code="invalid_response",
        )
    if raw_status not in _VALID_ORDER_STATUSES:
        raise PayoutProviderError(
            "TgSuperstars returned an unknown order status",
            code="unknown_status",
        )

    if raw_status == "completed":
        status = "paid"
    elif raw_status == "processing":
        status = "processing"
    elif raw_status == "partial":
        # The provider documents the status but not a guaranteed final
        # delivered quantity. Hold the full reservation for operator review.
        status = "manual_review"
    elif raw_status in {"failed", "canceled"}:
        # The provider documents a manual-review state where status is failed
        # but refunded=false. Never release a creator's reserved amount then.
        status = (
            "refunded"
            if payload.get("refunded") is True
            else "manual_review"
        )
    else:  # defensive; raw_status is already allow-listed
        raise PayoutProviderError(
            "TgSuperstars returned an unsupported order status",
            code="unknown_status",
        )

    return PayoutResult(
        provider_transfer_id=order_id,
        status=status,
        raw_status=raw_status,
        idempotent_replay=idempotent_replay,
    )


class TgSuperstarsProvider:
    """Create Telegram Stars orders through the TgSuperstars Partner API.

    amount_minor is interpreted as a count of Stars (not cents or CC) and
    currency must be XTR. The provider's USD partner price is charged to
    the partner's prepaid account by TgSuperstars.
    """

    def __init__(
        self,
        config: PayoutConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if config.provider != "tgsuperstars":
            raise PayoutConfigurationError("PAYOUT_PROVIDER must be 'tgsuperstars'")
        if not config.api_base_url or config.api_base_url.rstrip("/") != TGSUPERSTARS_API_BASE_URL:
            raise PayoutConfigurationError(
                "PAYOUT_API_BASE_URL must be the official TgSuperstars Partner API URL"
            )
        if not config.api_key:
            raise PayoutConfigurationError("TgSuperstars API key is not configured")
        self._config = config
        self._transport = transport

    def _ensure_live_calls_allowed(self) -> None:
        # A supplied mock transport is only used by deterministic tests. Real
        # network calls require both explicit feature switches to be enabled.
        if self._transport is None and not (
            self._config.mode == "tgsuperstars"
            and self._config.enabled
            and self._config.earnings_enabled
        ):
            raise PayoutProviderError(
                "Creator earnings and payouts are disabled",
                code="payouts_disabled",
            )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._config.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            response = await client.request(
                method,
                f"{TGSUPERSTARS_API_BASE_URL}/{path.lstrip('/')}",
                headers=self._headers(),
                json=json_body,
            )
        except httpx.TimeoutException as exc:
            raise PayoutProviderError(
                "TgSuperstars request timed out; reconcile or retry with the same idempotency key",
                code="timeout",
                retryable=True,
            ) from exc
        except httpx.RequestError as exc:
            raise PayoutProviderError(
                "TgSuperstars connection failed; reconcile or retry with the same idempotency key",
                code="network_error",
                retryable=True,
            ) from exc

        if not 200 <= response.status_code < 300:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            code = _provider_error_code(payload)
            retryable = (
                response.status_code in {429, 502, 503, 504}
                or code in {"order_in_progress", "ledger_unavailable", "upstream_unavailable"}
            )
            # Never include response body, request headers, or API secrets.
            raise PayoutProviderError(
                f"TgSuperstars API returned HTTP {response.status_code}"
                + (f" ({code})" if code else ""),
                code=code or f"http_{response.status_code}",
                retryable=retryable,
            )
        return response

    async def create_transfer(
        self,
        *,
        amount_minor: int,
        currency: str,
        destination: str,
        idempotency_key: str,
        skip_recipient_validation: bool = False,
    ) -> PayoutResult:
        self._ensure_live_calls_allowed()
        if currency != TGSUPERSTARS_CURRENCY:
            raise ValueError("TgSuperstars payouts must use XTR (Telegram Stars)")
        quantity = validate_stars_quantity(
            amount_minor,
            minimum_stars=self._config.minimum_stars,
        )
        username = normalize_telegram_username(destination)
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_RE.fullmatch(idempotency_key):
            raise ValueError("Некорректный ключ идемпотентности выплаты")

        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            # Validate the destination before the first order attempt. On
            # a retry after a timeout, skip this separate read-only request:
            # the same idempotency key must be replayed at POST /orders first,
            # because the provider may already have accepted the original order.
            if not skip_recipient_validation:
                await self._request(
                    client,
                    "POST",
                    "validate/recipient",
                    json_body={
                        "type": "stars",
                        "username": username,
                        "quantity": quantity,
                    },
                )
            response = await self._request(
                client,
                "POST",
                "orders",
                json_body={
                    "type": "stars",
                    "idempotency_key": idempotency_key,
                    "params": {
                        "quantity": quantity,
                        "recipient": username,
                    },
                },
            )
            try:
                payload = response.json()
            except ValueError as exc:
                raise PayoutProviderError(
                    "TgSuperstars returned a non-JSON order response",
                    code="invalid_response",
                ) from exc

            return _map_order_result(
                payload,
                idempotent_replay=response.headers.get("Idempotent-Replay", "").lower() == "true",
            )

    async def get_transfer(self, provider_transfer_id: str) -> PayoutResult:
        """Fetch current order state for future reconciliation workers."""
        self._ensure_live_calls_allowed()
        if not isinstance(provider_transfer_id, str) or not provider_transfer_id or len(provider_transfer_id) > 128:
            raise ValueError("Некорректный идентификатор заказа TgSuperstars")
        async with httpx.AsyncClient(
            timeout=self._config.timeout_seconds,
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            response = await self._request(
                client,
                "GET",
                f"orders/{quote(provider_transfer_id, safe='')}",
            )
            try:
                payload = response.json()
            except ValueError as exc:
                raise PayoutProviderError(
                    "TgSuperstars returned a non-JSON order response",
                    code="invalid_response",
                ) from exc
            return _map_order_result(payload)

    def verify_webhook(
        self,
        *,
        payload: bytes,
        headers: Mapping[str, str],
    ) -> bool:
        """Verify both HMAC signatures and the five-minute timestamp window.

        This authenticates a delivery but does not deduplicate X-Webhook-Id.
        A future webhook endpoint must persist a unique event/delivery ID before
        applying any withdrawal status transition.
        """
        secret = self._config.webhook_secret
        if not secret:
            return False
        normalized = {str(key).lower(): str(value) for key, value in headers.items()}
        signature = normalized.get("x-signature", "")
        signature_v2 = normalized.get("x-signature-v2", "")
        timestamp = normalized.get("x-timestamp", "")
        signature_version = normalized.get("x-signature-version", "")
        event = normalized.get("x-webhook-event", "")
        webhook_id = normalized.get("x-webhook-id", "")

        if signature_version != "2" or event not in _VALID_WEBHOOK_EVENTS:
            return False
        if not _WEBHOOK_ID_RE.fullmatch(webhook_id):
            return False
        if not re.fullmatch(r"\d{10,12}", timestamp):
            return False
        if not re.fullmatch(r"[0-9a-fA-F]{64}", signature):
            return False
        if not re.fullmatch(r"[0-9a-fA-F]{64}", signature_v2):
            return False
        timestamp_value = int(timestamp)
        if abs(time.time() - timestamp_value) >= 300:
            return False

        key = secret.encode("utf-8")
        expected_v1 = hmac.new(key, payload, hashlib.sha256).hexdigest()
        expected_v2 = hmac.new(
            key,
            timestamp.encode("ascii") + b"." + payload,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_v1, signature.lower()):
            return False
        if not hmac.compare_digest(expected_v2, signature_v2.lower()):
            return False

        try:
            body = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        return isinstance(body, dict) and body.get("event") == event
