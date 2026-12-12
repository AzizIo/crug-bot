# Creator payouts via TgSuperstars Partner

The current 40/60 earnings ledger, reserve-and-settle payout workflow, provider
adapter and deployment checklist are documented in
[creator-revenue-stars.md](creator-revenue-stars.md).

The selected channel delivers Telegram Stars to the approved creator's own
Telegram username. It does not pay bank accounts or crypto wallets. TgSuperstars
is a wholesale supplier: the operator must fund its prepaid partner balance
before API orders can complete. That partner balance is spend-only, not
withdrawable.

The implementation:
- validates the creator's username before creating an order;
- accepts withdrawals from 50 to 50,000 Stars;
- reserves only matured Stars-backed earnings from paid-CC ledger entries;
- uses a stable idempotency key and polls the saved provider order;
- settles only provider-confirmed completed deliveries;
- keeps funds reserved when a response is ambiguous or needs manual review;
- lets an admin resolve manual review only after checking the supplier dashboard.

Real payout activation requires an API key from an active, funded TgSuperstars
Partner account. The secret must be set in the production secret manager and
must never be committed to Git. If it is absent or invalid, automatic payouts
remain disabled even though the checked-in example enables the feature flags.
