# Creator payouts via TgSuperstars — prepared, disabled

## Current switches and product decision

The selected technical provider for future author payouts is **TgSuperstars Partner**.
It delivers Telegram Stars to a creator's Telegram username through a wholesale
REST API. It is not a cash withdrawal service, and TgSuperstars explicitly says
it is not affiliated with Telegram.

The integration is intentionally unavailable until the bot has stable revenue
and the owner approves activation:

- `CREATOR_EARNINGS_ENABLED=false` — future author revenue-share accruals are off.
- `CREATOR_PAYOUTS_ENABLED=false` — payout requests and provider calls are off.
- `CREATOR_PAYOUT_MIN_STARS=50` — the planned minimum author payout.
- `PAYOUT_PROVIDER=disabled` — no provider is registered or active.
- `PAYOUT_API_BASE_URL=https://pay.tgsuperstars.com/api/partner/v1`.
- `PAYOUT_API_KEY` and `PAYOUT_WEBHOOK_SECRET` remain empty deployment secrets.

The minimum **50 Stars** matches the supplier's minimum Stars order. The
supplier's documented maximum is 50,000 Stars per order. A Stars amount is a
count of Telegram Stars (internal currency marker `XTR`), not CC, VC, kopecks,
or US dollars. No CC/VC-to-Stars conversion rate is configured.

The existing +6 CC approval reward for a moderated circle remains a separate
consumable-balance reward. The earnings switch is reserved for future monetary
creator revenue sharing; it does not change that existing +6 CC rule.

## Important financial distinction

TgSuperstars is a wholesale supplier:

1. The bot operator funds a prepaid USD partner balance (the supplier says
   deposits are made in USDT; first activation top-up starts at 10 USDT).
2. The bot creates a Stars order for a recipient username.
3. The supplier debits the partner's prepaid balance and delivers Stars to that
   Telegram account.
4. If delivery fails and the order is refunded, the purchase amount returns to
   the **operator's TgSuperstars prepaid balance**.

That partner balance is not the creator's wallet and cannot be withdrawn from
TgSuperstars. Creators receive Stars at their own Telegram username. The bot
must earn and retain enough revenue to fund the operator's prepaid balance
before creator revenue sharing or payouts are enabled.

## Prepared adapter

The implementation is in `app/services/payouts/tgsuperstars.py`, but it is
**not registered** in `app/services/payouts/registry.py`. Consequently,
setting environment variables alone cannot activate it. The adapter also
refuses real network calls unless both earnings and payout feature flags are
explicitly enabled. Tests use an injected mock HTTP transport only.

The adapter implements the documented v1 API:

- Base URL: `https://pay.tgsuperstars.com/api/partner/v1`.
- Authentication: `Authorization: Bearer <partner API key>`.
- First call: `POST /validate/recipient` with `type=stars` and the creator's
  Telegram username. A failed username check stops before order creation.
- Order: `POST /orders` with `type=stars`, a stable
  `creator-withdrawal:{withdrawal_id}` idempotency key, and
  `params.quantity` / `params.recipient`.
- The same idempotency key must be reused after a timeout. The response header
  `Idempotent-Replay: true` is surfaced in the result so future orchestration
  cannot repeat its own ledger side effects.
- A separate `get_transfer` helper reads `GET /orders/{order_id}` for future
  reconciliation.

No real partner key has been provided, and no live API request has been sent.

## Amounts and validation

- Future minimum: 50 Stars per payout.
- Supplier maximum: 50,000 Stars per order.
- Recipient must be a valid Telegram username; numeric Telegram IDs, wallet
  addresses, and arbitrary URLs are not accepted.
- The API response order ID is saved as the provider transfer reference by the
  future payout ledger.
- The old legacy withdrawal model stores amounts in VC. It must not be reused
  for a Stars amount without a dedicated, reviewed unit/ledger conversion.
- No author balance, old VC balance, CC balance, or payout request is changed
  by this adapter.

## Provider status mapping

The provider documents `processing`, `completed`, `partial`, `canceled`,
and `failed`:

| Supplier status | Internal interpretation | Required handling |
| --- | --- | --- |
| `processing` | `processing` | Keep reserved; reconcile later. |
| `partial` | `processing` | Do not mark as paid; reconcile exact delivered quantity. |
| `completed` | `paid` | Can complete only after authenticated provider confirmation. |
| `failed` / `canceled` with `refunded=true` | `refunded` | Release the creator's reserved amount exactly once after verified confirmation. |
| `failed` / `canceled` with `refunded=false` | `manual_review` | Do not release funds or create a replacement order until supplier reconciliation finishes. |

Unknown statuses are rejected. An HTTP 2xx response that creates an order is
not itself proof that Stars were delivered; only final verified status can
complete a payout.

## Webhook verification

The adapter verifies the supplier's exact raw body using both documented HMAC
headers:

- `X-Signature = HMAC-SHA256(secret, raw_body)`.
- `X-Signature-V2 = HMAC-SHA256(secret, timestamp + "." + raw_body)`.
- `X-Timestamp` must be within five minutes.
- `X-Signature-Version` must be `2`.
- Event must be one of `order.completed`, `order.failed`, or
  `order.refunded`.
- `X-Webhook-Id` must have the documented 24-hex-character shape.

The verifier authenticates an event but does not persist it. A webhook endpoint
is not implemented or registered yet. Before activation, add a database
inbox with a unique constraint on provider delivery ID (and/or order + event),
persist event receipt before status changes, handle out-of-order and duplicate
events, and reconcile missing webhooks through `GET /orders/{id}`.

## What is deliberately not implemented or activated

- No registration of TgSuperstars in the live provider registry.
- No user-facing withdrawal button, request creation, or Stars-to-CC/VC conversion.
- No author revenue-sharing accrual from views, bundle sales, or contact openings.
- No creator withdrawal reservation or balance refund lifecycle in Stars.
- No webhook endpoint or background reconciliation worker.
- No API key, webhook secret, partner top-up, or live order.
- No automatic activation after an environment edit.

The existing read-only finance screen remains read-only. The bot's existing +6 CC
approval reward remains unchanged.

## Before activation

1. The bot must first have stable revenue and a dedicated operating budget for
   the supplier's prepaid USD balance.
2. The owner must create/activate the TgSuperstars Partner account, review its
   terms and obtain an API key and webhook secret. Keep both in deployment
   secrets, never in Git.
3. Decide exactly what author balance means (Stars, CC, or a separately
   denominated amount), what revenue events are eligible, and how refunds,
   chargebacks, fees, and rounding are handled.
4. Implement a Stars-denominated creator ledger and a minimum-50-Stars request
   flow. Do not treat legacy VC as Stars.
5. Implement persistent webhook inbox, deduplication, status reconciliation,
   retry policy, and manual-review flow.
6. Test with the supplier and a controlled recipient using a small test order
   only after explicit approval and with a funded partner balance.
7. Only then deliberately register the adapter and enable
   `CREATOR_EARNINGS_ENABLED` and `CREATOR_PAYOUTS_ENABLED`.

## Supplier documentation

- Partner program and API reference: https://partner.tgsuperstars.com/docs
- API v1 base: https://pay.tgsuperstars.com/api/partner/v1
- Support contact published by the supplier: @partner_stars_bot

The supplier documents a minimum Stars order of 50, maximum of 50,000, a
prepaid USD balance, mandatory order idempotency keys, recipient validation,
signed webhooks, and final order lookup. Recheck the live supplier docs and
account terms before enabling because endpoint behavior, limits, and prices
can change.
