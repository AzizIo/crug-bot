# Creator earnings

The active design and implementation are documented in
[creator-revenue-stars.md](creator-revenue-stars.md).

The new system tracks CC bought by completed Telegram Stars payments in
separate paid lots. Only that paid-backed part of a creator's views, bundle
purchases and contact openings can accrue revenue. The default split is 40%
creator / 60% platform. Bonus, referral, admin-granted and historical CC do
not create withdrawable earnings. Old VC balances are kept separate and are
not converted to Stars.

The finance router is integrated into the main dispatcher. Approved creators
can open **Финансы автора** from their own profile or use /creator_finance.
The screen shows available, pending, reserved and settled Stars plus recent
withdrawal requests. Withdrawals use an exact reservation ledger and an
idempotent TgSuperstars Partner order. Ambiguous supplier statuses go to
manual review and do not release the reserved balance.

Migration 0027_creator_paid_star_ledger creates the source-lot, paid-spend,
creator-earning and Stars-withdrawal tables.

Accrual and provider payout are separate gates:
- CREATOR_EARNINGS_ENABLED=true enables new 40/60 accruals.
- CREATOR_PAYOUTS_ENABLED=true allows provider orders only when the official
  TgSuperstars API URL and API key are configured and valid.
- The example environment requests both features, but a missing or invalid
  provider key keeps the withdrawal button and worker fail-closed.

See the companion payout document for the external funding requirement,
minimum 50 Stars, maximum 50,000 Stars per provider order, 21-day maturation
period, refund policy and post-deployment checks.
