from datetime import datetime, timezone

import pytest

from app.models.creator_revenue import CreatorEarningEntry, PaidCoinSpend
from app.services.creator_revenue import (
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


@pytest.mark.asyncio
async def test_creator_receives_40_percent_of_paid_stars_only(monkeypatch):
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
        source_type="author_bundle",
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
    assert entries[0].available_at > datetime.now(timezone.utc)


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


def test_creator_share_defaults_to_40_percent_and_rejects_bad_values(monkeypatch):
    monkeypatch.delenv("CREATOR_SHARE_PERCENT", raising=False)
    assert creator_share_percent() == 40

    monkeypatch.setenv("CREATOR_SHARE_PERCENT", "101")
    with pytest.raises(ValueError, match="between 0 and 100"):
        creator_share_percent()
