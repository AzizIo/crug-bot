"""Paid-CC provenance, creator revenue share and automated Telegram Stars payouts.

Only CC bought with a completed Telegram Stars payment can generate creator
earnings. Promotional, referral, admin-granted and historical balances are
never treated as cash-backed revenue.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CreatorEarningEntry,
    CreatorStarsWithdrawal,
    CreatorStarsWithdrawalItem,
    PaidCoinLot,
    PaidCoinSpend,
    CreatorProfile,
    User,
)
from app.services.payouts import (
    MAX_CREATOR_PAYOUT_STARS,
    PayoutProviderError,
    creator_earnings_enabled,
    creator_withdrawals_enabled,
    get_payout_provider,
    get_minimum_creator_payout_stars,
    payouts_enabled,
)
from app.services.payouts.tgsuperstars import normalize_telegram_username

logger = logging.getLogger(__name__)
MILLI_STARS = 1000
DEFAULT_CREATOR_SHARE_PERCENT = 40
DEFAULT_EARNINGS_HOLD_DAYS = 0
PAYOUT_EARNING_BATCH_SIZE = 1000
ACTIVE_WITHDRAWAL_STATUSES = ("pending", "processing", "manual_review")


# These documented TgSuperstars API errors are returned before an order is
# created or the partner balance is debited. Releasing the creator reservation
# is safe for these errors; ambiguous outcomes must remain in manual review.
_PRE_ORDER_REJECTION_CODES = frozenset({
    "partner_inactive",
    "partner_program_unavailable",
    "ip_not_allowed",
    "unauthorized",
    "insufficient_balance",
    "bad_quantity",
    "recipient_required",
    "recipient_not_found",
    "recipient_paid_messages",
    "invalid_recipient",
    "invalid_username",
})


def provider_error_confirms_no_order_created(code: str | None) -> bool:
    return code in _PRE_ORDER_REJECTION_CODES


@dataclass(frozen=True, slots=True)
class CreatorShareAccrual:
    paid_cc_spent: int = 0
    creator_cc_share: int = 0
    creator_stars_milli: int = 0


@dataclass(frozen=True, slots=True)
class CreatorStarsBalance:
    available_milli_stars: int = 0
    pending_milli_stars: int = 0
    reserved_milli_stars: int = 0
    settled_milli_stars: int = 0

    @property
    def available_stars(self) -> int:
        return self.available_milli_stars // MILLI_STARS


def creator_share_percent() -> int:
    raw = os.getenv("CREATOR_SHARE_PERCENT", str(DEFAULT_CREATOR_SHARE_PERCENT))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("CREATOR_SHARE_PERCENT must be an integer") from exc
    if not 0 <= value <= 100:
        raise ValueError("CREATOR_SHARE_PERCENT must be between 0 and 100")
    return value


def creator_earnings_hold_days() -> int:
    """Creator earnings have no maturity hold; legacy environment values are ignored."""
    return DEFAULT_EARNINGS_HOLD_DAYS


async def paid_cc_balance(session: AsyncSession, user_id: int) -> int:
    value = await session.scalar(
        select(func.coalesce(func.sum(PaidCoinLot.remaining_cc), 0)).where(
            PaidCoinLot.user_id == user_id,
            PaidCoinLot.remaining_cc > 0,
        )
    )
    return int(value or 0)


async def record_creator_share_for_transaction(
    session: AsyncSession,
    *,
    transaction_id: int,
    buyer_user_id: int,
    creator_user_id: int,
    source_type: str,
    source_id: int,
) -> CreatorShareAccrual:
    """Credit 40% of the Stars basis used by one successful creator purchase/view.

    A unique ledger row per paid-coin spend makes the operation idempotent.
    The creator share is available immediately after the paid spend is recorded.
    """
    if creator_user_id == buyer_user_id or not creator_earnings_enabled():
        return CreatorShareAccrual()
    if source_type not in {"feed_view", "author_bundle", "contact_purchase"}:
        raise ValueError("Unsupported creator revenue source")
    if not isinstance(source_id, int) or source_id <= 0:
        raise ValueError("Invalid creator revenue source ID")

    spends = list((await session.scalars(
        select(PaidCoinSpend)
        .where(PaidCoinSpend.transaction_id == transaction_id)
        .order_by(PaidCoinSpend.id)
    )).all())
    if not spends:
        return CreatorShareAccrual()

    existing_ids = set((await session.scalars(
        select(CreatorEarningEntry.paid_coin_spend_id).where(
            CreatorEarningEntry.paid_coin_spend_id.in_([item.id for item in spends])
        )
    )).all())
    share_percent = creator_share_percent()
    available_at = datetime.now(timezone.utc)
    paid_cc_total = 0
    creator_stars_total = 0

    for spend in spends:
        paid_cc_total += int(spend.paid_cc)
        if spend.id in existing_ids:
            continue
        gross_milli = int(spend.paid_stars_milli)
        creator_share = gross_milli * share_percent // 100
        if creator_share <= 0:
            continue
        session.add(CreatorEarningEntry(
            creator_user_id=creator_user_id,
            buyer_user_id=buyer_user_id,
            paid_coin_spend_id=spend.id,
            source_type=source_type,
            source_id=source_id,
            gross_stars_milli=gross_milli,
            share_stars_milli=creator_share,
            available_at=available_at,
        ))
        creator_stars_total += creator_share

    await session.flush()
    creator_cc_share = paid_cc_total * share_percent // 100
    return CreatorShareAccrual(
        paid_cc_spent=paid_cc_total,
        creator_cc_share=creator_cc_share,
        creator_stars_milli=creator_stars_total,
    )


async def get_creator_stars_balance(
    session: AsyncSession,
    creator_user_id: int,
    *,
    now: datetime | None = None,
) -> CreatorStarsBalance:
    now = now or datetime.now(timezone.utc)
    remainder = case(
        (
            CreatorEarningEntry.share_stars_milli
            > CreatorEarningEntry.reserved_stars_milli
            + CreatorEarningEntry.settled_stars_milli,
            CreatorEarningEntry.share_stars_milli
            - CreatorEarningEntry.reserved_stars_milli
            - CreatorEarningEntry.settled_stars_milli,
        ),
        else_=0,
    )
    row = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(case(
                        (CreatorEarningEntry.available_at <= now, remainder),
                        else_=0,
                    )),
                    0,
                ),
                func.coalesce(
                    func.sum(case(
                        (CreatorEarningEntry.available_at > now, remainder),
                        else_=0,
                    )),
                    0,
                ),
                func.coalesce(func.sum(CreatorEarningEntry.reserved_stars_milli), 0),
                func.coalesce(func.sum(CreatorEarningEntry.settled_stars_milli), 0),
            )
            .where(CreatorEarningEntry.creator_user_id == creator_user_id)
            .execution_options(autoflush=False)
        )
    ).one()
    return CreatorStarsBalance(
        available_milli_stars=int(row[0] or 0),
        pending_milli_stars=int(row[1] or 0),
        reserved_milli_stars=int(row[2] or 0),
        settled_milli_stars=int(row[3] or 0),
    )


async def get_creator_stars_withdrawal_history(
    session: AsyncSession,
    creator_user_id: int,
    *,
    limit: int = 5,
) -> tuple[CreatorStarsWithdrawal, ...]:
    """Return a bounded newest-first list of the creator's Stars payout requests."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
        raise ValueError("Invalid creator payout history limit")
    rows = await session.scalars(
        select(CreatorStarsWithdrawal)
        .where(CreatorStarsWithdrawal.user_id == creator_user_id)
        .order_by(CreatorStarsWithdrawal.created_at.desc(), CreatorStarsWithdrawal.id.desc())
        .limit(limit)
    )
    return tuple(rows.all())


async def create_creator_stars_withdrawal(
    session: AsyncSession,
    telegram_id: int,
    *,
    telegram_username: str | None = None,
) -> CreatorStarsWithdrawal:
    """Reserve immediately available Stars earnings and create one idempotent provider request."""
    if not creator_withdrawals_enabled():
        raise ValueError("Вывод Stars сейчас недоступен. Проверьте настройки начислений и выплат.")
    minimum_stars = get_minimum_creator_payout_stars()
    if not isinstance(telegram_id, int) or isinstance(telegram_id, bool) or telegram_id <= 0:
        raise ValueError("Некорректный Telegram ID")

    user = await session.scalar(
        select(User)
        .where(User.telegram_id == telegram_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise ValueError("Пользователь не найден.")
    if user.is_blocked or user.role == "admin":
        raise ValueError("Этот аккаунт не может получать выплаты.")
    profile = await session.scalar(
        select(CreatorProfile).where(CreatorProfile.user_id == user.id)
    )
    if (
        profile is None
        or profile.moderation_status != "approved"
        or not profile.has_approved_version
    ):
        raise ValueError("Для вывода нужно иметь одобренную анкету автора.")

    username_source = user.username if telegram_username is None else telegram_username
    username = normalize_telegram_username(username_source or "")
    active = await session.scalar(
        select(CreatorStarsWithdrawal.id).where(
            CreatorStarsWithdrawal.user_id == user.id,
            CreatorStarsWithdrawal.status.in_(ACTIVE_WITHDRAWAL_STATUSES),
        ).limit(1)
    )
    if active:
        raise ValueError("У вас уже есть незавершённая выплата.")

    now = datetime.now(timezone.utc)
    # Read eligible rows in keyset-paginated batches. A fixed LIMIT can
    # incorrectly hide later earnings when an author has more than that many
    # small but still-positive entries; loading the whole ledger is also
    # unnecessary because a single request is capped at MAX_CREATOR_PAYOUT_STARS.
    entries: list[CreatorEarningEntry] = []
    available = 0
    cursor_available_at: datetime | None = None
    cursor_entry_id: int | None = None
    max_reservable_milli = MAX_CREATOR_PAYOUT_STARS * MILLI_STARS
    while available < max_reservable_milli:
        query = select(CreatorEarningEntry).where(
            CreatorEarningEntry.creator_user_id == user.id,
            CreatorEarningEntry.available_at <= now,
            CreatorEarningEntry.share_stars_milli
            > CreatorEarningEntry.reserved_stars_milli
            + CreatorEarningEntry.settled_stars_milli,
        )
        if cursor_available_at is not None and cursor_entry_id is not None:
            query = query.where(
                or_(
                    CreatorEarningEntry.available_at > cursor_available_at,
                    and_(
                        CreatorEarningEntry.available_at == cursor_available_at,
                        CreatorEarningEntry.id > cursor_entry_id,
                    ),
                )
            )
        batch = list((await session.scalars(
            query
            .order_by(CreatorEarningEntry.available_at, CreatorEarningEntry.id)
            .limit(PAYOUT_EARNING_BATCH_SIZE)
            .with_for_update()
        )).all())
        if not batch:
            break

        entries.extend(batch)
        for entry in batch:
            available += max(
                0,
                int(entry.share_stars_milli)
                - int(entry.reserved_stars_milli)
                - int(entry.settled_stars_milli),
            )
            if available >= max_reservable_milli:
                break

        last_entry = batch[-1]
        cursor_available_at = last_entry.available_at
        cursor_entry_id = last_entry.id
        if len(batch) < PAYOUT_EARNING_BATCH_SIZE:
            break
    amount_stars = min(MAX_CREATOR_PAYOUT_STARS, available // MILLI_STARS)
    if amount_stars < minimum_stars:
        raise ValueError(
            f"Минимальный вывод — {minimum_stars} Stars. "
            f"Сейчас доступно {available / MILLI_STARS:.3f} Stars."
        )

    request = CreatorStarsWithdrawal(
        user_id=user.id,
        amount_stars=amount_stars,
        destination_username=username,
        status="pending",
        idempotency_key=f"creator-stars-withdrawal:{uuid.uuid4().hex}",
    )
    session.add(request)
    await session.flush()

    reserve_left = amount_stars * MILLI_STARS
    for entry in entries:
        room = max(
            0,
            int(entry.share_stars_milli)
            - int(entry.reserved_stars_milli)
            - int(entry.settled_stars_milli),
        )
        take = min(room, reserve_left)
        if take:
            entry.reserved_stars_milli += take
            session.add(CreatorStarsWithdrawalItem(
                withdrawal_id=request.id,
                earning_entry_id=entry.id,
                amount_milli_stars=take,
            ))
            reserve_left -= take
        if reserve_left == 0:
            break

    if reserve_left:
        raise ValueError("Не удалось зарезервировать весь баланс. Повторите запрос.")
    await session.flush()
    return request


async def _finish_withdrawal(
    session: AsyncSession,
    request: CreatorStarsWithdrawal,
    *,
    paid: bool,
) -> None:
    items = list((await session.scalars(
        select(CreatorStarsWithdrawalItem).where(
            CreatorStarsWithdrawalItem.withdrawal_id == request.id
        )
    )).all())
    for item in items:
        entry = await session.scalar(
            select(CreatorEarningEntry)
            .where(CreatorEarningEntry.id == item.earning_entry_id)
            .with_for_update()
        )
        if entry is None:
            raise RuntimeError("Creator earning row is missing from payout reservation")
        amount = int(item.amount_milli_stars)
        if entry.reserved_stars_milli < amount:
            raise RuntimeError("Creator earning reservation is inconsistent")
        entry.reserved_stars_milli -= amount
        if paid:
            entry.settled_stars_milli += amount
    request.status = "paid" if paid else "refunded"
    request.processed_at = datetime.now(timezone.utc)
    request.last_error_code = None


async def reconcile_creator_stars_withdrawal(withdrawal_id: int) -> None:
    """Create or poll one TgSuperstars order without holding a DB lock over HTTP."""
    from app.db import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        request = await session.scalar(
            select(CreatorStarsWithdrawal)
            .where(CreatorStarsWithdrawal.id == withdrawal_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if request is None or request.status not in {"pending", "processing", "manual_review"}:
            return
        provider_order_id = request.provider_order_id
        if request.status == "manual_review" and not provider_order_id:
            return
        amount_stars = int(request.amount_stars)
        destination = request.destination_username
        idempotency_key = request.idempotency_key
        request.attempt_count += 1
        attempt_number = request.attempt_count
        await session.commit()

    provider = get_payout_provider()
    try:
        if provider_order_id:
            result = await provider.get_transfer(provider_order_id)
        else:
            result = await provider.create_transfer(
                amount_minor=amount_stars,
                currency="XTR",
                destination=destination,
                idempotency_key=idempotency_key,
                skip_recipient_validation=attempt_number > 1,
            )
    except PayoutProviderError as exc:
        async with AsyncSessionLocal() as session:
            request = await session.scalar(
                select(CreatorStarsWithdrawal)
                .where(CreatorStarsWithdrawal.id == withdrawal_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if request is None or request.status not in {"pending", "processing", "manual_review"}:
                return
            request.last_error_code = (exc.code or "provider_error")[:64]
            if provider_error_confirms_no_order_created(exc.code):
                # The provider confirms that no order/debit was created.
                await _finish_withdrawal(session, request, paid=False)
                request.last_error_code = (exc.code or "provider_rejected")[:64]
            elif not exc.retryable:
                # A non-retryable response can still be ambiguous if the
                # provider accepted the order before the connection failed.
                # Preserve the reserve and require an operator to verify the
                # order in the provider dashboard before resolving it.
                request.status = "manual_review"
            await session.commit()
        return

    async with AsyncSessionLocal() as session:
        request = await session.scalar(
            select(CreatorStarsWithdrawal)
            .where(CreatorStarsWithdrawal.id == withdrawal_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if request is None or request.status not in {"pending", "processing", "manual_review"}:
            return
        request.provider_order_id = result.provider_transfer_id
        request.last_error_code = None
        if result.status == "paid":
            await _finish_withdrawal(session, request, paid=True)
        elif result.status == "refunded":
            await _finish_withdrawal(session, request, paid=False)
        elif result.status == "manual_review":
            request.status = "manual_review"
            raw_status = (result.raw_status or "manual_review").lower()
            request.last_error_code = f"provider_{raw_status}"[:64]
        elif result.status == "processing":
            request.status = "processing"
        else:
            request.status = "manual_review"
            request.last_error_code = "unknown_provider_status"
        await session.commit()


async def run_creator_stars_payout_scheduler() -> None:
    """Poll pending/processing provider orders; retries reuse the same idempotency key."""
    from app.db import AsyncSessionLocal

    while True:
        try:
            if payouts_enabled():
                async with AsyncSessionLocal() as session:
                    ids = list((await session.scalars(
                        select(CreatorStarsWithdrawal.id)
                        .where(or_(
                            CreatorStarsWithdrawal.status.in_(("pending", "processing")),
                            (
                                (CreatorStarsWithdrawal.status == "manual_review")
                                & CreatorStarsWithdrawal.provider_order_id.is_not(None)
                            ),
                        ))
                        .order_by(CreatorStarsWithdrawal.created_at, CreatorStarsWithdrawal.id)
                        .limit(20)
                    )).all())
                for withdrawal_id in ids:
                    try:
                        await reconcile_creator_stars_withdrawal(withdrawal_id)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "Could not reconcile creator Stars withdrawal %s",
                            withdrawal_id,
                        )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Creator Stars payout scheduler failed")
        await asyncio.sleep(60)
