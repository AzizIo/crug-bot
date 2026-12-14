# Creator payouts in KRUGIO

The current 40/60 earnings ledger, reserve-and-settle payout workflow, provider
adapter and safe deployment checklist are documented in
[creator-revenue-stars.md](creator-revenue-stars.md).

The current payout mode is manual. A creator requests a Stars withdrawal
from the finance screen; the bot reserves the amount and notifies the admins.
The operator buys Stars for the recipient with Telegram's `Gift Stars` option
and then confirms the completed delivery in the bot. Stars in the operator's
personal balance cannot be transferred directly to another user. A cancelled request releases the reserved Stars
back to the creator. No API account or API key is required for manual payouts.

The TgSuperstars adapter is kept for future use. It delivers Telegram Stars to
the approved creator's own Telegram username, but it stays inactive in manual
mode. TgSuperstars is a wholesale supplier: the operator must fund its prepaid
partner balance before API orders can complete.

The system:
- uses separate currencies: CC for in-bot actions and Stars for creator earnings;
- accepts withdrawals from **200 to 50,000 Stars**;
- reserves only available Stars-backed earnings from paid-CC ledger entries;
- makes new earnings available immediately (no 21-day hold);
- prevents a second request while one request is active;
- keeps automatic provider calls disabled in manual mode.

The checked-in `.env.example` sets `CREATOR_PAYOUT_MODE=manual` and
`CREATOR_PAYOUTS_ENABLED=false`. When a funded TgSuperstars account is ready,
switch to `CREATOR_PAYOUT_MODE=tgsuperstars`, add the valid partner API
credentials, and deliberately set `CREATOR_PAYOUTS_ENABLED=true`.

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
