# Creator earnings and payout readiness

## Scope and current state

The creator finance screen is read-only. It reports persisted transactions and
purchases; its SELECTs disable SQLAlchemy autoflush and read both balances from
database columns rather than trusting dirty in-memory ORM attributes. It does
not create a withdrawal request, reserve a balance, credit earnings, or initiate
a transfer. The router is intentionally not registered in
the primary dispatcher in this change: the main integration flow owns button and
router registration.

Current facts:

- An approved circle has a separate regular-balance reward only when the
  corresponding `transactions` row has type `circle_approval_reward` and the
  idempotency key `circle-approval-reward:{circle_id}`. The key uses hyphens
  while the transaction type uses underscores; this follows the actual
  `award_circle_approval_rewards` implementation in `app/services/moderation.py`.
  This differs from the underscore-form idempotency key stated in issue #91.
  For compatibility with pre-existing records, the report also recognizes the
  documented legacy prefix `circle_approval_reward:`. Both forms are compared as
  literal prefixes (not SQL LIKE patterns), and only positive rows with the
  expected transaction type count. The report never infers a payment from
  approval status alone. The current reward is 6 CC per newly credited circle.
  The current writer's duplicate check uses only the hyphenated key. If legacy
  underscore-key rewards exist and the approval operation can be replayed, the
  moderation owner should reconcile both formats before granting another bonus.
  That writer is outside this PR's allowed files, so this service reports actual
  rows in either format but does not change or compensate any existing balance.
- The regular balance `users.balance` is spendable CC.
- `users.withdrawable_balance` is a legacy, separate VC balance. It is not CC
  and is not new calculated income.
- Legacy collection purchase rows and all persisted `AuthorBundlePurchase`
  rows are aggregated using their saved `amount`, `creator_amount`, and
  `commission_amount` values. The aggregation does not join through the live
  bundle row: historical purchases remain visible even if a bundle was deleted
  and `bundle_id` was set to NULL. Contact purchases use the same saved values.
  No historical purchase row is rewritten.
- In the current purchase paths described by issue #91, the author's saved share
  is 0 and the platform commission equals the purchase amount. A purchase's
  gross amount is project turnover, not an author's earning.
- There is no view-based earning in this release.
- The new future-share percentage is deliberately unset. Preview code can run a
  hypothetical percentage in memory, but it never writes a setting, changes a
  balance, or treats the scenario as an approved rate.
- Payouts stay disabled. Existing fail-closed code under
  `app/services/payouts/` remains the only payout integration boundary; this
  feature does not duplicate it or add a provider.

## Metric definitions shown to authors

| Label | Definition |
| --- | --- |
| Approved circles | Moderated circles whose persisted status is `approved`. |
| Actually credited approval bonus | Positive rows with transaction type `circle_approval_reward` and idempotency key starting with either the current literal `circle-approval-reward:` prefix or the documented legacy `circle_approval_reward:` prefix; amount and operation count come from those rows. |
| Bundle purchase records | Legacy collection purchases plus all current `author_bundle_purchases` rows, including historical purchases whose bundle relation was deleted. The count includes zero-price purchases; turnover and commission still come directly from saved amounts. |
| Contact openings | Persisted creator contact purchase rows. |
| Project turnover | Sum of each sale's stored `amount`; it is not shown as author income. |
| Platform commission | Sum of saved `commission_amount` values. |
| Author share in purchase records | Sum of saved `creator_amount` values. This is a purchase-ledger field, not evidence that the amount has been credited to a balance. |
| CC balance | `users.balance`, separate from withdrawable VC. |
| Legacy VC balance | `users.withdrawable_balance`, displayed separately and not promised as immediately payable while the payout feature is off. |
| Available to withdraw through this screen | None: this router is read-only and has no withdrawal action. A legacy VC balance is not treated as new income or promised as withdrawable. The separate payout flag is reported independently. |

The operation history is scoped to the current Telegram sender's internal user
record, sorted globally by timestamp and paginated. The finance command and its
pagination callbacks refuse group chats so a user's figures are not posted to a
shared conversation. It includes transaction,
bundle sale, contact sale, and legacy withdrawal-request metadata.
It never selects or displays `payout_details`, API credentials, webhook secrets,
or provider authorization material. The transactions table has no currency
column, so the history maps known `withdrawable_*` entries and explicit
withdrawal reserve/refund types to VC; ordinary ledger transactions are shown
as CC. The existing helper accepts an arbitrary `kind`, so any legacy VC
credit written under a non-`withdrawable_*` custom type must be added to this
classifier before it is treated as reliably labelled.

## Future share preview

`preview_future_creator_share(gross_cc, share_percent=None)` returns an
unconfigured preview with no estimate. A caller may explicitly request a
hypothetical percentage for scenario analysis; the result is still marked
`dry_run=True` and `applied_to_balance=False`. Rounding is down to whole CC
for the estimate only. A preview is not a payout quote or a contractual promise.

Before any rate can be configured, the owner must decide:

1. Eligible revenue events and treatment of refunds, chargebacks, duplicate
   purchases, deleted bundles, and historical sales.
2. Creator/platform percentage and integer rounding rule.
3. Whether a future share is recorded as CC, VC, Stars, TON, or another
   supported unit, and the conversion source/time/precision.
4. Fee allocation, the reviewed provider, payout limits, recipient eligibility,
   regional restrictions, and audit/retention policy.

## Payout API contract to implement later

Use the existing provider protocol and disabled-by-default registry in
`app/services/payouts/providers.py` and `app/services/payouts/registry.py`.
Do not add a second provider abstraction.

- **Provider adapter:** implement the existing `PayoutProvider` protocol only
  after the owner has selected a provider and reviewed its terms. Keep the
  disabled provider as the default.
- **Idempotency:** send a stable key per withdrawal, e.g.
  `creator-withdrawal:{withdrawal_id}`. A retry with the same key must return
  the original transfer, never duplicate payment. Store the provider's transfer
  ID and final transaction/reference.
- **Signed webhook:** verify the signature against the exact raw body before
  parsing the event. Reject invalid signatures and replayed event IDs; persist
  a unique provider-event reference.
- **Status mapping:** allow only documented provider statuses. Unknown or
  contradictory statuses remain unresolved rather than being marked paid.
- **Retries and reconciliation:** retry only safely retryable requests using
  the same idempotency key. Timeouts after submission are ambiguous, not proof
  of failure. Reconcile ambiguous transfers against provider status and the
  internal ledger before retrying or releasing a reservation.
- **Ledger and references:** persist the provider name, provider transfer ID,
  internal withdrawal ID, unique idempotency key, status transitions, attempt
  count, last error code (not secrets), timestamps, and reconciliation outcome.
  Enforce unique constraints for idempotency keys and provider references.
- **Fail closed:** missing/invalid settings, unknown provider, invalid webhook,
  unexpected currency/precision, or disabled feature flag must cause zero
  balance changes and zero provider calls. No user-controlled callback may
  choose an amount, recipient, status, or user ID.
- **Lifecycle:** model request/reservation/submission/processing/payment or
  definitive rejection explicitly. Reserve and release funds transactionally
  exactly once; a paid status requires a verified provider confirmation or an
  audited manual reconciliation. This issue does not implement these writes.

Never enable `CREATOR_PAYOUTS_ENABLED` or add API keys/webhook secrets to source
control in this task.

## Stars versus TON: operational comparison

This is a preliminary design comparison, not a fee quote. The app has no
selected provider and no per-author payout adapter, so an exact per-transfer
cost or break-even minimum cannot be established honestly yet.

| Concern | Telegram Stars / Fragment reward route | TON transfer through a provider |
| --- | --- | --- |
| Value and availability | Telegram's current Bot Developer Terms describe a platform reward value of USD 0.013 per Star; Stars may be unavailable for rewards/ads for up to 21 days after receipt. The API configuration currently exposes a 1,000-Star minimum for withdrawal from a bot/channel's own Stars revenue balance. That is not a minimum for this product's authors and must not be copied as a VC threshold. The reward flow is handled by Fragment and is subject to eligibility and geography. | Value depends on whether the obligation is denominated in TON or converted from CC/VC; the exchange-rate source, spread, and quote lifetime must be selected. TON network fees can include import, storage, gas, action, and forwarding components, so a stable universal fee must not be assumed without a concrete transaction and provider quote. |
| Transfer capability | The documented Stars revenue withdrawal flow is for a bot/channel owner's earned balance. It does not by itself prove a supported API for automatically distributing one author's share to arbitrary users of this bot. Verify recipient-level support before choosing it. | Designed for wallet-address transfers but requires a reviewed provider or properly secured wallet integration, destination validation, and confirmed network/provider fee schedule. |
| Cost model | No universal recipient payout fee can be assigned from the app today. The Star purchase proceeds may vary by user, region, VAT, and store/payment system; reward value is not identical to the buyer's local purchase price. Fragment availability and terms also apply. | Network fee and any provider fee/spread apply per transfer and can change with provider, network conditions, asset, and destination. Use the actual provider quote and settlement records, not an invented fixed fee. |
| Operations and reconciliation | Avoids managing arbitrary blockchain destinations if the official user flow is suitable, but current recipient-level integration remains unconfirmed. | Requires wallet/address safety checks and reliable transaction-hash/status reconciliation, but provider references can be attached directly to each creator withdrawal. |
| Regional and policy risk | Users and countries may be ineligible for Fragment rewards, and access restrictions are outside the bot's control. | Provider-specific availability, KYC/AML requirements, local rules, asset restrictions, and wallet custody model must be checked. |

**Preliminary recommendation:** investigate TON as the first technical candidate
for individual creator payouts because the existing provider boundary is
transfer-oriented and can record a provider reference per withdrawal. Do not
select a provider or enable payouts on that basis alone. Keep Stars/Fragment as
an alternative only if an official, compliant recipient-level flow is confirmed
for this product and its target geographies.

Do not set a minimum withdrawal amount yet. First obtain a written provider
quote for per-transfer fixed/percentage fees, conversion spread, failed-transfer
fees, and reconciliation/operational cost, then test representative amounts.
Compare the total fee as a percentage of the payout at those amounts and choose
a threshold only after the owner approves it. No minimum (including 1,000 VC),
commission split (including 80/20), or VC-to-Stars/TON exchange rate is defined
by this document.

## Official references checked 2026-12-11

- Telegram Bot Payments for Stars: https://core.telegram.org/bots/payments-stars
- Telegram Bot Developer Terms, including the current Star reward valuation and
  the potential 21-day availability delay:
  https://telegram.org/tos/bot-developers
- Telegram's Stars API documentation on withdrawal eligibility, the dynamic
  `stars_revenue_withdrawal_min` configuration field, and the Fragment hand-off:
  https://core.telegram.org/api/stars
- TON's official explanation of transaction fee components (storage, compute,
  forward/action, and import fees):
  https://docs.ton.org/foundations/fees
- TON's current gas-price configuration documentation:
  https://docs.ton.org/foundations/config

These sources describe Telegram's platform-level terms, not a selected third
party's quote for this project's payouts. Review them again before implementation
because terms, conversion values, and recipient eligibility can change.
