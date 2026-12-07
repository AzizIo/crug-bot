import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.sql import operators

from app.models.payment import Payment
from app.models.premium import PremiumSubscription
from app.models.transaction import Transaction
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.models.videocircle_purchase import VideoCirclePurchase
from app.services.economy import (
    activate_premium_purchase,
    apply_stars_pack_payment,
    MAX_BALANCE,
    change_balance,
    charge_feed_view,
    configured_feed_view_cost,
    daily_reward,
    has_videocircle_access,
    premium_is_active,
    purchase_videocircle,
    refund_payment,
)


class FakeSession:
    def __init__(self, *items, atomic_lock=None):
        self.items = list(items)
        self.atomic_lock = atomic_lock or asyncio.Lock()
        self.locked_user_ids = []
        self._next_id = 1
        for item in self.items:
            if getattr(item, "id", None) is not None:
                self._next_id = max(self._next_id, item.id + 1)

    def add(self, item):
        if hasattr(item, "id") and item.id is None:
            item.id = self._next_id
            self._next_id += 1
        self.items.append(item)

    async def scalar(self, statement):
        model = statement.column_descriptions[0]["entity"]
        conditions = statement._where_criteria
        result = next(
            (
                item
                for item in self.items
                if isinstance(item, model) and self._matches(item, conditions)
            ),
            None,
        )
        if (
            result is not None
            and model is User
            and statement._for_update_arg is not None
        ):
            self.locked_user_ids.append(result.id)
        return result

    async def scalars(self, statement):
        model = statement.column_descriptions[0]["entity"]
        conditions = statement._where_criteria
        return FakeResult(
            [
                item
                for item in self.items
                if isinstance(item, model) and self._matches(item, conditions)
            ]
        )

    async def execute(self, statement):
        assert statement.table.name == "users"
        values = {
            getattr(key, "key", key): getattr(value, "value", value)
            for key, value in statement._values.items()
        }
        now = values["last_daily_at"]
        async with self.atomic_lock:
            user = next(item for item in self.items if isinstance(item, User))
            if user.last_daily_at is not None:
                elapsed = (now - user.last_daily_at.replace(tzinfo=timezone.utc)).total_seconds()
                if elapsed < 86_400:
                    return FakeResult([])
                user.daily_streak = (
                    user.daily_streak + 1 if elapsed < 172_800 else 1
                )
            else:
                user.daily_streak = 1
            user.last_daily_at = now
            return FakeResult(
                [(user.daily_streak, user.is_premium, user.premium_until)]
            )

    async def flush(self):
        return None

    @staticmethod
    def _matches(item, conditions):
        for condition in conditions:
            left = getattr(condition, "left", None)
            right = getattr(condition, "right", None)
            if left is None or right is None:
                continue
            key = left.key
            value = getattr(right, "value", None)
            actual = getattr(item, key)
            if condition.operator is operators.is_:
                if actual is not value:
                    return False
            elif condition.operator is operators.is_not:
                if actual is value:
                    return False
            elif actual != value:
                return False
        return True


class FakeResult:
    def __init__(self, items):
        self.items = items

    def all(self):
        return self.items

    def one_or_none(self):
        if len(self.items) > 1:
            raise AssertionError("Expected no more than one returned row")
        return self.items[0] if self.items else None


@pytest.mark.asyncio
async def test_change_balance_rejects_negative():
    user = User(id=1, telegram_id=1, balance=10)
    with pytest.raises(ValueError, match="Недостаточно"):
        await change_balance(FakeSession(user), user, -11, "spend", "test")
    assert user.balance == 10


@pytest.mark.asyncio
async def test_change_balance_rejects_balance_overflow():
    user = User(id=1, telegram_id=1, balance=MAX_BALANCE)
    with pytest.raises(ValueError, match="Баланс выходит за пределы"):
        await change_balance(FakeSession(user), user, 1, "admin_adjustment", "overflow")
    assert user.balance == MAX_BALANCE


@pytest.mark.asyncio
async def test_feed_view_charge_is_idempotent_within_feed_session(monkeypatch):
    monkeypatch.setenv("FEED_VIEW_COST_CC", "3")
    user = User(id=1, telegram_id=1, balance=10)
    session = FakeSession(user)

    first = await charge_feed_view(session, user, 42, "feed-session-a")
    duplicate = await charge_feed_view(session, user, 42, "feed-session-a")
    next_session = await charge_feed_view(session, user, 42, "feed-session-b")

    assert first == (3, 7)
    assert duplicate == (3, 7)
    assert next_session == (3, 4)
    charges = [item for item in session.items if isinstance(item, Transaction)]
    assert [item.amount for item in charges] == [-3, -3]


def test_feed_view_cost_defaults_to_one_and_supports_zero(monkeypatch):
    monkeypatch.delenv("FEED_VIEW_COST_CC", raising=False)
    assert configured_feed_view_cost() == 1
    monkeypatch.setenv("FEED_VIEW_COST_CC", "0")
    assert configured_feed_view_cost() == 0
    monkeypatch.setenv("FEED_VIEW_COST_CC", "-1")
    assert configured_feed_view_cost() == 1


@pytest.mark.asyncio
async def test_change_balance_commits_transaction():
    user = User(id=1, telegram_id=1, balance=10)
    session = FakeSession(user)
    transaction = await change_balance(session, user, 25, "daily", "bonus")
    assert user.balance == 35
    assert transaction.amount == 25
    assert transaction in session.items


@pytest.mark.asyncio
async def test_change_balance_is_idempotent_and_rejects_key_reuse():
    user = User(id=1, telegram_id=1, balance=10)
    session = FakeSession(user)
    first = await change_balance(
        session, user, 25, "daily", "bonus", idempotency_key="daily:1"
    )
    duplicate = await change_balance(
        session, user, 25, "daily", "bonus", idempotency_key="daily:1"
    )
    assert duplicate is first
    assert user.balance == 35

    with pytest.raises(ValueError, match="Ключ идемпотентности"):
        await change_balance(
            session, user, 5, "daily", "different operation", idempotency_key="daily:1"
        )


@pytest.mark.asyncio
async def test_daily_reward_and_cooldown():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)
    reward, streak = await daily_reward(session, user)
    assert reward == 55
    assert streak == 1
    assert user.balance == 55
    with pytest.raises(ValueError, match="уже получена"):
        await daily_reward(session, user)


@pytest.mark.asyncio
async def test_concurrent_daily_reward_claims_credit_exactly_once():
    user = User(id=1, telegram_id=1, balance=0)
    lock = asyncio.Lock()
    sessions = [
        FakeSession(user, atomic_lock=lock),
        FakeSession(user, atomic_lock=lock),
    ]

    results = await asyncio.gather(
        *(daily_reward(session, user) for session in sessions),
        return_exceptions=True,
    )

    assert sum(isinstance(result, tuple) for result in results) == 1
    assert sum(isinstance(result, ValueError) for result in results) == 1
    assert user.balance == 55
    transactions = [
        item
        for session in sessions
        for item in session.items
        if isinstance(item, Transaction)
    ]
    assert len(transactions) == 1


@pytest.mark.asyncio
async def test_expired_premium_is_not_active():
    user = User(
        id=1,
        telegram_id=1,
        is_premium=True,
        premium_until=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert not premium_is_active(user, datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert user.is_premium is False


@pytest.mark.asyncio
async def test_stars_pack_credits_once_and_checks_price():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)
    payment, created = await apply_stars_pack_payment(
        session, user, "charge-1", "small", 100
    )
    duplicate, duplicate_created = await apply_stars_pack_payment(
        session, user, "charge-1", "small", 100
    )
    assert payment is duplicate
    assert created is True
    assert duplicate_created is False
    assert user.balance == 1_000
    assert len([item for item in session.items if isinstance(item, Transaction)]) == 1

    with pytest.raises(ValueError, match="пакет"):
        await apply_stars_pack_payment(session, user, "charge-2", "small", 500)


@pytest.mark.asyncio
async def test_stars_charge_id_cannot_be_reused_by_another_user():
    first_user = User(id=1, telegram_id=1, balance=0)
    second_user = User(id=2, telegram_id=2, balance=0)
    session = FakeSession(first_user, second_user)

    await apply_stars_pack_payment(session, first_user, "shared-charge", "small", 100)

    with pytest.raises(ValueError, match="Идентификатор платежа"):
        await apply_stars_pack_payment(
            session, second_user, "shared-charge", "small", 100
        )
    assert first_user.balance == 1_000
    assert second_user.balance == 0


@pytest.mark.asyncio
async def test_premium_purchase_renews_from_current_expiry():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)
    first_day = datetime(2026, 1, 1, tzinfo=timezone.utc)
    _, first_expiry, created = await activate_premium_purchase(
        session, user, "premium-1", "month", 500, first_day
    )
    _, second_expiry, renewed = await activate_premium_purchase(
        session,
        user,
        "premium-2",
        "year",
        4_000,
        first_day + timedelta(days=10),
    )
    assert created and renewed
    assert first_expiry == first_day + timedelta(days=30)
    assert second_expiry == first_expiry + timedelta(days=365)
    assert user.premium_until == second_expiry
    assert user.is_premium is True


@pytest.mark.asyncio
async def test_currency_pack_refund_reverses_balance_once():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)
    await apply_stars_pack_payment(session, user, "charge-refund", "small", 100)
    payment = next(item for item in session.items if isinstance(item, Payment))

    assert await refund_payment(
        session, user, "charge-refund", datetime(2026, 1, 1, tzinfo=timezone.utc)
    )
    assert payment.status == "refunded"
    assert payment.refunded_at == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert user.balance == 0
    assert not await refund_payment(
        session, user, "charge-refund", datetime(2026, 1, 2, tzinfo=timezone.utc)
    )


@pytest.mark.asyncio
async def test_refund_reloads_locked_payment_for_replay_safety():
    user = User(id=1, telegram_id=1, balance=0)
    payment = Payment(
        id=2,
        user_id=user.id,
        telegram_charge_id="already-refunded",
        stars=100,
        kind="currency_pack",
        payload="coins:small",
        status="refunded",
        refunded_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    class CapturingSession(FakeSession):
        payment_lock_statement = None

        async def scalar(self, statement):
            if statement.column_descriptions[0]["entity"] is Payment:
                self.payment_lock_statement = statement
            return await super().scalar(statement)

    session = CapturingSession(user, payment)

    assert not await refund_payment(session, user, payment.telegram_charge_id)
    assert session.payment_lock_statement is not None
    assert session.payment_lock_statement.get_execution_options().get(
        "populate_existing"
    ) is True


@pytest.mark.asyncio
async def test_videocircle_purchase_deducts_pays_commission_and_grants_access():
    buyer = User(id=2, telegram_id=2, balance=1_000)
    author = User(id=1, telegram_id=1, balance=0)
    circle = VideoCircle(
        id=7,
        author_id=author.id,
        is_paid=True,
        price=101,
        status="approved",
        is_moderated=True,
        earnings=0,
    )
    session = FakeSession(buyer, author, circle)

    purchase, created = await purchase_videocircle(session, buyer, circle.id)
    duplicate, duplicate_created = await purchase_videocircle(session, buyer, circle.id)

    assert created is True
    assert duplicate is purchase
    assert duplicate_created is False
    assert buyer.balance == 899
    assert author.balance == 81
    assert purchase.amount == 101
    assert purchase.creator_amount == 81
    assert purchase.commission_amount == 20
    assert circle.earnings == 81
    assert await has_videocircle_access(session, buyer, circle.id)
    assert session.locked_user_ids[:2] == [author.id, buyer.id]


@pytest.mark.asyncio
async def test_videocircle_purchase_retry_remains_idempotent_after_balance_and_premium_change():
    buyer = User(id=1, telegram_id=1, balance=100)
    author = User(id=2, telegram_id=2, balance=0)
    circle = VideoCircle(
        id=8,
        author_id=author.id,
        is_paid=True,
        price=100,
        status="approved",
        is_moderated=True,
        earnings=0,
    )
    session = FakeSession(buyer, author, circle)

    purchase, created = await purchase_videocircle(session, buyer, circle.id)
    assert created is True
    assert buyer.balance == 0

    buyer.is_premium = True
    buyer.premium_until = datetime.now(timezone.utc) + timedelta(days=30)
    duplicate, duplicate_created = await purchase_videocircle(
        session, buyer, circle.id
    )

    assert duplicate is purchase
    assert duplicate_created is False
    assert buyer.balance == 0
    assert author.balance == 80
    assert circle.earnings == 80


@pytest.mark.asyncio
async def test_paid_videocircle_access_supports_premium_and_blocks_unpurchased_users():
    buyer = User(id=1, telegram_id=1, balance=0)
    premium_user = User(
        id=2,
        telegram_id=2,
        is_premium=True,
        premium_until=datetime.now(timezone.utc) + timedelta(days=5),
    )
    author = User(id=3, telegram_id=3, balance=0)
    circle = VideoCircle(
        id=9,
        author_id=author.id,
        is_paid=True,
        price=100,
        status="approved",
        is_moderated=True,
    )
    session = FakeSession(buyer, premium_user, author, circle)

    assert not await has_videocircle_access(session, buyer, circle.id)
    assert await has_videocircle_access(session, premium_user, circle.id)


@pytest.mark.asyncio
async def test_premium_refund_removes_only_the_refunded_subscription():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)
    charge_id = "premium-refund"
    payment, expires, _ = await activate_premium_purchase(
        session,
        user,
        charge_id,
        "month",
        500,
        datetime(2026, 1, 1, tzinfo=timezone.utc),
    )

    assert await refund_payment(
        session, user, charge_id, datetime(2026, 1, 2, tzinfo=timezone.utc)
    )
    subscription = next(
        item for item in session.items if isinstance(item, PremiumSubscription)
    )
    assert subscription.payment_id == payment.id
    assert subscription.refunded_at is not None
    assert user.premium_until is None
    assert user.is_premium is False
    assert expires > subscription.refunded_at


@pytest.mark.asyncio
async def test_refunding_earlier_premium_period_shifts_renewal_forward():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)
    first_day = datetime(2026, 1, 1, tzinfo=timezone.utc)
    _, first_expiry, _ = await activate_premium_purchase(
        session, user, "premium-first", "month", 500, first_day
    )
    renewal_payment, renewal_expiry, _ = await activate_premium_purchase(
        session,
        user,
        "premium-renewal",
        "year",
        4_000,
        first_day + timedelta(days=10),
    )

    await refund_payment(
        session,
        user,
        "premium-first",
        first_day + timedelta(days=15),
    )

    renewal = next(
        item
        for item in session.items
        if isinstance(item, PremiumSubscription)
        and item.payment_id == renewal_payment.id
    )
    assert renewal.started_at == first_day
    assert renewal.expires_at == renewal_expiry - timedelta(days=30)
    assert renewal.expires_at > first_day + timedelta(days=15)
    assert user.premium_until == renewal.expires_at
    assert user.is_premium is True
    assert first_expiry == first_day + timedelta(days=30)
