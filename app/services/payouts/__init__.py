"""Safe, disabled-by-default creator payout integration boundary.

A concrete provider adapter must implement the protocol in providers.py. No
network client is created and no money is moved by this package.
"""
from .config import (
    MAX_CREATOR_PAYOUT_STARS,
    MIN_CREATOR_PAYOUT_STARS,
    PayoutConfig,
    PayoutConfigurationError,
    creator_earnings_enabled,
    get_payout_config,
    get_minimum_creator_payout_stars,
)
from .registry import (
    creator_withdrawals_enabled,
    get_payout_provider,
    manual_payouts_enabled,
    payouts_enabled,
    register_provider,
)
from .providers import PayoutProvider, PayoutResult, PayoutProviderError
from .disabled import DisabledPayoutProvider

__all__ = [
    "PayoutConfig",
    "MIN_CREATOR_PAYOUT_STARS",
    "MAX_CREATOR_PAYOUT_STARS",
    "creator_earnings_enabled",
    "PayoutConfigurationError",
    "PayoutProvider",
    "PayoutProviderError",
    "PayoutResult",
    "DisabledPayoutProvider",
    "get_payout_config",
    "get_minimum_creator_payout_stars",
    "get_payout_provider",
    "payouts_enabled",
    "manual_payouts_enabled",
    "creator_withdrawals_enabled",
    "register_provider",
]
