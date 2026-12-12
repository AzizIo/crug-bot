from collections.abc import Mapping

from .providers import PayoutProviderError


class DisabledPayoutProvider:
    """Fail-closed provider used until payouts are explicitly enabled."""

    async def create_transfer(self, **_kwargs):
        raise PayoutProviderError("Creator payouts are disabled")

    async def get_transfer(self, provider_transfer_id: str):
        del provider_transfer_id
        raise PayoutProviderError("Creator payouts are disabled")

    def verify_webhook(
        self,
        *,
        payload: bytes,
        headers: Mapping[str, str],
    ) -> bool:
        del payload, headers
        return False
