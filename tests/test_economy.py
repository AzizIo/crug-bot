import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.sql import operators

from app.models.payment import Payment
from app.models.creator_revenue import PaidCoinLot, PaidCoinSpend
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
    confirm_pending_refund,
    credit_withdrawable_balance,
    charge_feed_view,
    configured_creator_circle_reward,
    configured_feed_view_cost,
    daily_reward,
    has_videocircle_access,
    premium_is_active,
    purchase_videocircle,
    refund_payment,
    validate_currency_pack_refund,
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
            elif condition.operator is operators.ne:
                if actual == value:
                    return False
            elif condition.operator is operators.gt:
                if actual <= value:
                    return False
            elif condition.operator is operators.ge:
                if actual < value:
                    return False
            elif condition.operator is operators.lt:
                if actual >= value:
                    return False
            elif condition.operator is operators.le:
                if actual > value:
                    return False
            elif condition.operator is operators.in_op:
                if actual not in value:
                    return False
            elif condition.operator is operators.not_in_op:
                if actual in value:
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
async def test_active_premium_views_do_not_consume_cc():
    user = User(
        id=1,
        telegram_id=1,
        balance=7,
        is_premium=True,
        premium_until=datetime.now(timezone.utc) + timedelta(days=1),
    )
    session = FakeSession(user)

    first = await charge_feed_view(session, user, 42)
    second = await charge_feed_view(session, user, 43)

    assert first == (0, 7)
    assert second == (0, 7)
    assert user.balance == 7
    assert not [item for item in session.items if isinstance(item, Transaction)]


@pytest.mark.asyncio
async def test_expired_premium_is_charged_for_feed_views():
    user = User(
        id=1,
        telegram_id=1,
        balance=7,
        is_premium=True,
        premium_until=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    session = FakeSession(user)

    result = await charge_feed_view(session, user, 42)

    assert result == (1, 6)
    assert user.is_premium is False
    assert [item.amount for item in session.items if isinstance(item, Transaction)] == [-1]


@pytest.mark.asyncio
async def test_feed_view_charge_is_idempotent_across_feed_sessions(monkeypatch):
    monkeypatch.setenv("FEED_VIEW_COST_CC", "3")
    user = User(id=1, telegram_id=1, balance=10)
    session = FakeSession(user)

    first = await charge_feed_view(session, user, 42)
    duplicate = await charge_feed_view(session, user, 42)
    next_session = await charge_feed_view(session, user, 42)

    assert first == (1, 9)
    assert duplicate == (0, 9)
    assert next_session == (0, 9)
    charges = [item for item in session.items if isinstance(item, Transaction)]
    assert [item.amount for item in charges] == [-1]


def test_feed_view_cost_is_fixed_and_ignores_legacy_configuration(monkeypatch):
    monkeypatch.setenv("FEED_VIEW_COST_CC", "0")
    assert configured_feed_view_cost() == 1
    monkeypatch.setenv("FEED_VIEW_COST_CC", "250")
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
    assert reward == 2
    assert streak == 1
    assert user.balance == 2
    with pytest.raises(ValueError, match="уже получена"):
        await daily_reward(session, user)


@pytest.mark.asyncio
async def test_daily_reward_stays_within_two_or_three_views_for_streak():
    user = User(id=1, telegram_id=1, balance=0, daily_streak=1, is_premium=True, last_daily_at=datetime.now(timezone.utc) - timedelta(hours=25))
    session = FakeSession(user)
    reward, streak = await daily_reward(session, user)
    assert reward == 3
    assert streak == 2
    assert user.balance == 3


@pytest.mark.asyncio
async def test_premium_does_not_increase_daily_reward():
    user = User(id=1, telegram_id=1, balance=0, is_premium=True)
    session = FakeSession(user)

    reward, streak = await daily_reward(session, user)

    assert reward == 2
    assert streak == 1
    assert user.balance == 2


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
    assert user.balance == 2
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
async def test_custom_stars_pack_credits_and_refunds_the_snapshotted_amount():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)

    payment, created = await apply_stars_pack_payment(
        session,
        user,
        "custom-charge",
        "custom:75",
        150,
        expected_stars=150,
    )

    assert created is True
    assert payment.payload == "coins:custom:75"
    assert user.balance == 75

    assert await refund_payment(
        session,
        user,
        "custom-charge",
        datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert payment.status == "refunded"
    assert user.balance == 0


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
async def test_premium_purchase_accepts_admin_configured_price_snapshot():
    user = User(id=1, telegram_id=1, balance=0)
    session = FakeSession(user)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    _, expires, created = await activate_premium_purchase(
        session,
        user,
        "premium-custom-price",
        "month",
        37,
        now,
        expected_stars=37,
    )

    assert created is True
    assert expires == now + timedelta(days=30)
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
async def test_legacy_individual_circle_purchase_api_cannot_set_an_individual_price():
    buyer = User(id=2, telegram_id=2, balance=1_000)
    circle = VideoCircle(
        id=7,
        author_id=1,
        status="approved",
        is_moderated=True,
    )
    session = FakeSession(buyer, circle)
    with pytest.raises(ValueError, match="Индивидуальная покупка кружков отключена"):
        await purchase_videocircle(session, buyer, circle.id)
    assert buyer.balance == 1_000


@pytest.mark.asyncio
async def test_unpurchased_circle_has_no_access_until_view_or_bundle_purchase():
    buyer = User(id=1, telegram_id=1, balance=0)
    author = User(id=3, telegram_id=3, balance=0)
    circle = VideoCircle(
        id=9,
        author_id=author.id,
        status="approved",
        is_moderated=True,
    )
    session = FakeSession(buyer, author, circle)

    assert not await has_videocircle_access(session, buyer, circle.id)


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


@pytest.mark.asyncio
async def test_withdrawable_creator_credit_is_separate_and_idempotent():
    user = User(id=1, telegram_id=1, balance=80, withdrawable_balance=0)
    session = FakeSession(user)

    first = await credit_withdrawable_balance(
        session,
        user,
        25,
        "withdrawable_bundle_sale",
        "Bundle sale",
        idempotency_key="bundle:1:creator",
    )
    duplicate = await credit_withdrawable_balance(
        session,
        user,
        25,
        "withdrawable_bundle_sale",
        "Bundle sale",
        idempotency_key="bundle:1:creator",
    )

    assert duplicate is first
    assert user.balance == 80
    assert user.withdrawable_balance == 25
    assert len([item for item in session.items if isinstance(item, Transaction)]) == 1


@pytest.mark.asyncio
async def test_withdrawable_creator_credit_rejects_reused_key_with_different_amount():
    user = User(id=1, telegram_id=1, balance=80, withdrawable_balance=0)
    session = FakeSession(user)
    await credit_withdrawable_balance(
        session, user, 25, "withdrawable_bundle_sale", "sale",
        idempotency_key="bundle:1:creator",
    )
    with pytest.raises(ValueError, match="Ключ идемпотентности"):
        await credit_withdrawable_balance(
            session, user, 30, "withdrawable_bundle_sale", "sale",
            idempotency_key="bundle:1:creator",
        )
    assert user.withdrawable_balance == 25


def test_creator_circle_reward_has_safe_configurable_default(monkeypatch):
    monkeypatch.delenv("CIRCLE_FEED_REWARD_WITHDRAWAL", raising=False)
    assert configured_creator_circle_reward() == 5
    monkeypatch.setenv("CIRCLE_FEED_REWARD_WITHDRAWAL", "12")
    assert configured_creator_circle_reward() == 12
    monkeypatch.setenv("CIRCLE_FEED_REWARD_WITHDRAWAL", "-1")
    with pytest.raises(ValueError, match="between 0 and 1000000"):
        configured_creator_circle_reward()


@pytest.mark.asyncio
async def test_paid_cc_lots_are_spent_only_after_bonus_balance():
    now = datetime.now(timezone.utc)
    user = User(id=1, telegram_id=1, balance=100)
    lot = PaidCoinLot(
        id=1,
        user_id=1,
        payment_id=100,
        total_cc=70,
        remaining_cc=70,
        total_stars_milli=140_000,
        remaining_stars_milli=140_000,
        created_at=now,
    )
    session = FakeSession(user, lot)

    transaction = await change_balance(
        session,
        user,
        -50,
        "contact_purchase",
        "paid CC spend",
        idempotency_key="test-paid-first",
    )

    spends = [item for item in session.items if isinstance(item, PaidCoinSpend)]
    assert user.balance == 50
    assert lot.remaining_cc == 50
    assert lot.remaining_stars_milli == 100_000
    assert len(spends) == 1
    assert spends[0].transaction_id == transaction.id
    assert spends[0].paid_cc == 20
    assert spends[0].paid_stars_milli == 40_000


@pytest.mark.asyncio
async def test_bonus_only_cc_spend_does_not_consume_paid_lot_or_create_paid_spend():
    now = datetime.now(timezone.utc)
    user = User(id=1, telegram_id=1, balance=100)
    lot = PaidCoinLot(
        id=1,
        user_id=1,
        payment_id=100,
        total_cc=70,
        remaining_cc=70,
        total_stars_milli=140_000,
        remaining_stars_milli=140_000,
        created_at=now,
    )
    session = FakeSession(user, lot)

    await change_balance(
        session,
        user,
        -25,
        "contact_purchase",
        "bonus CC spend",
        idempotency_key="test-bonus-only",
    )

    assert user.balance == 75
    assert lot.remaining_cc == 70
    assert lot.remaining_stars_milli == 140_000
    assert not [item for item in session.items if isinstance(item, PaidCoinSpend)]


@pytest.mark.parametrize("refund_status", ["refund_pending", "refund_confirmed"])
@pytest.mark.asyncio
async def test_pending_stars_coin_refund_freezes_new_cc_debits(refund_status):
    user = User(id=1, telegram_id=1, balance=100)
    payment = Payment(
        id=11,
        user_id=user.id,
        telegram_charge_id="pending-refund-charge",
        stars=50,
        kind="currency_pack",
        payload="coins:starter",
        status=refund_status,
        refunded_at=None,
    )
    session = FakeSession(user, payment)

    with pytest.raises(ValueError, match="возврат Stars ожидает сверки"):
        await change_balance(
            session,
            user,
            -1,
            "feed_view",
            "Просмотр кружка #1",
        )

    assert user.balance == 100
    assert not any(
        isinstance(item, Transaction) and item.amount == -1
        for item in session.items
    )


@pytest.mark.asyncio
async def test_spent_coin_pack_is_rejected_by_refund_preflight_before_provider_call():
    user = User(id=1, telegram_id=1, balance=499)
    payment = Payment(
        id=77,
        user_id=user.id,
        telegram_charge_id="partially-spent-charge",
        stars=100,
        kind="currency_pack",
        payload="coins:custom:500",
        status="completed",
        refunded_at=None,
    )
    lot = PaidCoinLot(
        id=91,
        user_id=user.id,
        payment_id=payment.id,
        total_cc=500,
        remaining_cc=499,
        total_stars_milli=100_000,
        remaining_stars_milli=99_800,
    )
    session = FakeSession(user, payment, lot)

    with pytest.raises(ValueError, match="частично потрачен"):
        await validate_currency_pack_refund(session, user, payment)

    assert user.balance == 499
    assert lot.remaining_cc == 499
    assert not any(
        isinstance(item, Transaction)
        for item in session.items
    )


@pytest.mark.asyncio
async def test_manual_confirm_of_pending_refund_rechecks_coin_lot_before_local_storno():
    user = User(id=1, telegram_id=1, balance=499)
    requested_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    payment = Payment(
        id=78,
        user_id=user.id,
        telegram_charge_id="reconciled-partial-charge",
        stars=100,
        kind="currency_pack",
        payload="coins:custom:500",
        status="refund_pending",
        refunded_at=None,
        refund_requested_at=requested_at,
    )
    lot = PaidCoinLot(
        id=92,
        user_id=user.id,
        payment_id=payment.id,
        total_cc=500,
        remaining_cc=499,
        total_stars_milli=100_000,
        remaining_stars_milli=99_800,
    )
    session = FakeSession(user, payment, lot)

    with pytest.raises(ValueError, match="частично потрачен"):
        await confirm_pending_refund(
            session,
            user,
            payment.telegram_charge_id,
            now=requested_at + timedelta(hours=1),
        )

    assert payment.status == "refund_pending"
    assert user.balance == 499
    assert lot.remaining_cc == 499
    assert not any(isinstance(item, Transaction) for item in session.items)
