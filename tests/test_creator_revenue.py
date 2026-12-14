from datetime import datetime, timezone

import pytest

from app.models.creator_revenue import CreatorEarningEntry, PaidCoinSpend
from app.services.creator_revenue import (
    creator_earnings_hold_days,
    creator_share_percent,
    record_creator_share_for_transaction,
)


class Result:
    def __init__(self, values):
        self.values = values

    def all(self):
        return self.values


class RevenueSession:
    def __init__(self, spends=(), entries=()):
        self.spends = list(spends)
        self.entries = list(entries)
        self.added = []

    def add(self, item):
        self.added.append(item)

    async def scalars(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        if entity is PaidCoinSpend:
            return Result([
                row for row in self.spends
                if row.transaction_id == 77
            ])
        # The second query selects the PaidCoinSpend ID projection from
        # CreatorEarningEntry. Returning no IDs makes this a fresh accrual.
        if entity is CreatorEarningEntry:
            return Result([
                row.paid_coin_spend_id
                for row in self.entries
                if row.paid_coin_spend_id == 9
            ])
        return Result([])

    async def flush(self):
        for item in self.added:
            if isinstance(item, CreatorEarningEntry) and item.id is None:
                item.id = len(self.entries) + 1
                self.entries.append(item)


@pytest.mark.parametrize(
    "source_type",
    ["feed_view", "author_bundle", "contact_purchase"],
)
@pytest.mark.asyncio
async def test_creator_receives_40_percent_of_paid_stars_only(monkeypatch, source_type):
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    monkeypatch.setenv("CREATOR_SHARE_PERCENT", "40")
    monkeypatch.setenv("CREATOR_EARNINGS_HOLD_DAYS", "21")
    spend = PaidCoinSpend(
        id=9,
        transaction_id=77,
        lot_id=4,
        paid_cc=20,
        paid_stars_milli=40_000,
        created_at=datetime.now(timezone.utc),
    )
    session = RevenueSession(spends=[spend])

    result = await record_creator_share_for_transaction(
        session,
        transaction_id=77,
        buyer_user_id=1,
        creator_user_id=2,
        source_type=source_type,
        source_id=55,
    )

    entries = [item for item in session.added if isinstance(item, CreatorEarningEntry)]
    assert result.paid_cc_spent == 20
    assert result.creator_cc_share == 8
    assert result.creator_stars_milli == 16_000
    assert len(entries) == 1
    assert entries[0].share_stars_milli == 16_000
    assert entries[0].gross_stars_milli == 40_000
    assert entries[0].creator_user_id == 2
    assert entries[0].buyer_user_id == 1
    assert entries[0].source_id == 55
    assert creator_earnings_hold_days() == 0
    assert entries[0].available_at <= datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_creator_share_is_not_accrued_when_earnings_switch_is_off(monkeypatch):
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "false")
    session = RevenueSession()

    result = await record_creator_share_for_transaction(
        session,
        transaction_id=77,
        buyer_user_id=1,
        creator_user_id=2,
        source_type="contact_purchase",
        source_id=56,
    )

    assert result.paid_cc_spent == 0
    assert result.creator_stars_milli == 0
    assert session.added == []


def test_creator_earnings_ignore_legacy_21_day_environment_setting(monkeypatch):
    monkeypatch.setenv("CREATOR_EARNINGS_HOLD_DAYS", "21")
    assert creator_earnings_hold_days() == 0


def test_creator_share_defaults_to_40_percent_and_rejects_bad_values(monkeypatch):
    monkeypatch.delenv("CREATOR_SHARE_PERCENT", raising=False)
    assert creator_share_percent() == 40

    monkeypatch.setenv("CREATOR_SHARE_PERCENT", "101")
    with pytest.raises(ValueError, match="between 0 and 100"):
        creator_share_percent()


class WithdrawalResult:
    def __init__(self, rows):
        self.rows = list(rows)

    def all(self):
        return self.rows


class WithdrawalSession:
    def __init__(self, user, profile, entries):
        self.scalar_values = [user, profile, None]
        self.entries = list(entries)
        self.added = []

    async def scalar(self, _statement):
        return self.scalar_values.pop(0)

    async def scalars(self, _statement):
        return WithdrawalResult(self.entries)

    def add(self, item):
        from app.models.creator_revenue import CreatorStarsWithdrawal

        if isinstance(item, CreatorStarsWithdrawal):
            item.id = 700
        self.added.append(item)

    async def flush(self):
        return None


@pytest.mark.asyncio
async def test_creator_stars_withdrawal_rejects_199_999_milli_stars(monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    from app.services import creator_revenue

    monkeypatch.setenv("CREATOR_PAYOUT_MIN_STARS", "50")  # old server value is promoted
    monkeypatch.setattr(creator_revenue, "creator_withdrawals_enabled", lambda: True)
    user = SimpleNamespace(
        id=2,
        telegram_id=123,
        username="creator_name",
        role="user",
        is_blocked=False,
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
    )
    entry = SimpleNamespace(
        id=11,
        creator_user_id=2,
        share_stars_milli=199_999,
        reserved_stars_milli=0,
        settled_stars_milli=0,
        available_at=datetime.now(timezone.utc) - timedelta(days=22),
    )
    session = WithdrawalSession(user, profile, [entry])

    with pytest.raises(ValueError, match="Минимальный вывод — 200 Stars"):
        await creator_revenue.create_creator_stars_withdrawal(session, 123)

    assert entry.reserved_stars_milli == 0
    assert session.added == []


@pytest.mark.asyncio
async def test_creator_stars_withdrawal_reserves_exactly_200_stars(monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    from app.models.creator_revenue import CreatorStarsWithdrawal, CreatorStarsWithdrawalItem
    from app.services import creator_revenue

    monkeypatch.setenv("CREATOR_PAYOUT_MIN_STARS", "50")
    monkeypatch.setattr(creator_revenue, "creator_withdrawals_enabled", lambda: True)
    user = SimpleNamespace(
        id=2,
        telegram_id=123,
        username="creator_name",
        role="user",
        is_blocked=False,
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
    )
    entry = SimpleNamespace(
        id=11,
        creator_user_id=2,
        share_stars_milli=200_000,
        reserved_stars_milli=0,
        settled_stars_milli=0,
        available_at=datetime.now(timezone.utc) - timedelta(days=22),
    )
    session = WithdrawalSession(user, profile, [entry])

    request = await creator_revenue.create_creator_stars_withdrawal(session, 123)

    assert request.amount_stars == 200
    assert request.id == 700
    assert entry.reserved_stars_milli == 200_000
    items = [item for item in session.added if isinstance(item, CreatorStarsWithdrawalItem)]
    assert len(items) == 1
    assert items[0].withdrawal_id == request.id
    assert items[0].earning_entry_id == entry.id
    assert items[0].amount_milli_stars == 200_000
    assert sum(isinstance(item, CreatorStarsWithdrawal) for item in session.added) == 1


@pytest.mark.asyncio
async def test_promotional_and_historical_cc_without_paid_spend_never_create_stars_earnings(monkeypatch):
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    session = RevenueSession(spends=[])

    result = await record_creator_share_for_transaction(
        session,
        transaction_id=77,
        buyer_user_id=1,
        creator_user_id=2,
        source_type="contact_purchase",
        source_id=56,
    )

    assert result.paid_cc_spent == 0
    assert result.creator_stars_milli == 0
    assert session.added == []


@pytest.mark.asyncio
async def test_same_paid_coin_spend_cannot_create_duplicate_creator_earning(monkeypatch):
    monkeypatch.setenv("CREATOR_EARNINGS_ENABLED", "true")
    spend = PaidCoinSpend(
        id=9,
        transaction_id=77,
        lot_id=4,
        paid_cc=20,
        paid_stars_milli=40_000,
        created_at=datetime.now(timezone.utc),
    )
    existing = CreatorEarningEntry(
        id=15,
        creator_user_id=2,
        buyer_user_id=1,
        paid_coin_spend_id=9,
        source_type="author_bundle",
        source_id=55,
        gross_stars_milli=40_000,
        share_stars_milli=16_000,
        reserved_stars_milli=0,
        settled_stars_milli=0,
        available_at=datetime.now(timezone.utc),
    )
    session = RevenueSession(spends=[spend], entries=[existing])

    result = await record_creator_share_for_transaction(
        session,
        transaction_id=77,
        buyer_user_id=1,
        creator_user_id=2,
        source_type="author_bundle",
        source_id=55,
    )

    assert result.paid_cc_spent == 20
    assert result.creator_stars_milli == 0
    assert not any(isinstance(item, CreatorEarningEntry) for item in session.added)


@pytest.mark.asyncio
async def test_creator_withdrawal_skips_fully_settled_history_before_query_limit(monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    from sqlalchemy.dialects import postgresql
    from app.models.creator_revenue import CreatorStarsWithdrawalItem
    from app.services import creator_revenue

    monkeypatch.setattr(creator_revenue, "creator_withdrawals_enabled", lambda: True)
    user = SimpleNamespace(
        id=2,
        telegram_id=123,
        username="creator_name",
        role="user",
        is_blocked=False,
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
    )
    now = datetime.now(timezone.utc)
    settled_history = [
        SimpleNamespace(
            id=index,
            creator_user_id=2,
            share_stars_milli=1_000,
            reserved_stars_milli=0,
            settled_stars_milli=1_000,
            available_at=now - timedelta(days=30),
        )
        for index in range(1, 5_001)
    ]
    latest_available = SimpleNamespace(
        id=5_001,
        creator_user_id=2,
        share_stars_milli=200_000,
        reserved_stars_milli=0,
        settled_stars_milli=0,
        available_at=now - timedelta(minutes=1),
    )

    class FilteredWithdrawalSession(WithdrawalSession):
        def __init__(self, user, profile, entries):
            super().__init__(user, profile, entries)
            self.payout_query = None

        async def scalars(self, statement):
            self.payout_query = statement
            sql = str(statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )).lower()
            assert "creator_earning_entries.share_stars_milli >" in sql
            assert "creator_earning_entries.reserved_stars_milli" in sql
            assert "creator_earning_entries.settled_stars_milli" in sql
            eligible = [
                entry for entry in self.entries
                if entry.share_stars_milli
                > entry.reserved_stars_milli + entry.settled_stars_milli
            ]
            return WithdrawalResult(eligible)

    session = FilteredWithdrawalSession(
        user,
        profile,
        [*settled_history, latest_available],
    )

    request = await creator_revenue.create_creator_stars_withdrawal(session, 123)

    assert request.amount_stars == 200
    assert latest_available.reserved_stars_milli == 200_000
    assert all(entry.reserved_stars_milli == 0 for entry in settled_history)
    items = [
        item for item in session.added
        if isinstance(item, CreatorStarsWithdrawalItem)
    ]
    assert len(items) == 1
    assert items[0].earning_entry_id == latest_available.id
    assert items[0].amount_milli_stars == 200_000


@pytest.mark.asyncio
async def test_creator_withdrawal_keyset_paginates_past_more_than_five_thousand_small_entries(monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace

    from sqlalchemy.dialects import postgresql
    from app.models.creator_revenue import CreatorStarsWithdrawalItem
    from app.services import creator_revenue

    monkeypatch.setattr(creator_revenue, "creator_withdrawals_enabled", lambda: True)
    user = SimpleNamespace(
        id=2,
        telegram_id=123,
        username="creator_name",
        role="user",
        is_blocked=False,
    )
    profile = SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
    )
    now = datetime.now(timezone.utc)
    available_at = now - timedelta(minutes=1)
    small_entries = [
        SimpleNamespace(
            id=index,
            creator_user_id=2,
            share_stars_milli=10,
            reserved_stars_milli=0,
            settled_stars_milli=0,
            available_at=available_at,
        )
        for index in range(1, 5_002)
    ]
    latest_entry = SimpleNamespace(
        id=5_002,
        creator_user_id=2,
        share_stars_milli=200_000,
        reserved_stars_milli=0,
        settled_stars_milli=0,
        available_at=available_at,
    )

    class KeysetWithdrawalSession(WithdrawalSession):
        def __init__(self, user, profile, entries):
            super().__init__(user, profile, entries)
            self.eligible = list(entries)
            self.offset = 0
            self.queries = []

        async def scalars(self, statement):
            sql = str(statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )).lower()
            assert "creator_earning_entries.share_stars_milli >" in sql
            assert "creator_earning_entries.reserved_stars_milli" in sql
            assert "creator_earning_entries.settled_stars_milli" in sql
            if self.offset:
                assert "creator_earning_entries.available_at >" in sql
                assert "creator_earning_entries.id >" in sql
            self.queries.append(sql)
            rows = self.eligible[
                self.offset:self.offset + creator_revenue.PAYOUT_EARNING_BATCH_SIZE
            ]
            self.offset += len(rows)
            return WithdrawalResult(rows)

    session = KeysetWithdrawalSession(
        user,
        profile,
        [*small_entries, latest_entry],
    )

    request = await creator_revenue.create_creator_stars_withdrawal(session, 123)

    assert request.amount_stars == 250
    assert len(session.queries) == 6
    items = [
        item for item in session.added
        if isinstance(item, CreatorStarsWithdrawalItem)
    ]
    assert len(items) == 5_002
    assert sum(item.amount_milli_stars for item in items) == 250_000
    assert all(entry.reserved_stars_milli == 10 for entry in small_entries)
    assert latest_entry.reserved_stars_milli == 199_990


@pytest.mark.asyncio
async def test_creator_stars_balance_uses_one_bounded_sql_aggregate_query():
    from sqlalchemy.dialects import postgresql

    from app.services.creator_revenue import get_creator_stars_balance

    now = datetime.now(timezone.utc)

    class AggregateResult:
        def one(self):
            return (12_000, 3_000, 4_000, 5_000)

    class AggregateSession:
        def __init__(self):
            self.statements = []

        async def execute(self, statement):
            self.statements.append(statement)
            return AggregateResult()

    session = AggregateSession()
    balance = await get_creator_stars_balance(session, 42, now=now)

    assert balance.available_milli_stars == 12_000
    assert balance.pending_milli_stars == 3_000
    assert balance.reserved_milli_stars == 4_000
    assert balance.settled_milli_stars == 5_000
    assert len(session.statements) == 1

    statement = session.statements[0]
    sql = str(statement.compile(dialect=postgresql.dialect())).lower()
    assert sql.count("sum(") >= 4
    assert "case when" in sql
    assert "creator_earning_entries.share_stars_milli" in sql
    assert "creator_earning_entries.reserved_stars_milli" in sql
    assert "creator_earning_entries.settled_stars_milli" in sql
    assert statement.get_execution_options().get("autoflush") is False
