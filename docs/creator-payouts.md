# Creator payouts via TgSuperstars Partner

The current 40/60 earnings ledger, reserve-and-settle payout workflow, provider
adapter and safe deployment checklist are documented in
[creator-revenue-stars.md](creator-revenue-stars.md).

The selected channel delivers Telegram Stars to the approved creator's own
Telegram username. It does not pay bank accounts or crypto wallets. TgSuperstars
is a wholesale supplier: the operator must fund its prepaid partner balance
before API orders can complete. That partner balance is spend-only, not
withdrawable.

The implementation:
- validates the creator's username before creating an order;
- accepts withdrawals from **200 to 50,000 Stars**;
- reserves only available Stars-backed earnings from paid-CC ledger entries;
- makes new earnings available immediately (no 21-day hold);
- uses a stable idempotency key and polls the saved provider order;
- settles only provider-confirmed completed deliveries;
- keeps funds reserved when a response is ambiguous or needs manual review;
- lets an admin resolve manual review only after checking the supplier dashboard.

Automatic payouts are **disabled by default** in `.env.example`. The current
worker does not contact the provider unless `CREATOR_PAYOUTS_ENABLED=true`
and all other safety checks and credentials pass. Do not enable it as part of a
routine deployment.

The TgSuperstars adapter contains HMAC signature verification, but this
release has no webhook endpoint or event-delivery journal; provider polling is
the active reconciliation mechanism. It does not implement TON payouts.

See [creator-revenue-stars.md](creator-revenue-stars.md) for the full policy,
safe environment baseline and operational checks.

## Route-cost comparison

See [creator-payout-cost-comparison.md](creator-payout-cost-comparison.md) for
the dated Stars vs TON operating-cost comparison, current public rate references,
supplier top-up fees and activation checklist. It does not enable payouts or
change the 200-Star minimum.
