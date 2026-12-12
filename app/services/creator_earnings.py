"""Read-only creator financial reporting and dry-run share calculations.

This module deliberately does not mutate balances, create withdrawal requests,
or initiate provider transfers. All monetary facts are read from persisted rows.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any

from sqlalchemy import BigInteger, String, case, cast, func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AuthorBundlePurchase,
    CreatorCollectionPurchase,
    CreatorContactPurchase,
    CreatorEarningEntry,
    Transaction,
    User,
    VideoCircle,
)
from app.models.creator_withdrawal import CreatorWithdrawal
from app.services.payouts import payouts_enabled


MAX_HISTORY_PAGE_SIZE = 50
MAX_HISTORY_OFFSET = 1_000_000
APPROVAL_REWARD_KEY_PREFIX = "circle-approval-reward:"
LEGACY_APPROVAL_REWARD_KEY_PREFIX = "circle_approval_reward:"
WITHDRAWABLE_TRANSACTION_TYPE_PREFIX = "withdrawable_"


class CreatorEarningsNotFound(LookupError):
    """Raised when the requested creator account does not exist."""


@dataclass(frozen=True, slots=True)
class PurchaseTotals:
    count: int = 0
    gross_cc: int = 0
    platform_commission_cc: int = 0
    creator_share_cc: int = 0


@dataclass(frozen=True, slots=True)
class CreatorEarningsReport:
    creator_user_id: int
    approved_circles: int
    approval_bonus_count: int
    approval_bonus_cc: int
    bundle_sales: PurchaseTotals
    contact_openings: PurchaseTotals
    regular_balance_cc: int
    legacy_vc_balance: int
    payouts_enabled: bool


@dataclass(frozen=True, slots=True)
class SharePreview:
    gross_cc: int
    share_percent: Decimal | None
    estimated_creator_share_cc: int | None
    configured: bool
    dry_run: bool = True
    applied_to_balance: bool = False


@dataclass(frozen=True, slots=True)
class EarningsHistoryEntry:
    id: int
    kind: str
    created_at: datetime
    amount: int
    currency: str
    creator_amount: int
    commission_amount: int
    status: str
    description: str


@dataclass(frozen=True, slots=True)
class EarningsHistoryPage:
    items: tuple[EarningsHistoryEntry, ...]
    offset: int
    limit: int
    has_next: bool


def preview_future_creator_share(
    gross_cc: int,
    share_percent: Decimal | int | float | str | None = None,
) -> SharePreview:
    """Calculate a hypothetical share without storing settings or crediting it.

    A percentage is intentionally not configured in this service. Supplying a
    percentage is only a caller-requested scenario for a dry run; it is never
    treated as the project's approved rate.
    """
    if not isinstance(gross_cc, int) or isinstance(gross_cc, bool) or gross_cc < 0:
        raise ValueError("Оборот должен быть неотрицательным целым числом CC")

    if share_percent is None:
        return SharePreview(
            gross_cc=gross_cc,
            share_percent=None,
            estimated_creator_share_cc=None,
            configured=False,
        )

    if isinstance(share_percent, bool):
        raise ValueError("Процент должен быть числом от 0 до 100")
    try:
        percent = Decimal(str(share_percent))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Процент должен быть числом от 0 до 100") from exc
    if not percent.is_finite() or percent < 0 or percent > 100:
        raise ValueError("Процент должен быть числом от 0 до 100")

    estimate = int(
        (Decimal(gross_cc) * percent / Decimal(100)).to_integral_value(
            rounding=ROUND_DOWN
        )
    )
    return SharePreview(
        gross_cc=gross_cc,
        share_percent=percent,
        estimated_creator_share_cc=estimate,
        configured=False,
        dry_run=True,
        applied_to_balance=False,
    )


def _totals_from_row(row: Any) -> PurchaseTotals:
    return PurchaseTotals(
        count=int(row[0] or 0),
        gross_cc=int(row[1] or 0),
        platform_commission_cc=int(row[2] or 0),
        creator_share_cc=int(row[3] or 0),
    )


async def _read_scalar(session: AsyncSession, statement: Any) -> Any:
    """Execute a scalar read without triggering autoflush of unrelated pending writes."""
    return await session.scalar(statement.execution_options(autoflush=False))


async def _read_execute(session: AsyncSession, statement: Any) -> Any:
    """Execute a read without triggering autoflush of unrelated pending writes."""
    return await session.execute(statement.execution_options(autoflush=False))


async def _purchase_totals(session: AsyncSession, statement: Any) -> PurchaseTotals:
    return _totals_from_row((await _read_execute(session, statement)).one())


async def get_creator_earnings(
    session: AsyncSession,
    creator_user_id: int,
) -> CreatorEarningsReport:
    """Return a creator's read-only summary, scoped to their internal user ID."""
    if not isinstance(creator_user_id, int) or isinstance(creator_user_id, bool) or creator_user_id <= 0:
        raise ValueError("Некорректный ID автора")

    # Read balance columns from PostgreSQL rather than a potentially dirty
    # ORM identity-map object supplied by a caller. The reporting path must
    # reflect persisted balances and must not flush pending caller changes.
    balance_row = (
        await _read_execute(
            session,
            select(User.balance, User.withdrawable_balance).where(
                User.id == creator_user_id
            ),
        )
    ).one_or_none()
    if balance_row is None:
        raise CreatorEarningsNotFound("Профиль автора не найден")

    approved_circles = int(
        await _read_scalar(
            session,
            select(func.count(VideoCircle.id)).where(
                VideoCircle.author_id == creator_user_id,
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
        or 0
    )

    # The unique idempotency key is the source of truth for an approval bonus.
    # Do not infer a payment from a circle's status alone.
    # Current main writes the hyphenated key. Also recognize the underscore
    # form documented in issue #91 so old rows, if present, remain visible.
    reward_key_matches = or_(
        func.substr(
            Transaction.idempotency_key, 1, len(APPROVAL_REWARD_KEY_PREFIX)
        ) == APPROVAL_REWARD_KEY_PREFIX,
        func.substr(
            Transaction.idempotency_key, 1, len(LEGACY_APPROVAL_REWARD_KEY_PREFIX)
        ) == LEGACY_APPROVAL_REWARD_KEY_PREFIX,
    )
    reward_row = (
        await _read_execute(
            session,
            select(
                func.count(Transaction.id),
                func.coalesce(func.sum(Transaction.amount), 0),
            ).where(
                Transaction.user_id == creator_user_id,
                Transaction.type == "circle_approval_reward",
                reward_key_matches,
                Transaction.amount > 0,
            )
        )
    ).one()
    approval_bonus_count = int(reward_row[0] or 0)
    approval_bonus_cc = int(reward_row[1] or 0)

    legacy_bundle_totals = await _purchase_totals(
        session,
        select(
            func.count(CreatorCollectionPurchase.id),
            func.coalesce(func.sum(CreatorCollectionPurchase.amount), 0),
            func.coalesce(func.sum(CreatorCollectionPurchase.commission_amount), 0),
            func.coalesce(func.sum(CreatorCollectionPurchase.creator_amount), 0),
        ).where(CreatorCollectionPurchase.author_id == creator_user_id),
    )
    current_bundle_totals = await _purchase_totals(
        session,
        select(
            func.count(AuthorBundlePurchase.id),
            func.coalesce(func.sum(AuthorBundlePurchase.amount), 0),
            func.coalesce(func.sum(AuthorBundlePurchase.commission_amount), 0),
            func.coalesce(func.sum(AuthorBundlePurchase.creator_amount), 0),
        ).where(AuthorBundlePurchase.author_id == creator_user_id),
    )
    contact_totals = await _purchase_totals(
        session,
        select(
            func.count(CreatorContactPurchase.id),
            func.coalesce(func.sum(CreatorContactPurchase.amount), 0),
            func.coalesce(func.sum(CreatorContactPurchase.commission_amount), 0),
            func.coalesce(func.sum(CreatorContactPurchase.creator_amount), 0),
        ).where(CreatorContactPurchase.author_id == creator_user_id),
    )

    return CreatorEarningsReport(
        creator_user_id=creator_user_id,
        approved_circles=approved_circles,
        approval_bonus_count=approval_bonus_count,
        approval_bonus_cc=approval_bonus_cc,
        bundle_sales=PurchaseTotals(
            count=legacy_bundle_totals.count + current_bundle_totals.count,
            gross_cc=legacy_bundle_totals.gross_cc + current_bundle_totals.gross_cc,
            platform_commission_cc=(
                legacy_bundle_totals.platform_commission_cc
                + current_bundle_totals.platform_commission_cc
            ),
            creator_share_cc=(
                legacy_bundle_totals.creator_share_cc
                + current_bundle_totals.creator_share_cc
            ),
        ),
        contact_openings=contact_totals,
        regular_balance_cc=int(balance_row[0] or 0),
        legacy_vc_balance=int(balance_row[1] or 0),
        payouts_enabled=payouts_enabled(),
    )


def _history_selects(creator_user_id: int) -> list[Any]:
    zero = literal(0, type_=BigInteger())
    cc = literal("CC", type_=String(2))
    vc = literal("VC", type_=String(2))

    legacy_vc_transaction_type = or_(
        Transaction.type.in_(("creator_withdrawal_reserved", "creator_withdrawal_refund")),
        func.substr(
            Transaction.type, 1, len(WITHDRAWABLE_TRANSACTION_TYPE_PREFIX)
        ) == WITHDRAWABLE_TRANSACTION_TYPE_PREFIX,
    )
    # The transactions table has no currency column. The existing
    # credit_withdrawable_balance helper's tested legacy type convention is
    # "withdrawable_*"; withdrawal reservations/refunds use explicit types.
    transaction_rows = select(
        literal("transaction", type_=String(24)).label("kind"),
        literal(0, type_=BigInteger()).label("source_order"),
        cast(Transaction.id, BigInteger).label("id"),
        Transaction.created_at.label("created_at"),
        cast(Transaction.amount, BigInteger).label("amount"),
        case(
            (legacy_vc_transaction_type, vc),
            else_=cc,
        ).label("currency"),
        zero.label("creator_amount"),
        zero.label("commission_amount"),
        Transaction.type.label("status"),
        func.coalesce(Transaction.description, literal("", type_=String())).label("description"),
    ).where(Transaction.user_id == creator_user_id)

    legacy_bundle_rows = select(
        literal("bundle_sale", type_=String(24)).label("kind"),
        literal(1, type_=BigInteger()).label("source_order"),
        cast(CreatorCollectionPurchase.id, BigInteger).label("id"),
        CreatorCollectionPurchase.created_at.label("created_at"),
        cast(CreatorCollectionPurchase.amount, BigInteger).label("amount"),
        cc.label("currency"),
        cast(CreatorCollectionPurchase.creator_amount, BigInteger).label("creator_amount"),
        cast(CreatorCollectionPurchase.commission_amount, BigInteger).label("commission_amount"),
        literal("completed", type_=String(32)).label("status"),
        literal("Продажа полного набора", type_=String()).label("description"),
    ).where(CreatorCollectionPurchase.author_id == creator_user_id)

    current_bundle_rows = select(
        literal("bundle_sale", type_=String(24)).label("kind"),
        literal(2, type_=BigInteger()).label("source_order"),
        cast(AuthorBundlePurchase.id, BigInteger).label("id"),
        AuthorBundlePurchase.created_at.label("created_at"),
        cast(AuthorBundlePurchase.amount, BigInteger).label("amount"),
        cc.label("currency"),
        cast(AuthorBundlePurchase.creator_amount, BigInteger).label("creator_amount"),
        cast(AuthorBundlePurchase.commission_amount, BigInteger).label("commission_amount"),
        literal("completed", type_=String(32)).label("status"),
        literal("Продажа набора", type_=String()).label("description"),
    ).where(AuthorBundlePurchase.author_id == creator_user_id)

    contact_rows = select(
        literal("contact_sale", type_=String(24)).label("kind"),
        literal(3, type_=BigInteger()).label("source_order"),
        cast(CreatorContactPurchase.id, BigInteger).label("id"),
        CreatorContactPurchase.created_at.label("created_at"),
        cast(CreatorContactPurchase.amount, BigInteger).label("amount"),
        cc.label("currency"),
        cast(CreatorContactPurchase.creator_amount, BigInteger).label("creator_amount"),
        cast(CreatorContactPurchase.commission_amount, BigInteger).label("commission_amount"),
        literal("completed", type_=String(32)).label("status"),
        literal("Открытие контакта автора", type_=String()).label("description"),
    ).where(CreatorContactPurchase.author_id == creator_user_id)

    # Stars-backed earnings are a separate ledger from CC purchase totals.
    # Expose only the creator's own share and its payout accounting state; never
    # include buyer identifiers, provider keys, usernames or payout destinations.
    earning_source_description = case(
        (CreatorEarningEntry.source_type == "feed_view",
            func.concat(literal("Доля с платного просмотра кружка #"), cast(CreatorEarningEntry.source_id, String))),
        (CreatorEarningEntry.source_type == "author_bundle",
            func.concat(literal("Доля с продажи коллекции #"), cast(CreatorEarningEntry.source_id, String))),
        (CreatorEarningEntry.source_type == "contact_purchase",
            func.concat(literal("Доля с открытия контакта #"), cast(CreatorEarningEntry.source_id, String))),
        else_=literal("Начисление авторской доли", type_=String()),
    )
    earning_status = case(
        (CreatorEarningEntry.available_at <= datetime.now(timezone.utc), literal("available")),
        else_=literal("pending"),
    )
    creator_earning_rows = select(
        literal("creator_earning", type_=String(24)).label("kind"),
        literal(4, type_=BigInteger()).label("source_order"),
        cast(CreatorEarningEntry.id, BigInteger).label("id"),
        CreatorEarningEntry.created_at.label("created_at"),
        cast(CreatorEarningEntry.share_stars_milli, BigInteger).label("amount"),
        literal("milli-Stars", type_=String(16)).label("currency"),
        cast(CreatorEarningEntry.reserved_stars_milli, BigInteger).label("creator_amount"),
        cast(CreatorEarningEntry.settled_stars_milli, BigInteger).label("commission_amount"),
        earning_status.label("status"),
        earning_source_description.label("description"),
    ).where(CreatorEarningEntry.creator_user_id == creator_user_id)

    # Only non-sensitive legacy withdrawal fields are selected. In particular,
    # payout_details and provider credentials never enter the reporting query.
    withdrawal_rows = select(
        literal("withdrawal", type_=String(24)).label("kind"),
        literal(5, type_=BigInteger()).label("source_order"),
        cast(CreatorWithdrawal.id, BigInteger).label("id"),
        CreatorWithdrawal.created_at.label("created_at"),
        cast(CreatorWithdrawal.amount_vc, BigInteger).label("amount"),
        vc.label("currency"),
        zero.label("creator_amount"),
        zero.label("commission_amount"),
        CreatorWithdrawal.status.label("status"),
        literal("Старая заявка на вывод VC", type_=String()).label("description"),
    ).where(CreatorWithdrawal.user_id == creator_user_id)

    return [
        transaction_rows,
        legacy_bundle_rows,
        current_bundle_rows,
        contact_rows,
        creator_earning_rows,
        withdrawal_rows,
    ]


async def get_creator_earnings_history(
    session: AsyncSession,
    creator_user_id: int,
    *,
    offset: int = 0,
    limit: int = 10,
) -> EarningsHistoryPage:
    """Return an owner-scoped, globally ordered, paginated history without payout secrets."""
    if not isinstance(creator_user_id, int) or isinstance(creator_user_id, bool) or creator_user_id <= 0:
        raise ValueError("Некорректный ID автора")
    if not isinstance(offset, int) or isinstance(offset, bool) or not 0 <= offset <= MAX_HISTORY_OFFSET:
        raise ValueError("Некорректное смещение истории")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_HISTORY_PAGE_SIZE:
        raise ValueError(f"Размер страницы должен быть от 1 до {MAX_HISTORY_PAGE_SIZE}")

    history = union_all(*_history_selects(creator_user_id)).subquery("creator_earnings_history")
    statement = (
        select(history)
        .order_by(
            history.c.created_at.desc(),
            history.c.source_order.asc(),
            history.c.kind.asc(),
            history.c.id.desc(),
        )
        .offset(offset)
        .limit(limit + 1)
    )
    rows = (await _read_execute(session, statement)).mappings().all()
    has_next = len(rows) > limit and offset + limit <= MAX_HISTORY_OFFSET
    visible_rows = rows[:limit]
    items = tuple(
        EarningsHistoryEntry(
            id=int(row["id"]),
            kind=str(row["kind"]),
            created_at=row["created_at"],
            amount=int(row["amount"] or 0),
            currency=str(row["currency"]),
            creator_amount=int(row["creator_amount"] or 0),
            commission_amount=int(row["commission_amount"] or 0),
            status=str(row["status"]),
            description=str(row["description"] or ""),
        )
        for row in visible_rows
    )
    return EarningsHistoryPage(items=items, offset=offset, limit=limit, has_next=has_next)
