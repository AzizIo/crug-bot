# Author earnings and manual/automatic Telegram Stars payouts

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
  shares.

New Stars-backed earnings are available immediately after the successful paid
action. There is no 21-day maturity hold. The legacy
`CREATOR_EARNINGS_HOLD_DAYS` environment setting is ignored by the current
application.

The 40% is computed in milliStars (1 Star = 1,000 milliStars), preserving
fractional shares. The platform retains the rest of the paid Stars basis, plus
all spend funded by promotional/unpaid CC. Historical CC and the legacy VC
withdrawable balance are not converted or backfilled.

`CREATOR_SHARE_PERCENT` defaults to 40 and is validated between 0 and 100.
Set `CREATOR_EARNINGS_ENABLED=true` to accrue new earnings. This flag is
independent from the external payout API credentials and automatic payout
activation.

## Financial database

Migration `0027_creator_paid_star_ledger` adds:

- `paid_coin_lots`: paid CC remaining from a particular completed Stars payment;
- `paid_coin_spends`: source-level trace for a paid-CC debit;
- `creator_earning_entries`: immutable creator share rows linked to paid spend,
  including available, reserved and settled milliStars;
- `creator_stars_withdrawals`: provider-backed payout state, stable idempotency
  key and provider order reference;
- `creator_stars_withdrawal_items`: exact earning rows reserved by a payout.

The user balance remains the familiar combined CC number. CC is the internal
currency for paid views and in-bot purchases; it is not withdrawable. The
creator's separate withdrawable balance is tracked in Stars. A purchase can
only create creator revenue for the portion of the debit covered by one or
more paid lots. If a transaction was funded only by bonuses, the creator's
share is zero.

A Stars-pack refund can reverse its paid lot automatically only if none of
those paid CC have been spent. If part of the lot has been consumed, or a legacy
payment would interfere with a new paid lot, automatic refund is stopped for
manual financial reconciliation. This prevents a refund from stealing another
user's or another purchase's protected paid balance.

## Withdrawal flow

- Minimum withdrawal: **200 Stars**. Provider order maximum: **50,000 Stars**.
- Destination: the creator's own valid Telegram username.
- Only approved, non-blocked regular creators can request payment.
- Only available, unreserved Stars-backed earnings are included; new earnings
  have no maturity delay.
- A single active request per creator is allowed.
- Amounts are reserved against exact earning rows before any payout.
- Current mode is manual: a request enters `manual_review`, the bot notifies
  every configured admin, and the admin purchases Stars for the recipient via
  Telegram's `Gift Stars` option.
- Stars in the admin's personal balance cannot be transferred directly to
  another user. The admin must use the gift-purchase flow and confirm only
  after the recipient's account has received the Stars.
- The admin uses `/creator_payouts` or the notification button to confirm the
  Stars were actually sent. Only that confirmation settles the reserved
  earnings. Cancelling a request releases the reservation back to the creator.
- One active request per creator prevents duplicate requests while a manual
  transfer is pending.
- The TgSuperstars API adapter remains available as a future mode. It is not
  contacted while `CREATOR_PAYOUT_MODE=manual`.

The `creator:finance:open` profile button and `/creator_finance` show the
separate Stars balances and paginated financial history.
`/creator_payouts` is an admin-only manual-review queue.

## TgSuperstars Partner

The configured provider is the TgSuperstars Partner API:

https://pay.tgsuperstars.com/api/partner/v1

The adapter validates the recipient, creates Stars orders with an idempotency
key and polls `GET /orders/{order_id}`. The provider order reference is stored
with the withdrawal so the worker can reconcile the same order after restarts.

The adapter includes HMAC webhook-signature verification, but **there is no
webhook endpoint or webhook-delivery journal in this release**. The production
worker uses provider polling; `PAYOUT_WEBHOOK_SECRET` is not required for that
polling flow. Do not treat a webhook as processed until an endpoint also
persists and deduplicates the provider event ID before applying a state change.

TgSuperstars is a wholesale supplier, not a creator cash-out wallet. The bot
operator must fund a prepaid USD/USDT partner balance. The supplier debits that
balance when an order is created and delivers Stars to the creator's Telegram
username. Supplier account funds are spend-only and cannot be withdrawn. A
creator's receipt is Stars delivered to their Telegram account, not a bank or
crypto transfer from TgSuperstars. TON payouts are not implemented by this
adapter and legacy VC is not converted into Stars or TON.

## Deployment activation

The checked-in `.env.example` deliberately sets:

- `CREATOR_SHARE_PERCENT=40`
- `CREATOR_EARNINGS_ENABLED=true`
- `CREATOR_EARNINGS_HOLD_DAYS=0` (legacy setting; ignored)
- `CREATOR_PAYOUT_MODE=manual`
- `CREATOR_PAYOUTS_ENABLED=false` (this switch is only for automatic API transfers)
- `CREATOR_PAYOUT_MIN_STARS=200`
- `PAYOUT_PROVIDER=tgsuperstars`

This permits Stars-backed earning entries to accrue and enables manual payout
requests. The operator purchases Stars as a gift for the creator using
Telegram's `Gift Stars` flow, then confirms the completed delivery in the bot.
Stars already held in the operator's personal balance cannot be transferred
directly to another user. No provider API call or partner account is needed in
this mode. API credentials must be kept in the production secret manager and
must never be committed to Git.

After a TgSuperstars partner account is created and funded, automatic payouts
can be enabled deliberately by setting `CREATOR_PAYOUT_MODE=tgsuperstars`,
`CREATOR_PAYOUTS_ENABLED=true`, and the verified API credentials. Do not
change to that mode until the account and supplier balance have been checked.

For a one-step, preflighted activation on the VPS, run:

```bash
python3 scripts/activate_tgsuperstars.py
```

The script asks for the API key with hidden input, then calls only the read-only
`GET /me` and `GET /products` endpoints. It checks that the partner account is
active and that the prepaid balance covers the current estimated cost of the
configured minimum payout (at least 200 Stars). It never creates a paid test
order. Only after those checks pass does it back up `.env`, write the provider
settings, set the API mode switches and recreate only the `bot` service. If
the service cannot be started, the previous `.env` is restored. The key is
stored only in the VPS `.env` file, whose permissions are set to `0600`.

The current integration polls `GET /orders/{order_id}` from the bot's payout
scheduler (once per minute). A TgSuperstars webhook URL and
`PAYOUT_WEBHOOK_SECRET` are not required for this polling mode. The creator
payout minimum remains 200 Stars even though the provider itself accepts
smaller Stars orders.

Required safe baseline:

```dotenv
CREATOR_SHARE_PERCENT=40
CREATOR_EARNINGS_ENABLED=true
CREATOR_EARNINGS_HOLD_DAYS=0
CREATOR_PAYOUT_MODE=manual
CREATOR_PAYOUTS_ENABLED=false
CREATOR_PAYOUT_MIN_STARS=200
PAYOUT_PROVIDER=tgsuperstars
PAYOUT_API_BASE_URL=https://pay.tgsuperstars.com/api/partner/v1
PAYOUT_API_KEY=
PAYOUT_WEBHOOK_SECRET=
PAYOUT_HTTP_TIMEOUT_SECONDS=15
```

Never put the real API key in Git, chat, logs, or issue descriptions. Set it in
the deployment's secret manager. Do not turn on automatic payouts as part of a
routine deployment.

## Operational checks

After deployment:

1. Confirm the Alembic revision is the current repository head.
2. Confirm `CREATOR_PAYOUT_MODE=manual` and `CREATOR_PAYOUTS_ENABLED=false` without printing secret values.
3. Verify that one completed Stars top-up creates one paid CC lot and an
   equivalent first-purchase bonus does not increase that lot.
4. Verify bonus-only spends produce no creator ledger rows, while a paid-CC
   spend produces exactly 40% of its Stars basis.
5. Verify the immediate availability rule, the 200-Star minimum, idempotent
   retry, completed/processing/refunded/manual-review statuses and concurrent
   requests in a non-production test environment.
6. Confirm the creator finance screen never presents purchase turnover as
   author earnings and never exposes payout destinations or provider secrets.

No existing historical CC or VC balance is backfilled. Do not manually insert
earnings rows or reinterpret legacy VC as Stars.
