from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol


class PayoutProviderError(RuntimeError):
    """Base error for payout provider failures."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class PayoutResult:
    provider_transfer_id: str
    status: str
    raw_status: str | None = None
    idempotent_replay: bool = False


class PayoutProvider(Protocol):
    """Contract for an external creator payout provider adapter.

    An adapter must create transfers idempotently and authenticate the exact
    raw webhook body before parsing events. Status changes must be reconciled
    against a verified provider response or signed webhook.
    """

    async def create_transfer(
        self,
        *,
        amount_minor: int,
        currency: str,
        destination: str,
        idempotency_key: str,
        skip_recipient_validation: bool = False,
    ) -> PayoutResult: ...

    async def get_transfer(self, provider_transfer_id: str) -> PayoutResult: ...

    def verify_webhook(
        self,
        *,
        payload: bytes,
        headers: Mapping[str, str],
    ) -> bool: ...
