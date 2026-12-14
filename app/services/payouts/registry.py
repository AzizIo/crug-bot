from collections.abc import Callable
import re

from .config import PayoutConfig, PayoutConfigurationError, get_payout_config
from .disabled import DisabledPayoutProvider
from .providers import PayoutProvider
from .tgsuperstars import TgSuperstarsProvider


ProviderFactory = Callable[[PayoutConfig], PayoutProvider]
_PROVIDER_FACTORIES: dict[str, ProviderFactory] = {"tgsuperstars": TgSuperstarsProvider}


def register_provider(name: str, factory: ProviderFactory) -> None:
    """Register a reviewed concrete adapter from its own provider module."""
    normalized = (name or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,31}", normalized):
        raise PayoutConfigurationError("Invalid payout provider name")
    if normalized in {"none", "disabled"} or normalized in _PROVIDER_FACTORIES:
        raise PayoutConfigurationError("Payout provider name is reserved or already registered")
    _PROVIDER_FACTORIES[normalized] = factory


def manual_payouts_enabled() -> bool:
    """Manual Stars payouts need no provider account or API credentials."""
    try:
        config = get_payout_config()
    except PayoutConfigurationError:
        return False
    return config.mode == "manual" and config.earnings_enabled


def creator_withdrawals_enabled() -> bool:
    """Creators can request a manual payout or a configured automatic one."""
    return manual_payouts_enabled() or payouts_enabled()


def payouts_enabled() -> bool:
    try:
        config = get_payout_config()
    except PayoutConfigurationError:
        # Invalid settings must disable payouts, never crash a bot callback or
        # accidentally fall back to an alternate/manual transfer path.
        return False
    factory = _PROVIDER_FACTORIES.get(config.provider)
    if not (
        config.mode == "tgsuperstars"
        and config.enabled
        and config.earnings_enabled
        and factory is not None
        and config.credentials_configured
    ):
        return False
    try:
        # Constructing the adapter validates the exact endpoint and required
        # settings without making a network request.
        factory(config)
    except PayoutConfigurationError:
        return False
    return True


def get_payout_provider() -> PayoutProvider:
    config = get_payout_config()
    if config.mode != "tgsuperstars" or not config.enabled or not config.earnings_enabled:
        return DisabledPayoutProvider()
    factory = _PROVIDER_FACTORIES.get(config.provider)
    if factory is None:
        raise PayoutConfigurationError(
            f"No reviewed payout adapter is registered for provider {config.provider!r}"
        )
    return factory(config)
