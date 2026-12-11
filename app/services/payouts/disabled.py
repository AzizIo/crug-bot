from .providers import PayoutProviderError


class DisabledPayoutProvider:
    """Fail-closed provider used until a reviewed provider adapter is installed."""

    async def create_transfer(self, **_kwargs):
        raise PayoutProviderError("Creator payouts are disabled")

    def verify_webhook(self, *, payload: bytes, signature: str) -> bool:
        del payload, signature
        return False
