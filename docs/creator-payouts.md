# Creator payouts — integration plan

## Current state

Creator payouts are **disabled by default**. Existing author-sale revenue sharing,
view-based earnings and contact-opening revenue shares remain disabled. The
existing legacy VC balance and withdrawal-request records are preserved; no new
withdrawal request can be created while the feature flag is off.

No provider is connected and this code does not send money. Do not set
`CREATOR_PAYOUTS_ENABLED=true` until a concrete provider adapter, its legal and
operational requirements, sandbox tests, webhook verification and reconciliation
are reviewed.

## Configuration boundary

- `CREATOR_PAYOUTS_ENABLED=false` — hard feature gate (default).
- `PAYOUT_PROVIDER=disabled` — no provider selected.
- `PAYOUT_API_BASE_URL` — future provider HTTPS API base URL.
- `PAYOUT_API_KEY` — secret API credential; store only in deployment secrets.
- `PAYOUT_WEBHOOK_SECRET` — independent webhook signing secret.
- `PAYOUT_HTTP_TIMEOUT_SECONDS=15` — bounded HTTP timeout.

The application validates HTTPS, rejects embedded URL credentials, validates
boolean and timeout values, and fails closed if payouts are enabled without
complete provider configuration.

## Provider contract

A future adapter implements `PayoutProvider` and registers a factory in
`app/services/payouts/registry.py`. Unknown provider names are rejected even
when credentials are present:

1. `create_transfer` accepts an amount in the provider's smallest currency
   unit, a destination, and a stable idempotency key.
2. Repeating the same key must return the original transfer, never create a
   second transfer.
3. `verify_webhook` must authenticate the exact raw request body before any
   event is parsed or acted upon.
4. Provider statuses must be mapped through an explicit allowlist; unknown
   statuses remain unresolved and require reconciliation.
5. The bot must never mark a withdrawal paid merely because an HTTP request was
   accepted. Only a verified provider confirmation or an audited manual
   reconciliation can complete it.
6. API keys, payout details, full webhook bodies and authorization headers
   must not appear in logs. Before a real provider is connected, payout
   destinations must also have an approved at-rest protection/retention policy.

## Planned lifecycle

`requested -> reserved -> submitted -> processing -> paid`

Recoverable provider errors remain pending for reconciliation. Definitive
provider rejection returns the reserved VC exactly once. Every outbound request
uses `creator-withdrawal:{withdrawal_id}` as its provider idempotency key.
Provider transfer IDs and final references are persisted for audit.

## Before enabling

- Select and verify a real provider and its supported payout rails.
- Approve the VC-to-payout-currency conversion rate, currency precision,
  rounding, provider fees, minimum/maximum amounts and who bears the fees.
- Confirm recipient eligibility, KYC/AML, geographic restrictions, fees and
  settlement rules.
- Implement a concrete adapter and signed webhook endpoint.
- Add sandbox contract tests, replay protection, timeout/retry handling and
  reconciliation for ambiguous outcomes.
- Test reserve/refund/complete paths against PostgreSQL.
- Obtain explicit product approval before changing the feature flag.
