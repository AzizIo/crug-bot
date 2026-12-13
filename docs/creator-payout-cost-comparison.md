# Creator payout routes: Stars vs TON

**Research snapshot: 13 December 2026.** Prices and network parameters can change.
This is an operational comparison, not a launch approval. Automatic payouts
remain disabled by default.

## Executive summary

For the current product, keep the existing **TgSuperstars Stars adapter** as
the first payout route, but do not activate it until the partner account's live
catalog price, prepaid balance and a controlled order have been verified.

A direct TON payout may have a lower raw network fee, but it is a separate
product implementation: it needs a creator wallet address, transaction
signing/custody, idempotent transfer submission, on-chain confirmation and
refund/reconciliation handling. None of that is implemented in this bot.

Do not describe the TgSuperstars TON balance as a creator payout facility. Its
public Partner API docs describe that balance as a separate purchasing balance
for collectible NFT gifts; the Stars/Premium purchasing balance is USDT/USD.
The service delivers Stars to a Telegram username. See the [Partner API
documentation](https://partner.tgsuperstars.com/docs).

## Route A — deliver Telegram Stars through TgSuperstars

The bot creates an order for a creator's Telegram username. The supplier
deducts the exact partner_price from the operator's prepaid USD balance and
delivers Stars. Failed deliveries are refunded to that partner balance.
Orders support an idempotency key and the same key returns the original order,
so retries need not create a second debit.

Key points from the public partner docs:

- Stars orders are priced in USD/USDT; the current per-Star price is returned
  by authenticated GET /products. It changes with the market. The order's
  partner_price is the authoritative amount actually debited.
- The current published limit is 50–50,000 Stars per order. KRUGIO's configured
  minimum is **200 Stars**, which is our own policy, not the supplier minimum.
- The first account top-up starts at $10. For Stars this is a prepaid USD/USDT
  balance. Top-ups via TRC-20, BEP-20 and Arbitrum One have an additional 1 USDT
  top-up fee; the published docs list no such fee for GRAM (ex-TON), Polygon,
  USDC Polygon or USDC Base.
- The Stars balance cannot be withdrawn. It is spend-only supplier credit.

**Cost formula**

    supplier_cost_usd = exact partner_price returned by POST /orders
    effective_cost_per_star = supplier_cost_usd / stars_delivered
    creator_value = stars_delivered * creator_share_rate
    platform_margin = amount_collected_from_buyer - supplier_cost_usd

The account-specific/live price is not included in the public docs and cannot
be derived reliably from an old screenshot or a stale rate. Before enabling
payouts, read GET /products with the production key and save the returned
price and timestamp in an internal reconciliation record. For each controlled
test order, compare the actual partner_price with the Stars delivered and
the amount reserved in KRUGIO's ledger.

**Operational advantages:** payout target is a Telegram username; no wallet
address collection; supplier handles the Stars delivery; failed orders return
the supplier cost; provider idempotency and order-status API exist.

**Operational disadvantages:** prepaid partner float is required; partner
pricing changes; the account has to be activated and funded; supplier credit is
not withdrawable; delivery can be delayed or placed in manual review.

## Route B — withdraw the bot's own Stars revenue to TON

Telegram provides a native withdrawal flow for the Stars balance of a bot or
channel that the current account owns. The owner opens a Fragment withdrawal
URL and specifies a TON wallet. The current Telegram config snapshot publishes:

- Minimum bot/channel Stars withdrawal: **1,000 Stars**.
- stars_usd_sell_rate_x1000: **$1.410 per 1,000 Stars** (reference cost to
  acquire Stars in the published client configuration).
- stars_usd_withdraw_rate_x1000: **$1.300 per 1,000 Stars** (reference USD
  value paid on withdrawal in that same snapshot).

That is a $0.110 difference per 1,000 Stars, or about **7.8% of the $1.410
reference buy value**. This is a rate spread, not a complete fee quotation or a
guaranteed net result for every country/account: Telegram notes user acquisition
prices can vary due to VAT and other external charges. Values are from the
[Telegram client configuration](https://core.telegram.org/api/config), checked
on 13 December 2026; re-read them before any economic decision.

**Important limitation:** this is withdrawal of the bot/channel owner's
balance, not a way to send a creator-specific portion of that balance directly
to arbitrary Telegram users. The documented method is owner-only and returns
a Fragment URL to withdraw to a TON wallet. It therefore does not replace the
current per-creator Stars delivery flow without a separate accounting and
distribution layer.

## Route C — direct TON transfer from a project wallet

TON documentation describes transaction fees as the sum of import, storage,
compute/gas, action and forwarding fees; exact cost depends on the message and
contract path. The TON homepage currently advertises an indicative cost of
about **0.00039 TON** for a simple TON transfer and about **0.001 USDt** for
USDT transfers. Treat these as indicative network-cost references, not a
guaranteed all-in cost for this project's future implementation.

A native TON transfer is not the same as a USDT Jetton transfer. Jetton
transfers use separate sender and recipient wallet contracts and multiple
messages; TON's documentation stresses that the wallet/master contract must
be validated. More complex payouts, wallet deployment/activation, wallet
provider charges and operational security are outside the simple-transfer
reference.

**Cost formula**

    all_in_cost = network_fee
                + custody/signing/provider fee
                + wallet onboarding/activation costs (if any)
                + exchange/on-ramp costs (if TON is bought with fiat)

**Operational advantages:** direct wallet delivery; no dependence on a Stars
wholesale supplier; native TON transfer fees can be very small.

**Operational disadvantages:** requires TON wallet addresses from creators,
secure signing-key custody, transaction monitoring and on-chain finality;
mistyped or compromised addresses are difficult to reverse; USDT Jetton
handling is more complex than a native TON transfer. The current bot has no
reviewed TON payout adapter.

## Practical decision

| Criterion | TgSuperstars → Stars | Telegram owner Stars → TON | Direct TON wallet transfer |
|---|---|---|---|
| Recipient | Telegram username | Project owner's wallet via Fragment | Creator TON address |
| Actual cost available before activation | Yes, from authenticated live catalog/order | Telegram config rate is indicative; actual withdrawal shown in Fragment | Network quote/transaction simulation required |
| Per-creator delivery | Yes | Not directly; owner withdraws bot/channel balance | Yes |
| Infrastructure in KRUGIO | Adapter and polling scaffold exist; live payout switch off | No creator-level distribution flow | No adapter or wallet custody |
| Main operational risk | Prepaid float, supplier availability, variable price | Owner-only withdrawal, then separate distribution | Key custody, recipient address, finality and wrong-address risk |

### Recommendation and launch gate

1. Keep the existing minimum at **200 Stars** for TgSuperstars; do not lower it
   based on the supplier's 50-Star minimum.
2. Keep CREATOR_PAYOUTS_ENABLED=false. Do not enable the scheduler or button
   until the owner verifies the live catalog price and funded partner account.
3. Before any activation, calculate margin from the exact partner_price,
   including top-up fees and FX/top-up cost for the selected network.
4. Only consider direct TON payouts as a separate project milestone after
   choosing native TON vs USDT Jetton, selecting custody/signing architecture,
   and completing security review and testnet/mainnet test plan.

No payout threshold, share percentage, conversion rate or existing balance is
changed by this comparison.
