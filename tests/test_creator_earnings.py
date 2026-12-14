from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.models import Transaction
from app.services import creator_earnings
from app.services.creator_earnings import (
    CreatorEarningsNotFound,
    CreatorEarningsReport,
    EarningsHistoryEntry,
    EarningsHistoryPage,
    PurchaseTotals,
    get_creator_earnings,
    get_creator_earnings_history,
    preview_future_creator_share,
)


class _Result:
    def __init__(self, value=None, rows=None):
        self._value = value
        self._rows = list(rows or [])

    def one(self):
        return self._value

    def mappings(self):
        return self

    def all(self):
        return self._rows

    def one_or_none(self):
        return self._value


class _ReadOnlySession:
    def __init__(self, *, scalar_values=(), execute_values=()):
        self.scalar_values = list(scalar_values)
        self.execute_values = list(execute_values)
        self.scalar_statements = []
        self.execute_statements = []

    async def scalar(self, statement):
        self.scalar_statements.append(statement)
        return self.scalar_values.pop(0)

    async def execute(self, statement):
        self.execute_statements.append(statement)
        value = self.execute_values.pop(0)
        return value if isinstance(value, _Result) else _Result(value=value)

    def add(self, *_args, **_kwargs):
        raise AssertionError("creator earnings reporting must never write")

    async def flush(self, *_args, **_kwargs):
        raise AssertionError("creator earnings reporting must never flush")

    async def commit(self, *_args, **_kwargs):
        raise AssertionError("creator earnings reporting must never commit")


@pytest.mark.asyncio
async def test_summary_uses_persisted_bonus_and_purchase_fields(monkeypatch):
    session = _ReadOnlySession(
        scalar_values=[5],
        execute_values=[
            (120, 300),            # persisted user balance columns
            (3, 18),                 # persisted positive approval rewards
            (1, 100, 100, 0),        # legacy full-collection purchase rows
            (2, 200, 200, 0),        # current full-collection purchase rows
            (4, 40, 40, 0),          # contact openings
        ],
    )
    monkeypatch.setattr(creator_earnings, "payouts_enabled", lambda: False)

    report = await get_creator_earnings(session, 77)

    assert report.approved_circles == 5
    assert report.approval_bonus_count == 3
    assert report.approval_bonus_cc == 18
    assert report.bundle_sales == PurchaseTotals(
        count=3,
        gross_cc=300,
        platform_commission_cc=300,
        creator_share_cc=0,
    )
    assert report.contact_openings == PurchaseTotals(
        count=4,
        gross_cc=40,
        platform_commission_cc=40,
        creator_share_cc=0,
    )
    assert report.regular_balance_cc == 120
    assert report.legacy_vc_balance == 300
    assert report.payouts_enabled is False
    # The fake session raises on add/flush/commit, and every read disables autoflush.
    balance_stmt, reward_stmt = session.execute_statements[:2]
    reward_params = reward_stmt.compile().params
    assert "circle-approval-reward:" in reward_params.values()
    assert "circle_approval_reward:" in reward_params.values()
    assert "circle_approval_reward" in reward_params.values()
    assert " escape " not in str(reward_stmt).lower()
    assert all(
        statement.get_execution_options().get("autoflush") is False
        for statement in (*session.scalar_statements, *session.execute_statements)
    )
    assert "users.balance" in str(balance_stmt).lower()
    assert "users.withdrawable_balance" in str(balance_stmt).lower()


@pytest.mark.asyncio
async def test_summary_does_not_infer_bonus_from_circle_status(monkeypatch):
    session = _ReadOnlySession(
        scalar_values=[1],
        execute_values=[
            (0, 0),                # persisted user balance columns
            (0, 0),                # no persisted reward transactions
            (0, 0, 0, 0),
            (0, 0, 0, 0),
            (0, 0, 0, 0),
        ],
    )
    monkeypatch.setattr(creator_earnings, "payouts_enabled", lambda: False)

    report = await get_creator_earnings(session, 77)

    assert report.approved_circles == 1
    assert report.approval_bonus_count == 0
    assert report.approval_bonus_cc == 0


@pytest.mark.asyncio
async def test_summary_rejects_missing_creator():
    session = _ReadOnlySession(execute_values=[None])

    with pytest.raises(CreatorEarningsNotFound):
        await get_creator_earnings(session, 77)


@pytest.mark.asyncio
async def test_history_is_owner_scoped_paginated_and_excludes_payout_details():
    created_at = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    rows = [
        {
            "kind": "transaction",
            "id": index,
            "created_at": created_at,
            "amount": 6,
            "currency": "CC",
            "creator_amount": 0,
            "commission_amount": 0,
            "status": "circle_approval_reward",
            "description": "circle approval reward",
        }
        for index in (3, 2, 1)
    ]
    session = _ReadOnlySession(execute_values=[_Result(rows=rows)])

    page = await get_creator_earnings_history(
        session,
        77,
        offset=10,
        limit=2,
    )

    assert page.offset == 10
    assert page.limit == 2
    assert len(page.items) == 2
    assert page.has_next is True
    assert [item.id for item in page.items] == [3, 2]

    statement = session.execute_statements[0]
    sql = str(statement).lower()
    params = statement.compile().params
    assert 77 in params.values()
    assert "creator_contact_purchases" in sql
    assert "creator_earning_entries" in sql
    assert "creator_withdrawals" in sql
    assert "source_order" in sql
    assert "payout_details" not in sql
    assert "payout_api_key" not in sql
    assert "username" not in sql
    assert statement.get_execution_options().get("autoflush") is False


@pytest.mark.asyncio
async def test_history_rejects_invalid_pagination_without_querying():
    session = _ReadOnlySession()

    with pytest.raises(ValueError):
        await get_creator_earnings_history(session, 77, offset=-1, limit=10)
    with pytest.raises(ValueError):
        await get_creator_earnings_history(session, 77, offset=0, limit=51)

    assert session.execute_statements == []


def test_future_share_preview_requires_no_default_rate_and_never_credits():
    unconfigured = preview_future_creator_share(101)
    assert unconfigured.configured is False
    assert unconfigured.estimated_creator_share_cc is None
    assert unconfigured.dry_run is True
    assert unconfigured.applied_to_balance is False

    hypothetical = preview_future_creator_share(101, 25)
    repeated = preview_future_creator_share(101, 25)
    assert hypothetical == repeated
    assert hypothetical.estimated_creator_share_cc == 25
    assert hypothetical.configured is False
    assert hypothetical.dry_run is True
    assert hypothetical.applied_to_balance is False


@pytest.mark.parametrize("percent", [-1, 100.01, float("nan"), True, "not-a-number"])
def test_future_share_preview_rejects_invalid_percentages(percent):
    with pytest.raises(ValueError):
        preview_future_creator_share(100, percent)


def test_future_share_preview_rejects_invalid_gross_amounts():
    with pytest.raises(ValueError):
        preview_future_creator_share(-1)
    with pytest.raises(ValueError):
        preview_future_creator_share(True)


class _SessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return None


@pytest.mark.asyncio
async def test_finance_screen_shows_stars_balance_and_hides_transfer_below_minimum(monkeypatch):
    monkeypatch.setenv("CREATOR_PAYOUT_MIN_STARS", "50")  # legacy deployments are promoted to 200
    from app.handlers import creator_finance
    from app.services.creator_revenue import CreatorStarsBalance

    creator = SimpleNamespace(id=77, telegram_id=123, balance=0, withdrawable_balance=0)
    session = _ReadOnlySession(scalar_values=[creator])
    report = CreatorEarningsReport(
        creator_user_id=77,
        approved_circles=0,
        approval_bonus_count=0,
        approval_bonus_cc=0,
        bundle_sales=PurchaseTotals(),
        contact_openings=PurchaseTotals(),
        regular_balance_cc=0,
        legacy_vc_balance=0,
        payouts_enabled=False,
    )
    history = EarningsHistoryPage(items=(), offset=0, limit=10, has_next=False)
    balance = CreatorStarsBalance(
        available_milli_stars=49_999,
        pending_milli_stars=1_500,
        reserved_milli_stars=0,
        settled_milli_stars=2_000,
    )
    monkeypatch.setattr(creator_finance, "AsyncSessionLocal", lambda: _SessionContext(session))
    monkeypatch.setattr(creator_finance, "get_creator_earnings", AsyncMock(return_value=report))
    monkeypatch.setattr(creator_finance, "get_creator_earnings_history", AsyncMock(return_value=history))
    monkeypatch.setattr(creator_finance, "get_creator_stars_balance", AsyncMock(return_value=balance))
    monkeypatch.setattr(creator_finance, "get_creator_stars_withdrawal_history", AsyncMock(return_value=()))
    monkeypatch.setattr(creator_finance, "creator_withdrawals_enabled", lambda: False)
    monkeypatch.setattr(creator_finance, "manual_payouts_enabled", lambda: False)

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        chat=SimpleNamespace(type="private"),
        answer=AsyncMock(),
    )
    await creator_finance.show_creator_finance(message)

    message.answer.assert_awaited_once()
    shown_text = message.answer.await_args.args[0]
    assert "Финансы автора" in shown_text
    assert "40%" in shown_text and "60%" in shown_text
    assert "становится доступным сразу" in shown_text
    assert "21-дневного периода" not in shown_text
    assert "49.999 Stars" in shown_text
    assert "На удержании: 1.5 Stars" in shown_text
    assert "Минимальный вывод — <b>200 Stars</b>" in shown_text
    assert creator_finance._finance_keyboard(history, balance, transfers_enabled=True) is None
    eligible_balance = CreatorStarsBalance(available_milli_stars=200_000)
    eligible_keyboard = creator_finance._finance_keyboard(history, eligible_balance, transfers_enabled=True)
    assert eligible_keyboard is not None
    assert eligible_keyboard.inline_keyboard[0][0].callback_data == "creator:payout:request"
    assert creator_finance._finance_keyboard(
        history,
        eligible_balance,
        transfers_enabled=True,
        has_active_withdrawal=True,
    ) is None
    assert "CC</b> — внутренняя валюта" in shown_text
    assert "Stars</b> — отдельный доход автора" in shown_text
    assert "автоматический вывод пока неактивен" not in shown_text
    assert message.answer.await_args.kwargs["reply_markup"] is None


def test_transaction_table_rejects_reuse_of_the_same_idempotency_key():
    # This schema constraint prevents reuse of an exact key. It does not merge
    # different legacy/current prefixes for the same circle; the read-only
    # report must therefore count persisted rows instead of inferring credits.
    assert Transaction.__table__.c.idempotency_key.unique is True


@pytest.mark.asyncio
async def test_postgres_report_matches_persisted_rows_and_paginates_stably(monkeypatch):
    """Exercise the real aggregate SQL when the CI PostgreSQL is available."""
    import os
    import time

    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models import (
        AuthorBundle,
        AuthorBundlePurchase,
        CreatorCollectionPurchase,
        CreatorContactPurchase,
        Transaction,
        User,
        VideoCircle,
    )

    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("TEST_DATABASE_URL is not configured")

    engine = create_async_engine(database_url, pool_size=2, max_overflow=1)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    creator_id = None
    buyer_id = None
    monkeypatch.setattr(creator_earnings, "payouts_enabled", lambda: False)

    try:
        async with sessions.begin() as session:
            creator = User(
                telegram_id=time.time_ns(),
                role="user",
                balance=120,
                withdrawable_balance=245,
            )
            buyer = User(
                telegram_id=time.time_ns() + 1,
                role="user",
                balance=0,
                withdrawable_balance=0,
            )
            session.add_all([creator, buyer])
            await session.flush()
            creator_id, buyer_id = creator.id, buyer.id

            circle = VideoCircle(
                author_id=creator.id,
                file_id=f"creator-earnings-{time.time_ns()}",
                title="Earnings integration fixture",
                description="Disposable test row",
                status="approved",
                is_moderated=True,
                views=0,
                likes=0,
                dislikes=0,
                earnings=0,
            )
            session.add(circle)
            await session.flush()

            occurred_at = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
            from app.models.creator_withdrawal import CreatorWithdrawal

            session.add(
                CreatorWithdrawal(
                    user_id=creator.id,
                    amount_vc=80,
                    method="ton",
                    payout_details="private-integration-wallet",
                    status="pending",
                    created_at=occurred_at,
                )
            )
            session.add_all(
                [
                    Transaction(
                        user_id=creator.id,
                        amount=6,
                        type="circle_approval_reward",
                        description="Integration approval reward",
                        idempotency_key=f"circle-approval-reward:{circle.id}",
                        created_at=occurred_at,
                    ),
                    Transaction(
                        user_id=creator.id,
                        amount=-80,
                        type="creator_withdrawal_reserved",
                        description="Reserve legacy VC withdrawal",
                        idempotency_key=f"creator-earnings-withdrawal:{time.time_ns()}",
                        created_at=occurred_at,
                    ),
                    Transaction(
                        user_id=creator.id,
                        amount=25,
                        type="withdrawable_bundle_sale",
                        description="Legacy creator VC earning",
                        idempotency_key=f"creator-earnings-vc-credit:{time.time_ns()}",
                        created_at=occurred_at,
                    ),
                ]
            )
            session.add(
                CreatorCollectionPurchase(
                    buyer_id=buyer.id,
                    author_id=creator.id,
                    amount=100,
                    creator_amount=0,
                    commission_amount=100,
                    idempotency_key=f"creator-earnings-legacy:{time.time_ns()}",
                    created_at=occurred_at,
                )
            )
            bundle = AuthorBundle(
                author_id=creator.id,
                name="Integration full collection",
                description="Disposable test bundle",
                price=200,
                is_active=True,
                is_full_collection=True,
            )
            session.add(bundle)
            await session.flush()
            session.add(
                AuthorBundlePurchase(
                    buyer_id=buyer.id,
                    author_id=creator.id,
                    bundle_id=bundle.id,
                    amount=200,
                    creator_amount=0,
                    commission_amount=200,
                    idempotency_key=f"creator-earnings-current:{time.time_ns()}",
                    created_at=occurred_at,
                )
            )
            # Simulate a historical purchase whose bundle was later deleted
            # (bundle_id uses ON DELETE SET NULL). It must remain in totals.
            session.add(
                AuthorBundlePurchase(
                    buyer_id=buyer.id,
                    author_id=creator.id,
                    bundle_id=None,
                    amount=60,
                    creator_amount=0,
                    commission_amount=60,
                    idempotency_key=f"creator-earnings-detached:{time.time_ns()}",
                    created_at=occurred_at,
                )
            )
            session.add(
                CreatorContactPurchase(
                    buyer_id=buyer.id,
                    author_id=creator.id,
                    amount=40,
                    creator_amount=0,
                    commission_amount=40,
                    username="private-test-username",
                    idempotency_key=f"creator-earnings-contact:{time.time_ns()}",
                    created_at=occurred_at,
                )
            )
            await session.flush()

            # Simulate unrelated dirty ORM state in the caller's session.
            # Finance reads must not autoflush it or report it as persisted.
            creator.balance = 999
            creator.withdrawable_balance = 999
            report = await get_creator_earnings(session, creator.id)
            first_page = await get_creator_earnings_history(
                session,
                creator.id,
                offset=0,
                limit=2,
            )
            second_page = await get_creator_earnings_history(
                session,
                creator.id,
                offset=2,
                limit=2,
            )
            third_page = await get_creator_earnings_history(
                session,
                creator.id,
                offset=4,
                limit=2,
            )
            fourth_page = await get_creator_earnings_history(
                session,
                creator.id,
                offset=6,
                limit=2,
            )

            assert report.approved_circles == 1
            assert report.approval_bonus_count == 1
            assert report.approval_bonus_cc == 6
            assert report.bundle_sales == PurchaseTotals(3, 360, 360, 0)
            assert report.contact_openings == PurchaseTotals(1, 40, 40, 0)
            assert report.regular_balance_cc == 120
            assert report.legacy_vc_balance == 245
            assert first_page.has_next is True
            assert second_page.has_next is True
            assert third_page.has_next is True
            assert fourth_page.has_next is False
            observed = [
                (item.kind, item.amount, item.currency)
                for item in (
                    *first_page.items,
                    *second_page.items,
                    *third_page.items,
                    *fourth_page.items,
                )
            ]
            assert observed == [
                ("transaction", 25, "VC"),
                ("transaction", -80, "VC"),
                ("transaction", 6, "CC"),
                ("bundle_sale", 100, "CC"),
                ("bundle_sale", 60, "CC"),
                ("bundle_sale", 200, "CC"),
                ("contact_sale", 40, "CC"),
                ("withdrawal", 80, "VC"),
            ]
            assert (
                len(first_page.items)
                == len(second_page.items)
                == len(third_page.items)
                == len(fourth_page.items)
                == 2
            )
            all_entries = (
                *first_page.items,
                *second_page.items,
                *third_page.items,
                *fourth_page.items,
            )
            assert all(
                "private-integration-wallet" not in entry.description
                for entry in all_entries
            )
    finally:
        if creator_id is not None and buyer_id is not None:
            async with sessions.begin() as session:
                # The two disposable users are unique to this test. Cascades
                # remove only the purchases, circle, transaction, and bundle
                # rows created for these IDs.
                await session.execute(
                    delete(User).where(User.id.in_([creator_id, buyer_id]))
                )
        await engine.dispose()


def test_history_renders_legacy_vc_transactions_as_archived_records():
    from app.handlers.creator_finance import _format_history

    entry = EarningsHistoryEntry(
        id=9,
        kind="transaction",
        created_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
        amount=-80,
        currency="VC",
        creator_amount=0,
        commission_amount=0,
        status="creator_withdrawal_reserved",
        description="Reserve legacy withdrawal",
    )
    page = EarningsHistoryPage(items=(entry,), offset=0, limit=10, has_next=False)

    rendered = _format_history(page)

    assert "Архивная запись · Архивный резерв заявки" in rendered
    assert "80 VC" not in rendered
    assert "80 CC" not in rendered


@pytest.mark.asyncio
async def test_finance_command_refuses_group_chat(monkeypatch):
    from app.handlers import creator_finance

    loader = AsyncMock()
    monkeypatch.setattr(creator_finance, "_load_finance_screen", loader)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        chat=SimpleNamespace(type="group"),
        answer=AsyncMock(),
    )

    await creator_finance.show_creator_finance(message)

    message.answer.assert_awaited_once()
    assert "личном чате" in message.answer.await_args.args[0]
    loader.assert_not_awaited()


@pytest.mark.asyncio
async def test_finance_pagination_refuses_group_chat(monkeypatch):
    from app.handlers import creator_finance

    loader = AsyncMock()
    monkeypatch.setattr(creator_finance, "_load_finance_screen", loader)
    posted_message = SimpleNamespace(
        chat=SimpleNamespace(type="group"),
        answer=AsyncMock(),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=posted_message,
        data=f"{creator_finance.PAGE_CALLBACK_PREFIX}0",
        answer=AsyncMock(),
    )

    await creator_finance.show_creator_finance_page(callback)

    callback.answer.assert_awaited_once()
    assert callback.answer.await_args.kwargs.get("show_alert") is True
    posted_message.answer.assert_not_awaited()
    loader.assert_not_awaited()


def test_history_renderer_truncates_legacy_descriptions():
    from app.handlers.creator_finance import _format_history

    entry = EarningsHistoryEntry(
        id=1,
        kind="transaction",
        created_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
        amount=6,
        currency="CC",
        creator_amount=0,
        commission_amount=0,
        status="circle_approval_reward",
        description="x" * 300,
    )
    page = EarningsHistoryPage(items=(entry,), offset=0, limit=10, has_next=False)

    rendered = _format_history(page)

    assert "..." in rendered
    assert "x" * 200 not in rendered


def test_history_renderer_collapses_newlines_to_prevent_forged_entries():
    from app.handlers.creator_finance import _format_history

    entry = EarningsHistoryEntry(
        id=1,
        kind="transaction",
        created_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
        amount=-5,
        currency="CC",
        creator_amount=0,
        commission_amount=0,
        status="refund",
        description="Refund processed\nFake entry: +999 CC",
    )
    page = EarningsHistoryPage(items=(entry,), offset=0, limit=10, has_next=False)

    rendered = _format_history(page)

    assert len(rendered.splitlines()) == 2  # heading + one real ledger row
    assert "Refund processed Fake entry: +999 CC" in rendered


@pytest.mark.asyncio
async def test_history_has_next_respects_the_maximum_offset():
    rows = [
        {
            "kind": "transaction",
            "source_order": 0,
            "id": index,
            "created_at": datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
            "amount": 1,
            "currency": "CC",
            "creator_amount": 0,
            "commission_amount": 0,
            "status": "daily",
            "description": "daily reward",
        }
        for index in (3, 2, 1)
    ]
    session = _ReadOnlySession(execute_values=[_Result(rows=rows)])

    page = await get_creator_earnings_history(
        session,
        77,
        offset=creator_earnings.MAX_HISTORY_OFFSET,
        limit=2,
    )

    assert len(page.items) == 2
    assert page.has_next is False


def test_history_renderer_uses_readable_labels_for_legacy_finance_types():
    from app.handlers.creator_finance import _format_history

    credited_vc = EarningsHistoryEntry(
        id=1,
        kind="transaction",
        created_at=datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc),
        amount=5,
        currency="VC",
        creator_amount=0,
        commission_amount=0,
        status="withdrawable_circle_feed_reward",
        description="Награда за публикацию кружка #12",
    )
    pending_request = EarningsHistoryEntry(
        id=2,
        kind="withdrawal",
        created_at=datetime(2026, 12, 11, 12, 1, tzinfo=timezone.utc),
        amount=80,
        currency="VC",
        creator_amount=0,
        commission_amount=0,
        status="pending",
        description="Старая заявка на вывод VC",
    )
    page = EarningsHistoryPage(
        items=(credited_vc, pending_request),
        offset=0,
        limit=10,
        has_next=False,
    )

    rendered = _format_history(page)

    assert "withdrawable_circle_feed_reward" not in rendered
    assert "Архивный бонус за одобрение кружка" in rendered
    assert "5 VC" not in rendered
    assert "80 VC" not in rendered
    assert "Архивная заявка · статус: ожидает обработки" in rendered
    assert "status: pending" not in rendered


def test_history_renderer_shows_itemized_stars_earnings_and_payout_state():
    from app.handlers.creator_finance import _format_history

    created_at = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    available = EarningsHistoryEntry(
        id=50,
        kind="creator_earning",
        created_at=created_at,
        amount=16_000,
        currency="milli-Stars",
        creator_amount=4_000,
        commission_amount=2_000,
        status="available",
        description="Доля с продажи коллекции #77",
    )
    pending = EarningsHistoryEntry(
        id=51,
        kind="creator_earning",
        created_at=created_at,
        amount=5_000,
        currency="milli-Stars",
        creator_amount=0,
        commission_amount=0,
        status="pending",
        description="Доля с платного просмотра кружка #91",
    )
    page = EarningsHistoryPage(
        items=(available, pending),
        offset=0,
        limit=10,
        has_next=False,
    )

    rendered = _format_history(page)

    assert "доля автора 16 Stars" in rendered
    assert "доступно: 10 Stars" in rendered
    assert "зарезервировано: 4 Stars" in rendered
    assert "выплачено: 2 Stars" in rendered
    assert "Доля с продажи коллекции #77" in rendered
    assert "доля автора 5 Stars" in rendered
    assert "на удержании: 5 Stars" in rendered
    assert "Доля с платного просмотра кружка #91" in rendered
