# Author earnings and automatic Telegram Stars payouts

## Commercial split

The default split is **40% to the creator / 60% to the platform**. It applies
only to the part of a paid transaction funded by CC purchased through a
completed Telegram Stars payment:

- paid CC is tracked in a source lot for each Stars payment;
- promotional, referral, admin-granted, first-purchase bonus, coin-check and
  historical CC are not cash-backed and never generate creator earnings;
- available promotional CC is consumed before paid CC;
- when paid CC is spent on a public creator's feed view, bundle, or contact
  opening, its exact Stars basis is recorded and 40% is added to the creator's
  ledger;
- admin-imported circle author reveals and admin accounts do not earn creator
  shares;
- new earnings are held for 21 days by default before withdrawal, to allow
  refunds and dispute reconciliation.

The 40% is computed in milliStars (1 Star = 1,000 milliStars), preserving
fractional shares. The platform retains the rest of the paid Stars basis, plus
all spend funded by promotional/unpaid CC. Historical CC and the legacy VC
withdrawable balance are not converted or backfilled.

CREATOR_SHARE_PERCENT defaults to 40 and is validated between 0 and 100.
CREATOR_EARNINGS_HOLD_DAYS defaults to 21 and is validated between 0 and 90.
Set CREATOR_EARNINGS_ENABLED=true to accrue new earnings. This flag is
independent from the external payout API credentials.

## Financial database

Migration 0022_creator_paid_star_ledger adds:

- paid_coin_lots: paid CC remaining from a particular completed Stars payment;
- paid_coin_spends: source-level trace for a paid-CC debit;
- creator_earning_entries: immutable creator share rows linked to paid spend,
  including available, reserved and settled milliStars;
- creator_stars_withdrawals: provider-backed payout state, stable idempotency
  key and provider order reference;
- creator_stars_withdrawal_items: exact earning rows reserved by a payout.

The user balance remains the familiar combined CC number. The new tables only
record its paid provenance. A purchase can only create creator revenue for the
portion of the debit covered by one or more paid lots. If a transaction was
funded only by bonuses, the creator's share is zero.

A Stars-pack refund can reverse its paid lot automatically only if none of
those paid CC have been spent. If part of the lot has been consumed, or a legacy
payment would interfere with a new paid lot, automatic refund is stopped for
manual financial reconciliation. This prevents a refund from stealing another
user's or another purchase's protected paid balance.

## Withdrawal flow

- Minimum: 50 Stars. Provider order maximum: 50,000 Stars.
- Destination: the creator's own valid Telegram username.
- Only approved, non-blocked regular creators can request payment.
- Only matured, unreserved Stars are included.
- A single active request per creator is allowed.
- Amounts are reserved against exact earning rows before the provider call.
- Calls run outside the DB transaction and use one stable idempotency key.
- The scheduler polls the saved provider order every 60 seconds.
- completed settles the reservation; a confirmed provider refund releases it.
- Unknown/non-retryable/ambiguous results move to manual_review. Funds stay
  reserved. An admin must inspect the supplier dashboard and use /creator_payouts
  to mark the order paid or refunded. No duplicate transfer is created.

The creator:finance:open profile button and /creator_finance show the
separate Stars balances. /creator_payouts is an admin-only manual-review queue.

## TgSuperstars Partner

The configured provider is the TgSuperstars Partner API:

https://pay.tgsuperstars.com/api/partner/v1

The adapter validates the recipient, creates Stars orders with an idempotency
key and polls GET /orders/{order_id}. PAYOUT_WEBHOOK_SECRET is optional
because the current worker polls the provider rather than accepting webhooks.
If supplied, the adapter can verify the supplier's HMAC signatures, but there
is no webhook endpoint in this release.

TgSuperstars is a wholesale supplier, not a creator cash-out wallet. The bot
operator must fund a prepaid USD/USDT partner balance. The supplier debits that
balance when an order is created and delivers Stars to the creator's Telegram
username. Supplier account funds are spend-only and cannot be withdrawn. A
creator's receipt is Stars delivered to their Telegram account, not a bank or
crypto transfer from TgSuperstars.

## Deployment activation

The checked-in .env.example sets:
- CREATOR_SHARE_PERCENT=40
- CREATOR_EARNINGS_ENABLED=true
- CREATOR_EARNINGS_HOLD_DAYS=21
- CREATOR_PAYOUTS_ENABLED=true
- PAYOUT_PROVIDER=tgsuperstars
- CREATOR_PAYOUT_MIN_STARS=50

Actual payout requests remain fail-closed until the production deployment has
the official API URL and a valid PAYOUT_API_KEY. The TgSuperstars partner
account must also be activated and funded. These secrets and the supplier
balance are external account state; they are not stored in Git and cannot be
enabled by changing source code. If credentials are absent or invalid, earnings
can still accrue (when the earnings flag is true), but the payout button and
provider worker remain disabled.

Required deployment settings:

    CREATOR_SHARE_PERCENT=40
    CREATOR_EARNINGS_ENABLED=true
    CREATOR_EARNINGS_HOLD_DAYS=21
    CREATOR_PAYOUTS_ENABLED=true
    CREATOR_PAYOUT_MIN_STARS=50
    PAYOUT_PROVIDER=tgsuperstars
    PAYOUT_API_BASE_URL=https://pay.tgsuperstars.com/api/partner/v1
    PAYOUT_API_KEY=<secret from TgSuperstars Partner>
    PAYOUT_HTTP_TIMEOUT_SECONDS=15

Never put the real API key in Git, chat, logs, or issue descriptions. Set it in
the deployment's secret manager. Before accepting production withdrawals,
activate and fund the supplier account and make a controlled low-value test
order.

## Operational checks

After deployment:
1. Confirm Alembic head is 0022_creator_paid_star_ledger.
2. Confirm both flags and provider credentials from the server secret store,
   without printing secret values.
3. Check GET /me via the provider securely and confirm partner account active
   with a sufficient Stars/USDT balance.
4. Verify one completed Stars top-up creates one paid CC lot and an equivalent
   first-purchase bonus does not increase that lot.
5. Verify bonus-only spends produce no creator ledger rows, while a paid-CC
   spend produces exactly 40% of its Stars basis.
6. Verify 21-day maturation, minimum payout validation, idempotent retry,
   completed/processing/refunded/manual-review statuses and concurrent requests.
7. Only then open the live withdrawal button to normal creators.

No existing historical CC or VC balance is backfilled. Do not manually insert
earnings rows or reinterpret legacy VC as Stars.
