import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment import Payment
from app.models.coin_check import CoinCheckRedemption
from app.models.creator_revenue import PaidCoinLot, PaidCoinSpend
from app.models.premium import PremiumSubscription
from app.models.promotion import FirstPurchaseBonusGrant, FirstPurchaseCampaign
from app.models.transaction import Transaction
from app.models.user import User
from app.models.creator_profile import CreatorProfile
from app.models.videocircle import VideoCircle
from app.models.videocircle_purchase import VideoCirclePurchase
from app.models.viewrecord import ViewRecord
from app.services.star_pricing import (
    COIN_PACKS,
    DEFAULT_STAR_PRICES,
    LEGACY_COIN_PACKS,
    coin_pack_amount_from_token,
)


# Prices are in Telegram Stars; values are the Circles Coin credited to the buyer.
STAR_PACKS: dict[str, tuple[int, int]] = {
    pack_id: (DEFAULT_STAR_PRICES[f"coins:{pack_id}"], coins)
    for pack_id, coins in {**LEGACY_COIN_PACKS, **COIN_PACKS}.items()
}
PLATFORM_COMMISSION_PERCENT = 20

MAX_BALANCE = 2**63 - 1
MIN_BALANCE = -(2**63)
DEFAULT_FEED_VIEW_COST_CC = 1
REFUND_RECONCILIATION_DELAY = timedelta(minutes=5)


def configured_first_purchase_bonus() -> dict:
    raw_enabled = os.getenv("FIRST_PURCHASE_BONUS_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
    try:
        percent = int(os.getenv("FIRST_PURCHASE_BONUS_PERCENT", "100"))
        hours = int(os.getenv("FIRST_PURCHASE_BONUS_HOURS", "24"))
    except ValueError as exc:
        raise ValueError("Некорректная настройка бонуса первой покупки") from exc
    if percent < 0 or percent > 1000 or hours < 1 or hours > 720:
        raise ValueError("Некорректная настройка бонуса первой покупки")
    return {"enabled": raw_enabled, "percent": percent, "hours": hours}


def first_purchase_bonus_preview(base_amount: int) -> dict:
    if not isinstance(base_amount, int) or isinstance(base_amount, bool) or base_amount < 0:
        raise ValueError("Некорректная сумма покупки")
    config = configured_first_purchase_bonus()
    if not config["enabled"]:
        return {"enabled": False, "bonus": 0, "total": base_amount, "hours": config["hours"]}
    bonus = base_amount * config["percent"] // 100
    return {"enabled": True, "bonus": bonus, "total": base_amount + bonus, "hours": config["hours"]}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def premium_is_active(user: User, now: datetime | None = None) -> bool:
    if not getattr(user, "is_premium", False):
        return False
    premium_until = getattr(user, "premium_until", None)
    if premium_until is None:
        return True

    now = now or datetime.now(timezone.utc)
    if _utc(premium_until) <= _utc(now):
        user.is_premium = False
        return False
    return True


async def _lock_user(session: AsyncSession, user: User) -> User:
    locked_user = await session.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return locked_user or user


async def lock_user_balances(
    session: AsyncSession,
    user_ids: tuple[int, ...] | list[int],
) -> list[User]:
    ordered_ids = sorted(set(user_ids))
    if not ordered_ids:
        return []
    return list(
        await session.scalars(
            select(User)
            .where(User.id.in_(ordered_ids))
            .order_by(User.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


async def _expire_user_coin_check_credits(
    session: AsyncSession,
    user: User,
    now: datetime,
) -> int:
    """Expire only the unspent remainder of this user's promotional check lots."""
    lots = list((await session.scalars(
        select(CoinCheckRedemption)
        .where(
            CoinCheckRedemption.user_id == user.id,
            CoinCheckRedemption.expires_at <= now,
            CoinCheckRedemption.remaining_amount > 0,
        )
        .order_by(CoinCheckRedemption.expires_at, CoinCheckRedemption.id)
        .with_for_update()
    )).all())
    paid_lots = list((await session.scalars(
        select(PaidCoinLot).where(
            PaidCoinLot.user_id == user.id,
            PaidCoinLot.remaining_cc > 0,
        )
    )).all())
    protected_paid_cc = sum(int(lot.remaining_cc) for lot in paid_lots)
    available = max(0, user.balance - protected_paid_cc)
    expired_total = 0
    for lot in lots:
        lot_amount = int(lot.remaining_amount)
        lot.remaining_amount = 0
        expired = min(lot_amount, max(0, available - expired_total))
        if expired:
            session.add(Transaction(
                user_id=user.id,
                amount=-expired,
                type="coin_check_expired",
                description=f"Сгорание остатка промо-чека #{lot.coin_check_id}",
                idempotency_key=f"coin-check-expiry:{lot.id}",
            ))
            expired_total += expired
    if expired_total:
        user.balance -= expired_total
        await session.flush()
    return expired_total


async def expire_due_coin_check_credits(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    batch_size: int = 500,
) -> int:
    """Expire a bounded batch of due promotional check balances."""
    now = _utc(now or datetime.now(timezone.utc))
    user_ids = list((await session.scalars(
        select(CoinCheckRedemption.user_id)
        .where(
            CoinCheckRedemption.expires_at <= now,
            CoinCheckRedemption.remaining_amount > 0,
        )
        .order_by(CoinCheckRedemption.expires_at, CoinCheckRedemption.id)
        .limit(max(1, min(int(batch_size), 5000)))
    )).all())
    expired = 0
    for user_id in dict.fromkeys(user_ids):
        user = await session.scalar(
            select(User).where(User.id == user_id).with_for_update()
        )
        if user is not None:
            expired += await _expire_user_coin_check_credits(session, user, now)
    return expired


async def _consume_active_coin_check_credits(
    session: AsyncSession,
    user: User,
    amount: int,
    now: datetime,
    *,
    only_after_permanent: bool = False,
) -> None:
    """Reduce active check lots in expiry order, optionally after permanent balance."""
    lots = (await session.scalars(
        select(CoinCheckRedemption)
        .where(
            CoinCheckRedemption.user_id == user.id,
            CoinCheckRedemption.expires_at > now,
            CoinCheckRedemption.remaining_amount > 0,
        )
        .order_by(CoinCheckRedemption.expires_at, CoinCheckRedemption.id)
        .with_for_update()
    )).all()

    remaining_to_consume = amount
    if only_after_permanent:
        # Payment refunds reverse purchased/permanent funds first. Only the part
        # of a refund that exceeds the non-check balance should claw back check
        # rewards; otherwise a refund could burn a user's unrelated promo coins.
        active_check_balance = sum(int(lot.remaining_amount) for lot in lots)
        permanent_balance = max(0, int(user.balance) - active_check_balance)
        remaining_to_consume = max(0, amount - permanent_balance)

    for lot in lots:
        consumed = min(int(lot.remaining_amount), remaining_to_consume)
        if consumed:
            lot.remaining_amount -= consumed
            remaining_to_consume -= consumed
        if remaining_to_consume == 0:
            break


async def change_balance(
    session: AsyncSession,
    user: User,
    amount: int,
    kind: str,
    description: str,
    idempotency_key: str | None = None,
    *,
    allow_negative: bool = False,
    reversal_payment_id: int | None = None,
) -> Transaction:
    """Change spendable CC while preserving the source of paid coin balances.

    Promotional and historical balances are spent first. Only the exact paid
    CC portion creates PaidCoinSpend rows that can later generate creator Stars.
    """
    if not isinstance(amount, int) or isinstance(amount, bool):
        raise ValueError("Сумма должна быть целым числом")
    if reversal_payment_id is not None and (amount >= 0 or not allow_negative):
        raise ValueError("Некорректный возврат оплаченного пакета")

    user = await _lock_user(session, user)
    if idempotency_key:
        existing = await session.scalar(
            select(Transaction).where(Transaction.idempotency_key == idempotency_key)
        )
        if existing:
            if (
                existing.user_id != user.id
                or existing.amount != amount
                or existing.type != kind
            ):
                raise ValueError("Ключ идемпотентности уже использован для другой операции")
            return existing

    if (
        amount < 0
        and reversal_payment_id is None
        and kind != "first_purchase_bonus_refund"
    ):
        pending_refund = await session.scalar(
            select(Payment)
            .where(
                Payment.user_id == user.id,
                Payment.kind == "currency_pack",
                Payment.status.in_(("refund_pending", "refund_confirmed")),
                Payment.refunded_at.is_(None),
            )
            .limit(1)
        )
        if pending_refund is not None:
            raise ValueError(
                "Списание CC временно остановлено: возврат Stars ожидает сверки."
            )

    if amount < MIN_BALANCE or amount > MAX_BALANCE:
        raise ValueError("Сумма выходит за пределы хранения Circles Coin")

    now = datetime.now(timezone.utc)
    if reversal_payment_id is not None:
        lot = await session.scalar(
            select(PaidCoinLot)
            .where(
                PaidCoinLot.payment_id == reversal_payment_id,
                PaidCoinLot.user_id == user.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        other_lots = list((await session.scalars(
            select(PaidCoinLot)
            .where(
                PaidCoinLot.user_id == user.id,
                PaidCoinLot.remaining_cc > 0,
                PaidCoinLot.id != (lot.id if lot else -1),
            )
            .with_for_update()
        )).all())
        other_paid_cc = sum(int(item.remaining_cc) for item in other_lots)
        new_balance = user.balance + amount

        if lot is not None:
            if lot.remaining_cc != lot.total_cc:
                raise ValueError(
                    "Пакет уже частично потрачен. Автоматический возврат остановлен "
                    "для ручной финансовой сверки."
                )
            if new_balance < other_paid_cc or new_balance < 0:
                raise ValueError(
                    "Возврат затронет другие оплаченные монеты. Нужна ручная сверка."
                )
            lot.remaining_cc = 0
            lot.remaining_stars_milli = 0
            user.balance = new_balance
            transaction = Transaction(
                user_id=user.id,
                amount=amount,
                type=kind,
                description=description,
                idempotency_key=idempotency_key,
            )
            session.add(transaction)
            await session.flush()
            return transaction

        # A legacy payment has no paid-coin lot. It may be refunded automatically
        # only when no post-ledger paid balance exists that could be debited by it.
        if other_paid_cc:
            raise ValueError(
                "Старый платёж нельзя автоматически вернуть после новых пополнений. "
                "Нужна ручная финансовая сверка."
            )

    if amount < 0:
        await _expire_user_coin_check_credits(session, user, now)

    new_balance = user.balance + amount
    if new_balance < 0 and not allow_negative:
        raise ValueError("Недостаточно Circles Coin")
    if new_balance < MIN_BALANCE or new_balance > MAX_BALANCE:
        raise ValueError("Баланс выходит за пределы хранения Circles Coin")

    paid_lots: list[PaidCoinLot] = []
    paid_balance_cc = 0
    paid_to_spend = 0
    bonus_to_consume = 0
    if amount < 0:
        paid_lots = list((await session.scalars(
            select(PaidCoinLot)
            .where(
                PaidCoinLot.user_id == user.id,
                PaidCoinLot.remaining_cc > 0,
            )
            .order_by(PaidCoinLot.created_at, PaidCoinLot.id)
            .with_for_update()
        )).all())
        paid_balance_cc = sum(int(lot.remaining_cc) for lot in paid_lots)

        if allow_negative:
            # Promo refunds/adjustments may not consume cash-backed CC lots.
            if paid_balance_cc > 0 and new_balance < paid_balance_cc:
                raise ValueError(
                    "Операция затронет другие оплаченные CC. Автоматический возврат остановлен "
                    "для ручной финансовой сверки."
                )
            await _consume_active_coin_check_credits(
                session,
                user,
                -amount,
                now,
                only_after_permanent=True,
            )
        else:
            bonus_available = max(0, int(user.balance) - paid_balance_cc)
            bonus_to_consume = min(-amount, bonus_available)
            paid_to_spend = max(0, -amount - bonus_available)
            if paid_to_spend > paid_balance_cc:
                raise ValueError("Недостаточно Circles Coin")
            if bonus_to_consume:
                await _consume_active_coin_check_credits(
                    session,
                    user,
                    bonus_to_consume,
                    now,
                )

    user.balance = new_balance
    transaction = Transaction(
        user_id=user.id,
        amount=amount,
        type=kind,
        description=description,
        idempotency_key=idempotency_key,
    )
    session.add(transaction)
    await session.flush()

    remaining_to_spend = paid_to_spend
    for lot in paid_lots:
        if remaining_to_spend <= 0:
            break
        lot_cc_before = int(lot.remaining_cc)
        lot_stars_before = int(lot.remaining_stars_milli)
        cc_spent = min(lot_cc_before, remaining_to_spend)
        if cc_spent == lot_cc_before:
            stars_spent = lot_stars_before
        else:
            stars_spent = lot_stars_before * cc_spent // lot_cc_before
        if cc_spent and stars_spent:
            lot.remaining_cc = lot_cc_before - cc_spent
            lot.remaining_stars_milli = lot_stars_before - stars_spent
            session.add(PaidCoinSpend(
                transaction_id=transaction.id,
                lot_id=lot.id,
                paid_cc=cc_spent,
                paid_stars_milli=stars_spent,
            ))
        remaining_to_spend -= cc_spent

    if remaining_to_spend:
        raise RuntimeError("Paid CC ledger could not cover the spend it reserved")
    await session.flush()
    return transaction

async def credit_withdrawable_balance(
    session: AsyncSession,
    user: User,
    amount: int,
    kind: str,
    description: str,
    idempotency_key: str,
) -> Transaction:
    """Credit creator earnings that cannot be spent as Circles Coin."""
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise ValueError("Сумма вывода должна быть неотрицательным целым числом")
    if not idempotency_key:
        raise ValueError("Для начисления выводного баланса нужен ключ идемпотентности")
    user = await _lock_user(session, user)
    existing = await session.scalar(
        select(Transaction).where(Transaction.idempotency_key == idempotency_key)
    )
    if existing:
        if (
            existing.user_id != user.id
            or existing.amount != amount
            or existing.type != kind
        ):
            raise ValueError("Ключ идемпотентности уже использован для другой операции")
        return existing
    new_balance = user.withdrawable_balance + amount
    if new_balance < 0 or new_balance > MAX_BALANCE:
        raise ValueError("Выводной баланс выходит за допустимые пределы")
    user.withdrawable_balance = new_balance
    transaction = Transaction(
        user_id=user.id,
        amount=amount,
        type=kind,
        description=description,
        idempotency_key=idempotency_key,
    )
    session.add(transaction)
    await session.flush()
    return transaction


def configured_creator_circle_reward() -> int:
    raw = os.getenv("CIRCLE_FEED_REWARD_WITHDRAWAL", "5")
    try:
        reward = int(raw)
    except ValueError as exc:
        raise ValueError("CIRCLE_FEED_REWARD_WITHDRAWAL must be an integer") from exc
    if not 0 <= reward <= 1_000_000:
        raise ValueError("CIRCLE_FEED_REWARD_WITHDRAWAL must be between 0 and 1000000")
    return reward


def configured_feed_view_cost() -> int:
    return DEFAULT_FEED_VIEW_COST_CC


async def charge_feed_view(
    session: AsyncSession,
    user: User,
    videocircle_id: int,
) -> tuple[int, int]:
    if premium_is_active(user):
        return 0, user.balance

    cost = configured_feed_view_cost()
    if not cost:
        return 0, user.balance
    balance_before = user.balance
    transaction = await change_balance(
        session,
        user,
        -cost,
        "feed_view",
        f"Просмотр кружка #{videocircle_id}",
        idempotency_key=f"feed-view:{user.id}:{videocircle_id}",
    )
    if user.balance == balance_before:
        return 0, user.balance

    # A paid feed view belongs to the creator of the approved public circle.
    # Premium/free grants never reach this branch; admin and non-approved
    # profiles are not monetized, while hidden/feed-anonymous creators remain
    # eligible because their content was intentionally shown in the feed.
    circle = await session.scalar(
        select(VideoCircle).where(
            VideoCircle.id == videocircle_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
    )
    if circle and circle.author_id != user.id:
        author = await session.scalar(
            select(User).where(User.id == circle.author_id)
        )
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == circle.author_id)
        )
        from app.services.marketplace import creator_can_publish
        from app.services.creator_revenue import record_creator_share_for_transaction

        if creator_can_publish(author, profile):
            await record_creator_share_for_transaction(
                session,
                transaction_id=transaction.id,
                buyer_user_id=user.id,
                creator_user_id=circle.author_id,
                source_type="feed_view",
                source_id=circle.id,
            )
    return cost, user.balance

async def claim_stars_payment(
    session: AsyncSession,
    user: User,
    charge_id: str,
    stars: int,
    kind: str,
    payload: str,
) -> tuple[Payment, bool]:
    if not charge_id or len(charge_id) > 128:
        raise ValueError("Некорректный идентификатор платежа")
    if stars <= 0:
        raise ValueError("Некорректная сумма платежа")

    user = await _lock_user(session, user)
    existing = await session.scalar(
        select(Payment).where(Payment.telegram_charge_id == charge_id)
    )
    if existing:
        if (
            existing.user_id != user.id
            or existing.stars != stars
            or existing.kind != kind
            or existing.payload != payload
        ):
            raise ValueError("Идентификатор платежа уже связан с другой покупкой")
        return existing, False

    payment = Payment(
        user_id=user.id,
        telegram_charge_id=charge_id,
        stars=stars,
        kind=kind,
        payload=payload,
        status="completed",
    )
    session.add(payment)
    await session.flush()
    return payment, True


async def apply_stars_pack_payment(
    session: AsyncSession,
    user: User,
    charge_id: str,
    pack_id: str,
    stars: int,
    *,
    expected_stars: int | None = None,
) -> tuple[Payment, bool]:
    pack_base_id = pack_id.split(":", 1)[0]
    pack = STAR_PACKS.get(pack_base_id)
    coins = coin_pack_amount_from_token(pack_id)
    required_stars = expected_stars if expected_stars is not None else (
        pack[0] if pack is not None else None
    )
    if (
        (pack is None and pack_base_id != "custom")
        or coins is None
        or required_stars is None
        or stars != required_stars
    ):
        raise ValueError("Неизвестный или некорректный пакет Circles Coin")

    payment, created = await claim_stars_payment(
        session, user, charge_id, stars, "currency_pack", f"coins:{pack_id}"
    )
    if not created:
        return payment, False

    await change_balance(
        session,
        user,
        coins,
        "stars_pack",
        f"Покупка {coins} Circles Coin за Telegram Stars",
        idempotency_key=f"stars-pack:{charge_id}",
    )
    session.add(PaidCoinLot(
        user_id=user.id,
        payment_id=payment.id,
        total_cc=coins,
        remaining_cc=coins,
        total_stars_milli=stars * 1000,
        remaining_stars_milli=stars * 1000,
    ))
    await session.flush()
    await apply_first_purchase_bonus(
        session,
        user,
        coins,
        f"stars-pack-first:{charge_id}",
    )
    return payment, True


async def activate_premium_purchase(
    session: AsyncSession,
    user: User,
    charge_id: str,
    period: str,
    stars: int,
    now: datetime | None = None,
    *,
    expected_stars: int | None = None,
) -> tuple[Payment, datetime, bool]:
    prices = {"month": (DEFAULT_STAR_PRICES["premium:month"], 30), "year": (DEFAULT_STAR_PRICES["premium:year"], 365)}
    plan = prices.get(period)
    required_stars = expected_stars if expected_stars is not None else (
        plan[0] if plan is not None else None
    )
    if plan is None or required_stars is None or stars != required_stars:
        raise ValueError("Неизвестный или некорректный тариф Premium")

    user = await _lock_user(session, user)
    payload = f"premium:{period}"
    payment, created = await claim_stars_payment(
        session, user, charge_id, stars, "premium", payload
    )
    if not created:
        return payment, _utc(user.premium_until) if user.premium_until else datetime.now(timezone.utc), False

    now = _utc(now or datetime.now(timezone.utc))
    current_expiry = _utc(user.premium_until) if user.premium_until else None
    base = current_expiry if current_expiry and current_expiry > now else now
    expires = base + timedelta(days=plan[1])
    user.is_premium = True
    user.premium_until = expires
    session.add(
        PremiumSubscription(
            user_id=user.id,
            payment_id=payment.id,
            started_at=base,
            expires_at=expires,
        )
    )
    await session.flush()
    return payment, expires, True


async def purchase_videocircle(
    session: AsyncSession,
    buyer: User,
    videocircle_id: int,
    *,
    commission_percent: int = PLATFORM_COMMISSION_PERCENT,
) -> tuple[VideoCirclePurchase, bool]:
    del session, buyer, videocircle_id, commission_percent
    raise ValueError("Индивидуальная покупка кружков отключена; просмотр стоит 1 CC")


async def has_videocircle_access(
    session: AsyncSession,
    user: User,
    videocircle_id: int,
) -> bool:
    circle = await session.scalar(
        select(VideoCircle).where(VideoCircle.id == videocircle_id)
    )
    if not circle:
        return False
    if user.id == circle.author_id:
        return True

    individual = await session.scalar(
        select(VideoCirclePurchase).where(
            VideoCirclePurchase.buyer_id == user.id,
            VideoCirclePurchase.videocircle_id == circle.id,
        )
    )
    if individual:
        return True

    from app.models.creator_collection_purchase import CreatorCollectionPurchase, CreatorCollectionPurchaseItem

    legacy_collection_access = await session.scalar(
        select(CreatorCollectionPurchaseItem.id)
        .join(
            CreatorCollectionPurchase,
            CreatorCollectionPurchase.id == CreatorCollectionPurchaseItem.purchase_id,
        )
        .where(
            CreatorCollectionPurchase.buyer_id == user.id,
            CreatorCollectionPurchaseItem.videocircle_id == circle.id,
        )
    )
    if legacy_collection_access:
        return True

    from app.models.author_bundle import AuthorBundlePurchase, AuthorBundlePurchaseItem

    bundle_access = await session.scalar(
        select(AuthorBundlePurchaseItem.id).where(
            AuthorBundlePurchaseItem.videocircle_id == circle.id,
            AuthorBundlePurchaseItem.purchase_id.in_(
                select(AuthorBundlePurchase.id).where(AuthorBundlePurchase.buyer_id == user.id)
            ),
        )
    )
    if bundle_access:
        return True

    existing_view = await session.scalar(
        select(ViewRecord.id).where(
            ViewRecord.user_id == user.id,
            ViewRecord.videocircle_id == circle.id,
        )
    )
    if existing_view:
        return True

    # Keep already charged views from deployments that used per-session keys.
    prior_charge = await session.scalar(
        select(Transaction.id).where(
            Transaction.user_id == user.id,
            Transaction.type == "feed_view",
            or_(
                Transaction.idempotency_key == f"feed-view:{user.id}:{circle.id}",
                Transaction.description == f"Просмотр кружка #{circle.id}",
            ),
        ).limit(1)
    )
    return prior_charge is not None


async def apply_first_purchase_bonus(
    session: AsyncSession,
    user: User,
    base_amount: int,
    idempotency_key: str,
) -> dict:
    if not isinstance(base_amount, int) or isinstance(base_amount, bool) or base_amount < 0:
        raise ValueError("Некорректная сумма покупки")
    user = await _lock_user(session, user)
    grant_key = f"{idempotency_key}:bonus"
    existing = await session.scalar(
        select(FirstPurchaseBonusGrant).where(
            FirstPurchaseBonusGrant.user_id == user.id
        )
    )
    if existing:
        return {
            "enabled": False,
            "applied": False,
            "bonus": existing.amount,
            "total": base_amount + existing.amount,
            "hours": 0,
        }

    if not idempotency_key.startswith("stars-pack-first:"):
        raise ValueError("Некорректный ключ покупки")
    charge_id = idempotency_key.removeprefix("stars-pack-first:")
    if not charge_id:
        raise ValueError("Некорректный идентификатор платежа")
    now = datetime.now(timezone.utc)
    campaign = await session.scalar(
        select(FirstPurchaseCampaign)
        .where(
            FirstPurchaseCampaign.is_active.is_(True),
            FirstPurchaseCampaign.started_at <= now,
            FirstPurchaseCampaign.expires_at > now,
        )
        .order_by(FirstPurchaseCampaign.id.desc())
        .limit(1)
        .with_for_update()
    )
    if not campaign:
        return {"enabled": False, "applied": False, "bonus": 0, "total": base_amount, "hours": 0}

    payment = await session.scalar(
        select(Payment).where(
            Payment.user_id == user.id,
            Payment.telegram_charge_id == charge_id,
            Payment.status == "completed",
        )
    )
    if not payment:
        raise ValueError("Оплаченный платёж не найден")
    previous = await session.scalar(
        select(Payment.id).where(
            Payment.user_id == user.id,
            Payment.kind == "currency_pack",
            Payment.status == "completed",
            Payment.telegram_charge_id != charge_id,
        ).limit(1)
    )
    if previous:
        return {
            "enabled": False,
            "applied": False,
            "bonus": 0,
            "total": base_amount,
            "hours": campaign.duration_hours,
        }

    bonus = base_amount * campaign.percent // 100
    if bonus <= 0:
        return {
            "enabled": True,
            "applied": False,
            "bonus": 0,
            "total": base_amount,
            "hours": campaign.duration_hours,
        }
    await change_balance(
        session,
        user,
        bonus,
        "first_purchase_bonus",
        "Бонус за первую покупку",
        idempotency_key=grant_key,
    )
    session.add(FirstPurchaseBonusGrant(
        user_id=user.id,
        payment_id=payment.id,
        campaign_id=campaign.id,
        amount=bonus,
        idempotency_key=grant_key,
    ))
    await session.flush()
    return {
        "enabled": True,
        "applied": True,
        "bonus": bonus,
        "total": base_amount + bonus,
        "hours": campaign.duration_hours,
    }


async def validate_currency_pack_refund(
    session: AsyncSession,
    user: User,
    payment: Payment,
) -> None:
    """Validate a Stars coin-pack reversal before asking Telegram to refund.

    The caller must hold the user's row lock and the payment row lock. Ordinary
    CC debits are frozen while the payment is refund_pending/refund_confirmed,
    so the preflight remains valid across the external Telegram request.
    """
    if payment.user_id != user.id or payment.kind != "currency_pack":
        raise ValueError("Платёж не является пополнением Circles Coin")

    pack_token = (
        payment.payload.removeprefix("coins:")
        if payment.payload and payment.payload.startswith("coins:")
        else ""
    )
    coins = coin_pack_amount_from_token(pack_token)
    if (
        not pack_token
        or coins is None
        or (
            pack_token.split(":", 1)[0] not in STAR_PACKS
            and pack_token.split(":", 1)[0] != "custom"
        )
        or payment.payload != f"coins:{pack_token}"
    ):
        raise ValueError("Неизвестный пакет для возврата")

    lot = await session.scalar(
        select(PaidCoinLot)
        .where(
            PaidCoinLot.payment_id == payment.id,
            PaidCoinLot.user_id == user.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    other_lots = list((await session.scalars(
        select(PaidCoinLot)
        .where(
            PaidCoinLot.user_id == user.id,
            PaidCoinLot.remaining_cc > 0,
            PaidCoinLot.id != (lot.id if lot else -1),
        )
        .order_by(PaidCoinLot.created_at, PaidCoinLot.id)
        .with_for_update()
    )).all())
    other_paid_cc = sum(int(item.remaining_cc) for item in other_lots)
    balance_after_pack_refund = int(user.balance) - int(coins)

    if lot is not None:
        if int(lot.remaining_cc) != int(lot.total_cc):
            raise ValueError(
                "Пакет уже частично потрачен. Автоматический возврат остановлен "
                "для ручной финансовой сверки."
            )
        if balance_after_pack_refund < other_paid_cc or balance_after_pack_refund < 0:
            raise ValueError(
                "Возврат затронет другие оплаченные монеты. Нужна ручная финансовая сверка."
            )
    elif other_paid_cc:
        raise ValueError(
            "Старый платёж нельзя автоматически вернуть после новых пополнений. "
            "Нужна ручная финансовая сверка."
        )

    bonus_grant = await session.scalar(
        select(FirstPurchaseBonusGrant)
        .where(
            FirstPurchaseBonusGrant.user_id == user.id,
            FirstPurchaseBonusGrant.payment_id == payment.id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        bonus_grant is not None
        and other_paid_cc > 0
        and balance_after_pack_refund - int(bonus_grant.amount) < other_paid_cc
    ):
        raise ValueError(
            "Возврат затронет другие оплаченные монеты после сторно бонуса. "
            "Нужна ручная финансовая сверка."
        )


async def refund_payment(
    session: AsyncSession,
    user: User,
    charge_id: str,
    now: datetime | None = None,
) -> bool:
    user, payment = await _lock_user_payment(session, user, charge_id)
    if payment.refunded_at is not None or payment.status == "refunded":
        return False
    if payment.status not in {"completed", "refund_confirmed"}:
        raise ValueError("Платёж нельзя вернуть в текущем статусе")
    if payment.kind == "currency_pack":
        await validate_currency_pack_refund(session, user, payment)

    return await _apply_locked_payment_refund(
        session,
        user,
        payment,
        _utc(now or datetime.now(timezone.utc)),
    )


async def confirm_pending_refund(
    session: AsyncSession,
    user: User,
    charge_id: str,
    now: datetime | None = None,
) -> bool:
    user, payment = await _lock_user_payment(session, user, charge_id)
    if payment.status != "refund_pending":
        return False
    now = _utc(now or datetime.now(timezone.utc))
    _require_refund_reconciliation_delay(
        payment,
        now,
    )
    if payment.kind == "currency_pack":
        await validate_currency_pack_refund(session, user, payment)
    payment.status = "refund_confirmed"
    return await _apply_locked_payment_refund(
        session,
        user,
        payment,
        now,
    )


async def _lock_user_payment(
    session: AsyncSession,
    user: User,
    charge_id: str,
) -> tuple[User, Payment]:
    user = await _lock_user(session, user)
    payment = await session.scalar(
        select(Payment)
        .where(Payment.telegram_charge_id == charge_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not payment or payment.user_id != user.id:
        raise ValueError("Платёж не найден")
    return user, payment


async def _apply_locked_payment_refund(
    session: AsyncSession,
    user: User,
    payment: Payment,
    now: datetime,
) -> bool:
    charge_id = payment.telegram_charge_id
    if payment.kind == "currency_pack" and payment.payload:
        pack_id = payment.payload.removeprefix("coins:")
        coins = coin_pack_amount_from_token(pack_id)
        if (
            coins is None
            or (
                pack_id.split(":", 1)[0] not in STAR_PACKS
                and pack_id.split(":", 1)[0] != "custom"
            )
            or payment.payload != f"coins:{pack_id}"
        ):
            raise ValueError("Неизвестный пакет для возврата")
        await change_balance(
            session,
            user,
            -coins,
            "stars_pack_refund",
            f"Возврат покупки {coins} Circles Coin",
            idempotency_key=f"stars-pack-refund:{charge_id}",
            allow_negative=True,
            reversal_payment_id=payment.id,
        )
        bonus_grant = await session.scalar(
            select(FirstPurchaseBonusGrant).where(
                FirstPurchaseBonusGrant.user_id == user.id,
                FirstPurchaseBonusGrant.payment_id == payment.id,
            )
        )
        if bonus_grant:
            await change_balance(
                session,
                user,
                -bonus_grant.amount,
                "first_purchase_bonus_refund",
                "Сторно бонуса первой покупки после возврата платежа",
                idempotency_key=f"first-purchase-bonus-refund:{charge_id}",
                allow_negative=True,
            )
    elif payment.kind == "premium":
        subscription = await session.scalar(
            select(PremiumSubscription).where(PremiumSubscription.payment_id == payment.id)
        )
        if subscription:
            subscription.refunded_at = now
            refunded_duration = _utc(subscription.expires_at) - _utc(subscription.started_at)
            subscriptions = await session.scalars(
                select(PremiumSubscription).where(
                    PremiumSubscription.user_id == user.id,
                    PremiumSubscription.refunded_at.is_(None),
                )
            )
            for later_subscription in subscriptions.all():
                if _utc(later_subscription.started_at) >= _utc(subscription.expires_at):
                    later_subscription.started_at = _utc(later_subscription.started_at) - refunded_duration
                    later_subscription.expires_at = _utc(later_subscription.expires_at) - refunded_duration

        subscriptions = await session.scalars(
            select(PremiumSubscription).where(
                PremiumSubscription.user_id == user.id,
                PremiumSubscription.refunded_at.is_(None),
            )
        )
        expiries = [
            _utc(item.expires_at)
            for item in subscriptions.all()
            if _utc(item.expires_at) > now
        ]
        user.premium_until = max(expiries) if expiries else None
        user.is_premium = bool(expiries)
    else:
        raise ValueError("Этот тип платежа нельзя вернуть")

    payment.status = "refunded"
    payment.refunded_at = now
    await session.flush()
    return True


async def cancel_pending_refund(
    session: AsyncSession,
    user: User,
    charge_id: str,
    now: datetime | None = None,
) -> bool:
    user, payment = await _lock_user_payment(session, user, charge_id)
    if payment.status != "refund_pending":
        return False

    _require_refund_reconciliation_delay(
        payment,
        _utc(now or datetime.now(timezone.utc)),
    )
    payment.status = "completed"
    payment.refund_requested_at = None
    await session.flush()
    return True


def _require_refund_reconciliation_delay(payment: Payment, now: datetime) -> None:
    requested_at = payment.refund_requested_at
    if requested_at is None:
        raise ValueError("У запроса возврата отсутствует время начала")
    if _utc(now) < _utc(requested_at) + REFUND_RECONCILIATION_DELAY:
        raise ValueError("Запрос возврата ещё выполняется; повторите позже")


async def daily_reward(session: AsyncSession, user: User) -> tuple[int, int]:
    now = datetime.now(timezone.utc)
    result = await session.execute(
        update(User)
        .where(
            User.id == user.id,
            or_(
                User.last_daily_at.is_(None),
                User.last_daily_at <= now - timedelta(hours=24),
            ),
        )
        .values(
            daily_streak=case(
                (User.last_daily_at > now - timedelta(hours=48), User.daily_streak + 1),
                else_=1,
            ),
            last_daily_at=now,
        )
        .returning(User.daily_streak, User.is_premium, User.premium_until)
    )
    claimed = result.one_or_none()
    if claimed is None:
        raise ValueError("Ежедневная награда уже получена")

    user.daily_streak, user.is_premium, user.premium_until = claimed
    user.last_daily_at = now
    # Premium only changes feed-view cost; it does not boost daily rewards.
    reward = min(2 + min(user.daily_streak - 1, 1), 3)
    await change_balance(
        session,
        user,
        reward,
        "daily",
        f"Ежедневный бонус · серия {user.daily_streak}",
        idempotency_key=f"daily:{user.id}:{now.date().isoformat()}",
    )
    return reward, user.daily_streak
