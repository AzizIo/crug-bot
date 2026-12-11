"""Safe, disabled-by-default creator payout integration boundary.

A concrete provider adapter must implement the protocol in providers.py. No
network client is created and no money is moved by this package.
"""
from .config import PayoutConfig, PayoutConfigurationError, get_payout_config, payouts_enabled
from .providers import PayoutProvider, PayoutResult, PayoutProviderError
from .disabled import DisabledPayoutProvider

__all__ = [
    "PayoutConfig",
    "PayoutConfigurationError",
    "PayoutProvider",
    "PayoutProviderError",
    "PayoutResult",
    "DisabledPayoutProvider",
    "get_payout_config",
    "payouts_enabled",
]
