# Content engagement and viewer categories

## Reactivation reminders

- First reminder remains gated by the existing inactivity threshold (default 1 hour).
- After a successful send, the user receives a persisted `next_reactivation_at` timestamp.
- The next timestamp is selected independently per user between 1,800 and 18,000 seconds (30 minutes to 5 hours).
- The scheduler polls every 60 seconds; activity still restarts the inactivity window.
- Blocked users and users with `disable_reactivation=true` are excluded.
- Existing users are spread across the first 30-minute to five-hour window by migration 0024 so the first rollout does not create one large send spike.

## New-circle campaigns

- 10 newly approved public user circles create one `community` campaign.
- 20 trusted administrator imports create one `admin_import` campaign.
- A publication event is unique per circle, so moderation retries and duplicate callbacks do not create duplicate campaign counts.
- Every recipient who has not opted out receives one `FreeViewGrant` per campaign. The grant is bound to the recipient and is single-use.
- The button selects a random currently available circle the recipient has not watched, records a real feed view, and skips the normal 1 CC charge exactly once.
- Recipients can turn these broadcasts off in Notification Settings. Blocked users are always excluded.

## Viewer-assigned categories

- New circles are published with `category_id = NULL`; uploaders no longer choose a category.
- A viewer can vote only after an actual feed view (`ViewRecord.source = 'feed'`).
- Authors cannot categorize their own circles.
- One viewer gets one vote per circle. A later selection updates that vote rather than adding another.
- Displayed category is the most-voted active category, with a deterministic tie break. Legacy category metadata remains a fallback until viewers vote.

## Author reward

- The existing one-time `+6 CC` approval reward remains unchanged and is still granted only when the moderator approves a circle.
- This change does not add creator revenue sharing for views, bundle sales, or contact purchases.
- Withdrawals and payout-provider integration are not enabled by these changes.
