from dataclasses import dataclass
import os
from urllib.parse import urlparse


class PayoutConfigurationError(ValueError):
    """Raised when payout integration settings are unsafe or incomplete."""


def _read_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off", ""}:
        return False
    raise PayoutConfigurationError(f"{name} must be a boolean")


@dataclass(frozen=True, slots=True)
class PayoutConfig:
    enabled: bool
    provider: str
    api_base_url: str | None
    api_key: str | None
    webhook_secret: str | None
    timeout_seconds: int

    @property
    def credentials_configured(self) -> bool:
        return bool(
            self.provider not in {"", "none", "disabled"}
            and self.api_base_url
            and self.api_key
            and self.webhook_secret
        )


def get_payout_config() -> PayoutConfig:
    enabled = _read_bool("CREATOR_PAYOUTS_ENABLED", False)
    provider = (os.getenv("PAYOUT_PROVIDER") or "disabled").strip().lower()
    base_url = (os.getenv("PAYOUT_API_BASE_URL") or "").strip() or None
    api_key = (os.getenv("PAYOUT_API_KEY") or "").strip() or None
    webhook_secret = (os.getenv("PAYOUT_WEBHOOK_SECRET") or "").strip() or None
    try:
        timeout = int(os.getenv("PAYOUT_HTTP_TIMEOUT_SECONDS", "15"))
    except ValueError as exc:
        raise PayoutConfigurationError(
            "PAYOUT_HTTP_TIMEOUT_SECONDS must be an integer"
        ) from exc
    if not 1 <= timeout <= 60:
        raise PayoutConfigurationError(
            "PAYOUT_HTTP_TIMEOUT_SECONDS must be between 1 and 60"
        )
    if base_url:
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise PayoutConfigurationError(
                "PAYOUT_API_BASE_URL must be an HTTPS URL without embedded credentials"
            )
    if enabled and provider in {"", "none", "disabled"}:
        raise PayoutConfigurationError(
            "CREATOR_PAYOUTS_ENABLED cannot be true while PAYOUT_PROVIDER is disabled"
        )
    if enabled and not all((base_url, api_key, webhook_secret)):
        raise PayoutConfigurationError(
            "Enabled payouts require PAYOUT_API_BASE_URL, PAYOUT_API_KEY and PAYOUT_WEBHOOK_SECRET"
        )
    return PayoutConfig(
        enabled=enabled,
        provider=provider,
        api_base_url=base_url,
        api_key=api_key,
        webhook_secret=webhook_secret,
        timeout_seconds=timeout,
    )


# No concrete provider has passed review yet. Add its factory here only after
# sandbox, webhook-signature and reconciliation tests are in place.
_IMPLEMENTED_PROVIDER_NAMES: frozenset[str] = frozenset()


def payouts_enabled() -> bool:
    try:
        config = get_payout_config()
    except PayoutConfigurationError:
        # Invalid settings must disable payouts, never crash a bot callback or
        # accidentally fall back to an alternate/manual transfer path.
        return False
    return config.enabled and config.provider in _IMPLEMENTED_PROVIDER_NAMES
