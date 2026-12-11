from dataclasses import dataclass
from typing import Protocol


class PayoutProviderError(RuntimeError):
    """Base error for payout provider failures."""


@dataclass(frozen=True, slots=True)
class PayoutResult:
    provider_transfer_id: str
    status: str
    raw_status: str | None = None


class PayoutProvider(Protocol):
    """Contract for a future external payout provider adapter.

    Implementations must make create_transfer idempotent on idempotency_key,
    verify webhook signatures before parsing events, and never trust client
    supplied payout status or amount.
    """

    async def create_transfer(
        self,
        *,
        amount_minor: int,
        currency: str,
        destination: str,
        idempotency_key: str,
    ) -> PayoutResult: ...

    def verify_webhook(self, *, payload: bytes, signature: str) -> bool: ...
