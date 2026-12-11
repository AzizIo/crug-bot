import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError

from app.handlers.admin_preview import apply_preview_action
from app.handlers import admin_preview as admin_preview_handlers
from app.handlers import admin as admin_handlers, categories_admin
from app.handlers.feed import _get_feed, _record_unique_view
from app.models import (
    AdminActionLog,
    AdvertisingTask,
    ContentCategory,
    CreatorProfile,
    AuthorBundle,
    AuthorBundleItem,
    AuthorBundlePurchase,
    AuthorBundlePurchaseItem,
    FirstPurchaseBonusGrant,
    FirstPurchaseCampaign,
    Payment,
    PlatformSetting,
    ProfileModerationDecision,
    ProfileView,
    Transaction,
    User,
    VideoCircle,
    ViewRecord,
)
from app.models.complaint import Complaint
from app.models.profile_support import ProfileComplaint
from app.services.marketplace import (
    claim_next_creator_profile,
    get_or_create_profile,
    profile_is_public,
    purchase_contact,
    set_profile_moderation,
    submit_profile_for_moderation,
)
from app.services.economy import (
    apply_first_purchase_bonus,
    apply_stars_pack_payment,
    charge_feed_view,
    has_videocircle_access,
    lock_user_balances,
    refund_payment,
)
from app.services.bundles import (
    create_author_bundle,
    get_or_create_full_author_bundle,
    purchase_author_bundle,
)
from app.services.retention import complete_advertising_task
from app.services.star_pricing import get_star_prices, set_star_price
from app.services.users import reward_referrer_for_first_publication


@pytest.mark.asyncio
async def test_migration_uses_fallback_nickname_for_punctuation_only_legacy_name(pg_db):
    async with pg_db.sessions() as session:
        profile = await session.scalar(
            select(CreatorProfile)
            .join(User, User.id == CreatorProfile.user_id)
            .where(User.username == "migration-benchmark")
        )

    assert profile is not None
    assert profile.nickname == "Автор"


@pytest.mark.asyncio
async def test_feed_uses_real_postgres_filters_for_seen_own_blocked_and_unmoderated(
    pg_db,
    monkeypatch,
):
    viewer_id = await pg_db.create_user()
    author_id = await pg_db.create_user()
    blocked_author_id = await pg_db.create_user(is_blocked=True)

    eligible_id = await pg_db.create_circle(author_id)
    seen_id = await pg_db.create_circle(author_id)
    await pg_db.create_circle(viewer_id)
    await pg_db.create_circle(blocked_author_id)
    await pg_db.create_circle(author_id, status="pending", is_moderated=False)
    await pg_db.create_circle(author_id, status="approved", is_moderated=False)
    await pg_db.add_view(viewer_id, seen_id)

    # Keep this test deterministic: all ineligible rows must be filtered out
    # regardless of which random-key pivot PostgreSQL receives.
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.99)

    async with pg_db.sessions() as session:
        circle, total, _ = await _get_feed(
            session,
            mode="new",
            user_id=viewer_id,
            exclude_ids=None,
        )

        assert circle is not None
        assert circle.id == eligible_id
        assert total == 1

        exhausted, exhausted_total, _ = await _get_feed(
            session,
            mode="new",
            user_id=viewer_id,
            exclude_ids=[eligible_id],
        )
        assert exhausted is None
        assert exhausted_total == 0


@pytest.mark.asyncio
async def test_fixed_price_feed_view_charges_once_and_records_unique_view(pg_db):
    viewer_id = await pg_db.create_user(balance=100)
    poor_viewer_id = await pg_db.create_user(balance=0)
    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)

    with pytest.raises(ValueError, match="Недостаточно"):
        async with pg_db.sessions.begin() as session:
            poor_viewer = await session.get(User, poor_viewer_id)
            await charge_feed_view(session, poor_viewer, circle_id)

    async with pg_db.sessions.begin() as session:
        viewer = await session.get(User, viewer_id)
        circle = await session.get(VideoCircle, circle_id)
        first_charge = await charge_feed_view(session, viewer, circle_id)
        duplicate_charge = await charge_feed_view(session, viewer, circle_id)
        assert await _record_unique_view(session, viewer, circle)
        assert first_charge == (1, 99)
        assert duplicate_charge == (0, 99)

    async with pg_db.sessions() as session:
        view = await session.scalar(
            select(ViewRecord).where(
                ViewRecord.user_id == viewer_id,
                ViewRecord.videocircle_id == circle_id,
            )
        )
        circle = await session.get(VideoCircle, circle_id)
        author = await session.get(User, author_id)
        poor_viewer = await session.get(User, poor_viewer_id)
        failed_charges = await session.scalar(
            select(func.count(Transaction.id)).where(
                Transaction.user_id == poor_viewer_id,
                Transaction.type == "feed_view",
            )
        )

    assert view.source == "feed"
    assert circle.views == 1
    assert circle.earnings == 0
    assert author.balance == 0
    assert poor_viewer.balance == 0
    assert failed_charges == 0


@pytest.mark.asyncio
async def test_reciprocal_feed_views_lock_balances_without_deadlock(pg_db):
    first_user_id = await pg_db.create_user(balance=100)
    second_user_id = await pg_db.create_user(balance=100)
    first_circle_id = await pg_db.create_circle(first_user_id)
    second_circle_id = await pg_db.create_circle(second_user_id)
    start_together = asyncio.Barrier(2)

    async def open_circle(viewer_id: int, circle_id: int) -> None:
        async with pg_db.sessions.begin() as session:
            viewer = await session.get(User, viewer_id)
            circle = await session.get(VideoCircle, circle_id)
            await start_together.wait()
            await lock_user_balances(session, (viewer.id, circle.author_id))
            await charge_feed_view(session, viewer, circle.id)
            await _record_unique_view(session, viewer, circle)

    await asyncio.wait_for(
        asyncio.gather(
            open_circle(first_user_id, second_circle_id),
            open_circle(second_user_id, first_circle_id),
        ),
        timeout=5,
    )

    async with pg_db.sessions() as session:
        users = list(
            (
                await session.scalars(
                    select(User).where(User.id.in_([first_user_id, second_user_id]))
                )
            ).all()
        )
        transactions = list(
            (
                await session.scalars(
                    select(Transaction).where(
                        Transaction.user_id.in_([first_user_id, second_user_id])
                    )
                )
            ).all()
        )

    assert {user.balance for user in users} == {99}
    assert all(
        sum(tx.amount for tx in transactions if tx.user_id == user_id) == -1
        for user_id in (first_user_id, second_user_id)
    )


@pytest.mark.asyncio
async def test_previously_charged_feed_preview_is_excluded_for_legacy_users(pg_db):
    viewer_id = await pg_db.create_user(balance=100)
    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)

    async with pg_db.sessions.begin() as session:
        session.add(Transaction(
            user_id=viewer_id,
            amount=-1,
            type="feed_view",
            description=f"Просмотр кружка #{circle_id}",
            idempotency_key=f"feed-view:{viewer_id}:legacy-session:{circle_id}",
        ))

    async with pg_db.sessions.begin() as session:
        circle, total, _ = await _get_feed(
            session,
            mode="new",
            user_id=viewer_id,
        )

    assert circle is None
    assert total == 0


@pytest.mark.asyncio
async def test_unique_view_insert_is_idempotent_under_real_concurrency(pg_db):
    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)
    start_together = asyncio.Barrier(2)

    async def record_from_separate_connection():
        async with pg_db.sessions.begin() as session:
            user = await session.get(User, author_id)
            circle = await session.get(VideoCircle, circle_id)
            await start_together.wait()
            return await _record_unique_view(session, user, circle)

    outcomes = await asyncio.gather(
        record_from_separate_connection(),
        record_from_separate_connection(),
    )

    assert sorted(outcomes) == [False, True]

    async with pg_db.sessions() as session:
        view_count = await session.scalar(
            select(func.count(ViewRecord.id)).where(
                ViewRecord.user_id == author_id,
                ViewRecord.videocircle_id == circle_id,
            )
        )
        circle = await session.get(VideoCircle, circle_id)

    assert view_count == 1
    assert circle.views == 1
    assert circle.earnings == 0


@pytest.mark.asyncio
async def test_feed_advisory_lock_is_shared_between_postgres_connections(pg_db):
    user_id = await pg_db.create_user()
    first = pg_db.sessions()
    second = pg_db.sessions()

    try:
        async with first.begin():
            await first.execute(select(func.pg_advisory_xact_lock(184227, user_id)))
            locked_by_second = await second.scalar(
                select(func.pg_try_advisory_xact_lock(184227, user_id))
            )
            assert locked_by_second is False

        acquired_after_release = await second.scalar(
            select(func.pg_try_advisory_xact_lock(184227, user_id))
        )
        assert acquired_after_release is True
    finally:
        await second.rollback()
        await first.close()
        await second.close()


@pytest.mark.asyncio
async def test_admin_preview_serializes_conflicting_moderation_actions(
    pg_db,
    monkeypatch,
):
    admin_telegram_id = 900000001
    monkeypatch.setenv("ADMIN_IDS", str(admin_telegram_id))

    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(
        author_id,
        status="pending",
        is_moderated=False,
    )

    async def moderate(action):
        async with pg_db.sessions() as session:
            return await apply_preview_action(
                session,
                admin_telegram_id=admin_telegram_id,
                circle_id=circle_id,
                action=action,
            )

    outcomes = await asyncio.gather(
        moderate("approve"),
        moderate("reject"),
        return_exceptions=True,
    )

    successes = [item for item in outcomes if not isinstance(item, Exception)]
    failures = [item for item in outcomes if isinstance(item, Exception)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], ValueError)
    assert "уже изменён" in str(failures[0])

    async with pg_db.sessions() as session:
        circle = await session.get(VideoCircle, circle_id)
        action_count = await session.scalar(
            select(func.count(AdminActionLog.id)).where(
                AdminActionLog.videocircle_id == circle_id
            )
        )
    assert circle.status in {"approved", "rejected"}
    assert circle.is_moderated is True
    assert action_count == 1


@pytest.mark.asyncio
async def test_feed_random_key_migration_backfilled_rows_and_indexes(pg_db):
    expected_rows = int(os.getenv("EXPECTED_MIGRATION_SEED_ROWS", "0"))

    async with pg_db.sessions() as session:
        seeded_count = await session.scalar(
            select(func.count(VideoCircle.id)).where(
                VideoCircle.file_id.like("migration-seed-%")
            )
        )
        missing_keys = await session.scalar(
            select(func.count(VideoCircle.id)).where(
                VideoCircle.file_id.like("migration-seed-%"),
                VideoCircle.random_key.is_(None),
            )
        )
        invalid_keys = await session.scalar(
            select(func.count(VideoCircle.id)).where(
                VideoCircle.file_id.like("migration-seed-%"),
                (VideoCircle.random_key < 0) | (VideoCircle.random_key >= 1),
            )
        )
        indexes = set((await session.scalars(text(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = current_schema() AND tablename = 'videocircles'"
        ))).all())

    if expected_rows:
        assert seeded_count == expected_rows
    assert seeded_count >= expected_rows
    assert missing_keys == 0
    assert invalid_keys == 0
    assert {
        "ix_videocircles_random_pick",
        "ix_videocircles_popular_feed",
        "ix_videocircles_recent_feed",
    }.issubset(indexes)


@pytest.mark.asyncio
async def test_author_bundle_purchase_preserves_snapshot_price_and_access(pg_db):
    author_id = await pg_db.create_user()
    buyer_id = await pg_db.create_user(balance=200)
    circle_ids = [
        await pg_db.create_circle(author_id),
        await pg_db.create_circle(author_id),
    ]

    async with pg_db.sessions.begin() as session:
        session.add(CreatorProfile(
            user_id=author_id,
            nickname="Test Author",
            description="",
            moderation_status="approved",
        ))

    async with pg_db.sessions.begin() as session:
        bundle = await create_author_bundle(
            session,
            author_id,
            name="My bundle",
            description="A snapshot bundle",
            cover_file_id="cover-file",
            circle_ids=circle_ids,
            price=15,
        )
        bundle_id = bundle.id

    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        with pytest.raises(ValueError, match="Цена набора изменилась"):
            await purchase_author_bundle(
                session,
                buyer,
                bundle_id,
                expected_price=14,
            )

    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        purchase, purchased_items, created = await purchase_author_bundle(
            session,
            buyer,
            bundle_id,
            expected_price=15,
        )
        assert created is True
        assert purchase.amount == 15
        assert purchase.creator_amount == 0
        assert purchase.commission_amount == 15
        assert {item.videocircle_id for item in purchased_items} == set(circle_ids)

    # A newly approved circle joins the live collection, but never changes
    # the snapshot that this buyer already purchased.
    new_circle_id = await pg_db.create_circle(author_id)
    async with pg_db.sessions.begin() as session:
        bundle, live_circles = await get_or_create_full_author_bundle(session, author_id)
        assert bundle.id == bundle_id
        assert {circle.id for circle in live_circles} == {*circle_ids, new_circle_id}
        buyer = await session.get(User, buyer_id)
        repeated_purchase, old_snapshot, created = await purchase_author_bundle(
            session, buyer, bundle_id
        )
        assert created is False
        assert repeated_purchase.id == purchase.id
        assert {item.videocircle_id for item in old_snapshot} == set(circle_ids)

    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        author = await session.get(User, author_id)
        purchase_count = await session.scalar(
            select(func.count(AuthorBundlePurchase.id)).where(
                AuthorBundlePurchase.buyer_id == buyer_id,
                AuthorBundlePurchase.author_id == author_id,
            )
        )
        access = await has_videocircle_access(session, buyer, circle_ids[0])
    assert buyer.balance == 185
    assert author.balance == 0
    assert author.withdrawable_balance == 0
    assert purchase_count == 1
    assert access is True


@pytest.mark.asyncio
async def test_profile_contact_purchase_does_not_credit_author(pg_db, monkeypatch):
    monkeypatch.setenv("CONTACT_MINIMUM_CC", "10")
    author_id = await pg_db.create_user(username="profile_author")
    buyer_id = await pg_db.create_user(balance=100)

    async with pg_db.sessions.begin() as session:
        session.add(CreatorProfile(
            user_id=author_id,
            nickname="Profile Author",
            description="",
            moderation_status="approved",
            allow_contact_purchase=True,
        ))

    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        purchase, username, created = await purchase_contact(
            session,
            buyer,
            author_id,
        )
        assert created is True
        assert username == "profile_author"
        assert purchase.amount == 30
        assert purchase.creator_amount == 0
        assert purchase.commission_amount == 30

    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        author = await session.get(User, author_id)

    assert buyer.balance == 70
    assert author.balance == 0
    assert author.withdrawable_balance == 0


@pytest.mark.asyncio
async def test_full_author_bundle_automatically_tracks_all_approved_circles(pg_db):
    author_id = await pg_db.create_user()
    circle_ids = [
        await pg_db.create_circle(author_id)
        for _ in range(23)
    ]
    await pg_db.create_circle(
        author_id,
        status="pending",
        is_moderated=False,
    )
    await pg_db.create_circle(
        author_id,
        status="approved",
        is_moderated=False,
    )

    async with pg_db.sessions.begin() as session:
        bundle, circles = await get_or_create_full_author_bundle(session, author_id)
        assert bundle.is_full_collection is True
        assert bundle.name == "Полная коллекция"
        assert {circle.id for circle in circles} == set(circle_ids)
        indexed_ids = set((await session.scalars(
            select(AuthorBundleItem.videocircle_id).where(
                AuthorBundleItem.bundle_id == bundle.id
            )
        )).all())
        assert indexed_ids == set(circle_ids)

    new_circle_id = await pg_db.create_circle(author_id)
    async with pg_db.sessions.begin() as session:
        bundle, refreshed = await get_or_create_full_author_bundle(session, author_id)
        assert bundle.id == (await session.scalar(
            select(AuthorBundle.id).where(
                AuthorBundle.author_id == author_id,
                AuthorBundle.is_full_collection.is_(True),
            )
        ))
        assert {circle.id for circle in refreshed} == {*circle_ids, new_circle_id}
        indexed_ids = set((await session.scalars(
            select(AuthorBundleItem.videocircle_id).where(
                AuthorBundleItem.bundle_id == bundle.id
            )
        )).all())
        assert indexed_ids == {*circle_ids, new_circle_id}

    with pytest.raises(IntegrityError):
        async with pg_db.sessions.begin() as session:
            session.add(AuthorBundle(
                author_id=author_id,
                name="Duplicate full collection",
                description="",
                price=5,
                is_active=False,
                is_full_collection=True,
            ))
            await session.flush()


@pytest.mark.asyncio
async def test_author_bundle_purchase_history_handler_paginates_postgres_results(
    pg_db,
    monkeypatch,
):
    from app.handlers import bundles as bundle_handlers

    buyer_id = await pg_db.create_user()
    author_id = await pg_db.create_user()
    async with pg_db.sessions.begin() as session:
        session.add_all([
            AuthorBundlePurchase(
                buyer_id=buyer_id,
                author_id=author_id,
                bundle_id=None,
                amount=15,
                creator_amount=12,
                commission_amount=3,
                idempotency_key=f"pagination-purchase-{buyer_id}-{index}",
            )
            for index in range(23)
        ])
    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        telegram_id = buyer.telegram_id
    monkeypatch.setattr(bundle_handlers, "AsyncSessionLocal", pg_db.sessions)

    def callback():
        return SimpleNamespace(
            from_user=SimpleNamespace(id=telegram_id),
            message=SimpleNamespace(
                answer=AsyncMock(),
                edit_text=AsyncMock(),
            ),
            answer=AsyncMock(),
        )

    first_page = callback()
    await bundle_handlers._show_bundle_purchases_page(
        first_page,
        0,
        edit=False,
    )
    first_text = first_page.message.answer.await_args.args[0]
    first_keyboard = first_page.message.answer.await_args.kwargs["reply_markup"]
    first_callbacks = [
        button.callback_data
        for row in first_keyboard.inline_keyboard
        for button in row
    ]
    assert "Покупки 1–20 из 23." in first_text
    assert sum(
        item.startswith("author_bundle:purchase:")
        for item in first_callbacks
    ) == 20
    assert "author_bundle:purchases:page:20" in first_callbacks

    last_page = callback()
    await bundle_handlers._show_bundle_purchases_page(
        last_page,
        20,
        edit=True,
    )
    last_text = last_page.message.edit_text.await_args.args[0]
    last_keyboard = last_page.message.edit_text.await_args.kwargs["reply_markup"]
    last_callbacks = [
        button.callback_data
        for row in last_keyboard.inline_keyboard
        for button in row
    ]
    assert "Покупки 21–23 из 23." in last_text
    assert sum(
        item.startswith("author_bundle:purchase:")
        for item in last_callbacks
    ) == 3
    assert "author_bundle:purchases:page:0" in last_callbacks


@pytest.mark.asyncio
async def test_public_profile_exposes_one_full_author_collection(pg_db, monkeypatch):
    from app.handlers import bundles as bundle_handlers
    from app.handlers import profiles as profile_handlers

    author_id = await pg_db.create_user()
    viewer_id = await pg_db.create_user()
    circle_ids = [
        await pg_db.create_circle(author_id),
        await pg_db.create_circle(author_id),
    ]
    async with pg_db.sessions.begin() as session:
        session.add(CreatorProfile(
            user_id=author_id,
            nickname="Full Collection Author",
            description="",
            moderation_status="approved",
            has_approved_version=True,
        ))
    async with pg_db.sessions.begin() as session:
        bundle = await create_author_bundle(
            session,
            author_id,
            name="Legacy title is ignored",
            description="",
            cover_file_id=None,
            circle_ids=[],
            price=25,
        )
        bundle_id = bundle.id

    async with pg_db.sessions() as session:
        viewer = await session.get(User, viewer_id)
        viewer_telegram_id = viewer.telegram_id
        author = await session.get(User, author_id)
        author_telegram_id = author.telegram_id
    monkeypatch.setattr(profile_handlers, "AsyncSessionLocal", pg_db.sessions)
    monkeypatch.setattr(bundle_handlers, "AsyncSessionLocal", pg_db.sessions)

    def callback(callback_data):
        return SimpleNamespace(
            data=callback_data,
            from_user=SimpleNamespace(id=viewer_telegram_id),
            message=SimpleNamespace(
                answer=AsyncMock(),
                edit_text=AsyncMock(),
            ),
            answer=AsyncMock(),
        )

    owner_message = SimpleNamespace(answer=AsyncMock())
    await bundle_handlers._show_owned_bundle(owner_message, author_telegram_id)
    owner_text = owner_message.answer.await_args.args[0]
    owner_keyboard = owner_message.answer.await_args.kwargs["reply_markup"]
    owner_callbacks = [
        button.callback_data
        for row in owner_keyboard.inline_keyboard
        for button in row
    ]
    assert "Кружков сейчас: <b>2</b>" in owner_text
    assert "Ваша цена за весь набор: <b>25 CC</b>" in owner_text
    assert f"author_bundle:price:{bundle_id}" in owner_callbacks
    assert f"author_bundle:toggle:{bundle_id}" in owner_callbacks
    assert f"author_bundle:public:{author_id}" in owner_callbacks
    assert not any(item.startswith("author_bundle:compose:") for item in owner_callbacks)

    profile_callback = callback(f"profile_author:{author_id}")
    await profile_handlers.show_public_profile(profile_callback)
    profile_keyboard = profile_callback.message.answer.await_args.kwargs["reply_markup"]
    profile_callbacks = [
        button.callback_data
        for row in profile_keyboard.inline_keyboard
        for button in row
    ]
    assert f"author_bundle:public:{author_id}:0" in profile_callbacks

    public_callback = callback(f"author_bundle:public:{author_id}:0")
    await bundle_handlers.show_public_bundles(public_callback)
    public_text = public_callback.message.answer.await_args.args[0]
    public_keyboard = public_callback.message.answer.await_args.kwargs["reply_markup"]
    public_callbacks = [
        button.callback_data
        for row in public_keyboard.inline_keyboard
        for button in row
    ]
    assert "Одобренных кружков: <b>2</b>" in public_text
    assert "Цена за всю коллекцию: <b>25 CC</b>" in public_text
    assert public_callbacks.count(f"author_bundle:buy:{bundle_id}") == 1
    assert not any(":public:" in item and item.rsplit(":", 1)[-1].isdigit() and int(item.rsplit(":", 1)[-1]) > 0 for item in public_callbacks)


@pytest.mark.asyncio
async def test_concurrent_bundle_purchase_charges_buyer_once(pg_db):
    author_id = await pg_db.create_user()
    buyer_id = await pg_db.create_user(balance=100)
    circle_id = await pg_db.create_circle(author_id)
    async with pg_db.sessions.begin() as session:
        session.add(CreatorProfile(
            user_id=author_id,
            nickname="Concurrent Bundle Author",
            description="",
            moderation_status="approved",
        ))
        bundle = await create_author_bundle(
            session,
            author_id,
            name="Concurrent",
            description="",
            cover_file_id=None,
            circle_ids=[circle_id],
            price=25,
        )
        bundle_id = bundle.id

    start_together = asyncio.Barrier(2)

    async def purchase():
        async with pg_db.sessions.begin() as session:
            buyer = await session.get(User, buyer_id)
            await start_together.wait()
            result, items, created = await purchase_author_bundle(
                session,
                buyer,
                bundle_id,
                expected_price=25,
            )
            return result.id, len(items), created

    outcomes = await asyncio.wait_for(
        asyncio.gather(purchase(), purchase()),
        timeout=5,
    )
    assert sorted(created for _, _, created in outcomes) == [False, True]
    assert len({purchase_id for purchase_id, _, _ in outcomes}) == 1
    assert all(item_count == 1 for _, item_count, _ in outcomes)

    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        purchase_count = await session.scalar(
            select(func.count(AuthorBundlePurchase.id)).where(
                AuthorBundlePurchase.buyer_id == buyer_id,
                AuthorBundlePurchase.bundle_id == bundle_id,
            )
        )
        charge_count = await session.scalar(
            select(func.count(Transaction.id)).where(
                Transaction.user_id == buyer_id,
                Transaction.type == "author_bundle_purchase",
            )
        )
    assert buyer.balance == 75
    assert purchase_count == 1
    assert charge_count == 1


@pytest.mark.asyncio
async def test_full_bundle_automatically_excludes_foreign_and_unapproved_circles(pg_db):
    author_id = await pg_db.create_user()
    foreign_author_id = await pg_db.create_user()
    own_circle_id = await pg_db.create_circle(author_id)
    foreign_circle_id = await pg_db.create_circle(foreign_author_id)
    pending_circle_id = await pg_db.create_circle(
        author_id,
        status="pending",
        is_moderated=False,
    )
    unmoderated_circle_id = await pg_db.create_circle(
        author_id,
        status="approved",
        is_moderated=False,
    )

    async with pg_db.sessions.begin() as session:
        bundle = await create_author_bundle(
            session,
            author_id,
            name="Ignored legacy name",
            description="",
            cover_file_id=None,
            circle_ids=[foreign_circle_id, pending_circle_id, unmoderated_circle_id],
            price=10,
        )
        indexed_ids = set((await session.scalars(
            select(AuthorBundleItem.videocircle_id).where(
                AuthorBundleItem.bundle_id == bundle.id
            )
        )).all())

    assert indexed_ids == {own_circle_id}
    assert foreign_circle_id not in indexed_ids
    assert pending_circle_id not in indexed_ids
    assert unmoderated_circle_id not in indexed_ids


@pytest.mark.asyncio
async def test_admin_category_lifecycle_is_live_and_preserves_circles(
    pg_db,
    monkeypatch,
):
    admin_id = 900000001
    monkeypatch.setenv("ADMIN_IDS", str(admin_id))
    monkeypatch.setattr(categories_admin, "AsyncSessionLocal", pg_db.sessions)

    class State:
        def __init__(self, data=None):
            self.data = dict(data or {})

        async def get_data(self):
            return dict(self.data)

        async def update_data(self, data=None, **kwargs):
            self.data.update(data or {})
            self.data.update(kwargs)

        async def set_state(self, _state):
            return None

        async def clear(self):
            self.data.clear()

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=admin_id),
        text="Space",
        answer=AsyncMock(),
    )
    state = State()
    await categories_admin.receive_category_name(message, state)
    message.text = "For science fiction"
    await categories_admin.receive_category_description(message, state)
    message.text = "🚀"
    await categories_admin.receive_category_emoji(message, state)

    async with pg_db.sessions() as session:
        category = await session.scalar(
            select(ContentCategory).where(ContentCategory.name == "Space")
        )
        assert category is not None
        assert category.description == "For science fiction"
        assert category.emoji == "🚀"
        assert category.is_active is True
        category_id = category.id

    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id, category_id=category_id)
    await categories_admin._save_category_field(
        message,
        State({"category_id": category_id}),
        field="name",
        value="Space & Science",
        max_length=64,
    )

    toggle_callback = SimpleNamespace(
        data=f"admin:categories:set-active:{category_id}:0",
        from_user=SimpleNamespace(id=admin_id),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )
    await categories_admin.category_admin_select(toggle_callback, State())
    async with pg_db.sessions() as session:
        category = await session.get(ContentCategory, category_id)
        assert category.name == "Space & Science"
        assert category.is_active is False

    delete_callback = SimpleNamespace(
        data=f"admin:categories:delete-confirm:{category_id}",
        from_user=SimpleNamespace(id=admin_id),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )
    await categories_admin.confirm_category_delete(delete_callback)
    async with pg_db.sessions() as session:
        assert await session.get(ContentCategory, category_id) is None
        circle = await session.get(VideoCircle, circle_id)
    assert circle is not None
    assert circle.category_id is None


@pytest.mark.asyncio
async def test_opposing_author_bundle_purchases_lock_users_in_consistent_order(pg_db):
    first_user_id = await pg_db.create_user(balance=100)
    second_user_id = await pg_db.create_user(balance=100)
    first_circle_id = await pg_db.create_circle(first_user_id)
    second_circle_id = await pg_db.create_circle(second_user_id)
    async with pg_db.sessions.begin() as session:
        session.add_all([
            CreatorProfile(
                user_id=first_user_id,
                nickname="First Author",
                description="",
                moderation_status="approved",
            ),
            CreatorProfile(
                user_id=second_user_id,
                nickname="Second Author",
                description="",
                moderation_status="approved",
            ),
        ])
    async with pg_db.sessions.begin() as session:
        first_bundle = await create_author_bundle(
            session,
            first_user_id,
            name="First",
            description="",
            cover_file_id=None,
            circle_ids=[first_circle_id],
            price=10,
        )
        second_bundle = await create_author_bundle(
            session,
            second_user_id,
            name="Second",
            description="",
            cover_file_id=None,
            circle_ids=[second_circle_id],
            price=10,
        )
        bundle_ids = {
            first_user_id: first_bundle.id,
            second_user_id: second_bundle.id,
        }

    start_together = asyncio.Barrier(2)

    async def buy_bundle(buyer_id, author_id):
        async with pg_db.sessions.begin() as session:
            buyer = await session.get(User, buyer_id)
            await start_together.wait()
            purchase, _, created = await purchase_author_bundle(
                session, buyer, bundle_ids[author_id]
            )
            return purchase.id, created

    outcomes = await asyncio.wait_for(
        asyncio.gather(
            buy_bundle(first_user_id, second_user_id),
            buy_bundle(second_user_id, first_user_id),
        ),
        timeout=5,
    )
    assert all(created for _, created in outcomes)


@pytest.mark.asyncio
async def test_category_deletion_preserves_publication_without_category(pg_db):
    author_id = await pg_db.create_user()
    category_id = await pg_db.create_category(name="Legacy category")
    circle_id = await pg_db.create_circle(author_id, category_id=category_id)

    async with pg_db.sessions.begin() as session:
        await session.execute(
            delete(ContentCategory).where(ContentCategory.id == category_id)
        )

    async with pg_db.sessions() as session:
        circle = await session.get(VideoCircle, circle_id)
    assert circle is not None
    assert circle.category_id is None


@pytest.mark.asyncio
async def test_admin_category_lists_are_loaded_by_page(pg_db):
    async with pg_db.sessions() as session:
        existing_count = await session.scalar(
            select(func.count()).select_from(ContentCategory)
        )
    category_ids = [
        await pg_db.create_category(name=f"Paged category {index}")
        for index in range(categories_admin.PAGE_SIZE + 3)
    ]
    expected_total = (existing_count or 0) + len(category_ids)
    last_page_expected_offset = (
        ((expected_total - 1) // categories_admin.PAGE_SIZE)
        * categories_admin.PAGE_SIZE
        if expected_total
        else 0
    )

    async with pg_db.sessions() as session:
        first_page, total, first_offset = await categories_admin._category_page(
            session,
            0,
        )
        last_page, last_total, last_offset = await categories_admin._category_page(
            session,
            last_page_expected_offset,
        )
        clamped_page, clamped_total, clamped_offset = await categories_admin._category_page(
            session,
            10_000,
        )

    assert total == last_total == clamped_total == expected_total
    assert first_offset == 0
    assert last_offset == clamped_offset == last_page_expected_offset
    assert len(first_page) == min(categories_admin.PAGE_SIZE, expected_total)
    assert len(last_page) == expected_total - last_page_expected_offset
    assert [category.id for category in clamped_page] == [
        category.id for category in last_page
    ]


@pytest.mark.asyncio
async def test_campaign_recipient_queries_stream_bounded_pages(pg_db, monkeypatch):
    for index in range(23):
        await pg_db.create_user(
            is_blocked=index % 5 == 0,
            disable_ads=index % 3 == 0,
        )
    monkeypatch.setattr(admin_handlers, "CAMPAIGN_RECIPIENT_BATCH_SIZE", 7)

    total, max_user_id = await admin_handlers._campaign_recipient_window("ad")
    async with pg_db.sessions() as session:
        expected = list((await session.scalars(
            select(User.telegram_id)
            .where(
                User.id <= max_user_id,
                User.is_blocked.is_(False),
                User.disable_ads.is_(False),
            )
            .order_by(User.id)
        )).all())

    rows = []
    after_user_id = 0
    while True:
        page = await admin_handlers._campaign_recipient_page(
            "ad",
            after_user_id=after_user_id,
            max_user_id=max_user_id,
        )
        assert len(page) <= 7
        if not page:
            break
        assert page[0][0] > after_user_id
        rows.extend(page)
        after_user_id = page[-1][0]

    assert len(rows) == total
    assert [telegram_id for _, telegram_id in rows] == expected


@pytest.mark.asyncio
async def test_admin_complaint_queue_limits_rows_and_counts_only_visible_circles(
    pg_db,
):
    author_id = await pg_db.create_user()
    reporter_ids = [
        await pg_db.create_user(),
        await pg_db.create_user(),
    ]
    circle_ids = [
        await pg_db.create_circle(author_id)
        for _ in range(22)
    ]
    pending_circle_id = await pg_db.create_circle(
        author_id,
        status="pending",
        is_moderated=False,
    )
    async with pg_db.sessions.begin() as session:
        session.add_all([
            Complaint(
                user_id=reporter_ids[index % len(reporter_ids)],
                videocircle_id=circle_id,
                reason="Test report",
                status="open",
            )
            for index, circle_id in enumerate(circle_ids)
        ])
        session.add(Complaint(
            user_id=reporter_ids[1],
            videocircle_id=circle_ids[0],
            reason="Second report",
            status="open",
        ))
        session.add(Complaint(
            user_id=reporter_ids[0],
            videocircle_id=pending_circle_id,
            reason="Pending content",
            status="open",
        ))

    async with pg_db.sessions() as session:
        queue, counts = await admin_handlers._load_complaint_queue(session)

    assert [circle.id for circle in queue] == circle_ids[:20]
    assert counts[circle_ids[0]] == 2
    assert all(counts[circle_id] == 1 for circle_id in circle_ids[1:20])
    assert pending_circle_id not in counts


@pytest.mark.asyncio
async def test_individual_circle_prices_are_rejected_by_postgres(pg_db):
    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)
    async with pg_db.sessions() as session:
        with pytest.raises(IntegrityError, match="ck_videocircles_no_individual_price"):
            await session.execute(
                text(
                    "UPDATE videocircles SET is_paid = true, price = 25 "
                    "WHERE id = :circle_id"
                ),
                {"circle_id": circle_id},
            )
        await session.rollback()


@pytest.mark.asyncio
async def test_profile_edits_stay_pending_until_approval(pg_db):
    owner_id = await pg_db.create_user()
    admin_id = await pg_db.create_user()

    async with pg_db.sessions.begin() as session:
        profile = CreatorProfile(
            user_id=owner_id,
            nickname="Approved Name",
            description="Approved description",
            moderation_status="approved",
            has_approved_version=True,
        )
        session.add(profile)
        await session.flush()
        profile_id = profile.id

    async with pg_db.sessions.begin() as session:
        profile = await session.get(CreatorProfile, profile_id)
        await submit_profile_for_moderation(
            session,
            profile,
            nickname="Pending Name",
            description="Pending description",
        )
        assert profile.nickname == "Approved Name"
        assert profile.description == "Approved description"
        assert profile.moderation_status == "pending"
        assert profile.has_approved_version is True
        assert profile_is_public(profile) is True

    async with pg_db.sessions.begin() as session:
        profile = await session.get(CreatorProfile, profile_id)
        await set_profile_moderation(
            session,
            profile,
            "approved",
            actor_id=admin_id,
        )
        assert profile.nickname == "Pending Name"
        assert profile.description == "Pending description"
        assert profile.pending_nickname is None

    async with pg_db.sessions() as session:
        decision_count = await session.scalar(
            select(func.count(ProfileModerationDecision.id)).where(
                ProfileModerationDecision.profile_id == profile_id,
            )
        )
    assert decision_count == 2


@pytest.mark.asyncio
async def test_profile_feed_excludes_persistently_viewed_profiles_and_serializes_requests(
    pg_db,
):
    viewer_id = await pg_db.create_user()
    author_ids = [
        await pg_db.create_user(),
        await pg_db.create_user(),
    ]
    async with pg_db.sessions.begin() as session:
        session.add_all([
            CreatorProfile(
                user_id=author_id,
                nickname=f"Author {index}",
                description="",
                moderation_status="approved",
            )
            for index, author_id in enumerate(author_ids)
        ])

    async with pg_db.sessions() as session:
        viewer = await session.get(User, viewer_id)
        viewer_telegram_id = viewer.telegram_id
        eligible_count = await session.scalar(
            select(func.count(CreatorProfile.id))
            .join(User, User.id == CreatorProfile.user_id)
            .where(
                CreatorProfile.user_id != viewer_id,
                or_(
                    CreatorProfile.moderation_status == "approved",
                    and_(
                        CreatorProfile.has_approved_version.is_(True),
                        CreatorProfile.moderation_status.in_(("pending", "rejected")),
                    ),
                ),
                CreatorProfile.is_hidden.is_(False),
                User.is_blocked.is_(False),
            )
        )

    async def claim_next():
        async with pg_db.sessions.begin() as session:
            profile, _, _ = await claim_next_creator_profile(
                session,
                viewer_telegram_id,
            )
            return profile.id if profile else None

    claimed_ids = list(await asyncio.gather(claim_next(), claim_next()))
    for _ in range(max(0, (eligible_count or 0) - len(claimed_ids))):
        profile_id = await claim_next()
        assert profile_id is not None
        claimed_ids.append(profile_id)
    exhausted = await claim_next()
    async with pg_db.sessions() as session:
        view_count = await session.scalar(
            select(func.count(ProfileView.id)).where(
                ProfileView.viewer_id == viewer_id,
            )
        )

    assert all(profile_id is not None for profile_id in claimed_ids)
    assert len(claimed_ids) == len(set(claimed_ids))
    assert exhausted is None
    assert view_count == eligible_count


@pytest.mark.asyncio
async def test_advertising_task_requires_verified_channel_membership(pg_db):
    user_id = await pg_db.create_user(balance=0)
    async with pg_db.sessions.begin() as session:
        session.add(AdvertisingTask(
            code=f"pg-task-{user_id}",
            title="PostgreSQL task",
            description="Membership verification test",
            url="https://t.me/example",
            channel_id="@example",
            reward_kind="cc",
            reward_amount=5,
            is_active=True,
        ))

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        with pytest.raises(ValueError, match="подписку"):
            await complete_advertising_task(session, user, f"pg-task-{user_id}")

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        task, created = await complete_advertising_task(
            session,
            user,
            f"pg-task-{user_id}",
            membership_verified=True,
        )
        assert task.reward_amount == 5
        assert created is True
        assert user.balance == 5


@pytest.mark.asyncio
async def test_referral_reward_is_paid_once_after_first_approved_publication(
    pg_db,
    monkeypatch,
):
    monkeypatch.setenv("REFERRAL_BONUS_CC", "30")
    referrer_id = await pg_db.create_user()
    referred_id = await pg_db.create_user(referrer_id=referrer_id)

    async with pg_db.sessions.begin() as session:
        assert await reward_referrer_for_first_publication(session, referred_id) is True

    async with pg_db.sessions.begin() as session:
        assert await reward_referrer_for_first_publication(session, referred_id) is False

    async with pg_db.sessions() as session:
        referrer = await session.get(User, referrer_id)
        referred = await session.get(User, referred_id)
        referral_transactions = await session.scalar(
            select(func.count()).select_from(Transaction).where(
                Transaction.user_id == referrer_id,
                Transaction.type == "referral",
            )
        )
    assert referrer.balance == 30
    assert referred.referral_rewarded_at is not None
    assert referral_transactions == 1


@pytest.mark.asyncio
async def test_admin_star_prices_persist_in_postgres(pg_db):
    async with pg_db.sessions.begin() as session:
        await set_star_price(session, "coins:small", 137, 900000001)
        prices = await get_star_prices(session)
        assert prices["coins:small"] == 137
        assert prices["coins:medium"] == 500
        await session.execute(
            delete(PlatformSetting).where(
                PlatformSetting.setting_key == "coins:small"
            )
        )


@pytest.mark.asyncio
async def test_first_purchase_campaign_is_time_limited_and_granted_once(pg_db):
    user_id = await pg_db.create_user()
    charge_id = f"campaign-test-{user_id}"
    now = datetime.now(timezone.utc)
    async with pg_db.sessions.begin() as session:
        campaign = FirstPurchaseCampaign(
            percent=50,
            duration_hours=24,
            started_at=now,
            expires_at=now + timedelta(hours=24),
            is_active=True,
        )
        session.add_all([
            campaign,
            Payment(
                user_id=user_id,
                telegram_charge_id=charge_id,
                stars=100,
                kind="currency_pack",
                payload="coins:small",
                status="completed",
            ),
        ])
        await session.flush()
        campaign_id = campaign.id

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        result = await apply_first_purchase_bonus(
            session,
            user,
            100,
            f"stars-pack-first:{charge_id}",
        )
        assert result["applied"] is True
        assert result["bonus"] == 50

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        result = await apply_first_purchase_bonus(
            session,
            user,
            100,
            f"stars-pack-first:{charge_id}",
        )
        campaign = await session.get(FirstPurchaseCampaign, campaign_id)
        campaign.is_active = False
        assert result["applied"] is False
        assert result["bonus"] == 50

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        grants = await session.scalar(
            select(func.count(FirstPurchaseBonusGrant.id)).where(
                FirstPurchaseBonusGrant.user_id == user_id,
            )
        )
    assert user.balance == 50
    assert grants == 1


@pytest.mark.asyncio
async def test_prior_premium_payment_does_not_consume_first_coin_purchase_bonus(pg_db):
    user_id = await pg_db.create_user()
    now = datetime.now(timezone.utc)
    coin_charge_id = f"first-coin-after-premium-{user_id}"
    async with pg_db.sessions.begin() as session:
        campaign = FirstPurchaseCampaign(
            percent=25,
            duration_hours=24,
            started_at=now,
            expires_at=now + timedelta(hours=24),
            is_active=True,
        )
        session.add_all([
            campaign,
            Payment(
                user_id=user_id,
                telegram_charge_id=f"premium-before-coins-{user_id}",
                stars=500,
                kind="premium",
                payload="premium:month",
                status="completed",
            ),
            Payment(
                user_id=user_id,
                telegram_charge_id=coin_charge_id,
                stars=100,
                kind="currency_pack",
                payload="coins:small",
                status="completed",
            ),
        ])
        await session.flush()
        campaign_id = campaign.id

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        result = await apply_first_purchase_bonus(
            session,
            user,
            1000,
            f"stars-pack-first:{coin_charge_id}",
        )
        campaign = await session.get(FirstPurchaseCampaign, campaign_id)
        campaign.is_active = False

    assert result["applied"] is True
    assert result["bonus"] == 250


@pytest.mark.asyncio
async def test_refunding_currency_pack_reverses_first_purchase_bonus_atomically(pg_db):
    user_id = await pg_db.create_user()
    charge_id = f"refund-bonus-{user_id}"
    now = datetime.now(timezone.utc)
    async with pg_db.sessions.begin() as session:
        campaign = FirstPurchaseCampaign(
            percent=50,
            duration_hours=24,
            started_at=now,
            expires_at=now + timedelta(hours=24),
            is_active=True,
        )
        session.add(campaign)
        await session.flush()
        campaign_id = campaign.id

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        payment, created = await apply_stars_pack_payment(
            session,
            user,
            charge_id,
            "small",
            100,
        )
        assert created is True
        assert payment.status == "completed"
        assert user.balance == 1_500
        campaign = await session.get(FirstPurchaseCampaign, campaign_id)
        campaign.is_active = False

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        assert await refund_payment(session, user, charge_id, now)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
        grant = await session.scalar(
            select(FirstPurchaseBonusGrant).where(
                FirstPurchaseBonusGrant.user_id == user_id,
                FirstPurchaseBonusGrant.payment_id == payment.id,
            )
        )
        transactions = list((await session.scalars(
            select(Transaction)
            .where(
                Transaction.user_id == user_id,
                Transaction.idempotency_key.in_(
                    (
                        f"stars-pack-refund:{charge_id}",
                        f"first-purchase-bonus-refund:{charge_id}",
                    )
                ),
            )
            .order_by(Transaction.id)
        )).all())
        assert not await refund_payment(session, user, charge_id, now)

    assert user.balance == 0
    assert payment.status == "refunded"
    assert grant is not None
    assert grant.amount == 500
    assert [(item.type, item.amount) for item in transactions] == [
        ("stars_pack_refund", -1_000),
        ("first_purchase_bonus_refund", -500),
    ]


@pytest.mark.asyncio
async def test_stars_refund_persists_confirmation_before_local_ledger_update(
    pg_db,
    monkeypatch,
):
    from app.handlers import premium as premium_handlers
    from app.services.economy import refund_payment as apply_refund_payment

    user_id = await pg_db.create_user()
    charge_id = f"confirmed-refund-{user_id}"
    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await apply_stars_pack_payment(session, user, charge_id, "small", 100)

    bot = SimpleNamespace(refund_star_payment=AsyncMock(return_value=True))

    async def fail_local_finalization(*_args, **_kwargs):
        raise RuntimeError("local ledger temporarily unavailable")

    monkeypatch.setattr(
        premium_handlers,
        "refund_payment",
        fail_local_finalization,
    )
    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        with pytest.raises(RuntimeError, match="local ledger temporarily unavailable"):
            await premium_handlers.refund_telegram_payment(
                bot,
                session,
                user,
                charge_id,
            )

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
        assert user.balance == 1_000
        assert payment.status == "refund_confirmed"
        assert payment.refund_requested_at is not None

    monkeypatch.setattr(
        premium_handlers,
        "refund_payment",
        apply_refund_payment,
    )
    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        assert await premium_handlers.refund_telegram_payment(
            bot,
            session,
            user,
            charge_id,
        )
    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
        assert user.balance == 0
        assert payment.status == "refunded"

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        assert not await premium_handlers.refund_telegram_payment(
            bot,
            session,
            user,
            charge_id,
        )
    bot.refund_star_payment.assert_awaited_once()


@pytest.mark.asyncio
async def test_unconfirmed_stars_refund_reopens_payment_without_reversing_balance(pg_db):
    from app.handlers.premium import refund_telegram_payment

    user_id = await pg_db.create_user()
    charge_id = f"rejected-refund-{user_id}"
    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await apply_stars_pack_payment(session, user, charge_id, "small", 100)

    bot = SimpleNamespace(refund_star_payment=AsyncMock(return_value=False))
    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        assert not await refund_telegram_payment(bot, session, user, charge_id)

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
    assert payment.status == "completed"
    assert payment.refund_requested_at is None
    assert user.balance == 1_000
    bot.refund_star_payment.assert_awaited_once()


@pytest.mark.asyncio
async def test_ambiguous_stars_refund_can_be_reconciled_without_second_api_call(pg_db):
    from app.handlers.premium import refund_telegram_payment
    from app.services.economy import confirm_pending_refund

    user_id = await pg_db.create_user()
    charge_id = f"ambiguous-refund-{user_id}"
    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await apply_stars_pack_payment(session, user, charge_id, "small", 100)

    bot = SimpleNamespace(
        refund_star_payment=AsyncMock(side_effect=RuntimeError("response lost"))
    )
    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        with pytest.raises(RuntimeError, match="response lost"):
            await refund_telegram_payment(bot, session, user, charge_id)

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
        assert payment.status == "refund_pending"
        assert payment.refund_requested_at is not None
        assert user.balance == 1_000
        confirmed_at = payment.refund_requested_at + timedelta(minutes=5)
        with pytest.raises(ValueError, match="ещё выполняется"):
            await confirm_pending_refund(
                session,
                user,
                charge_id,
                confirmed_at - timedelta(seconds=1),
            )
        assert await confirm_pending_refund(
            session,
            user,
            charge_id,
            confirmed_at,
        )

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
    assert payment.status == "refunded"
    assert user.balance == 0
    bot.refund_star_payment.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("external_result", "expected_status", "expected_balance"),
    [
        ("confirmed", "refunded", 0),
        ("not_refunded", "completed", 1_000),
    ],
)
async def test_admin_can_reconcile_stale_stars_refund(
    pg_db,
    monkeypatch,
    external_result,
    expected_status,
    expected_balance,
):
    from app.handlers import admin as admin_handlers

    admin_id = 987654321
    monkeypatch.setenv("ADMIN_IDS", str(admin_id))
    user_id = await pg_db.create_user()
    charge_id = f"admin-reconcile-{user_id}-{external_result}"
    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        await apply_stars_pack_payment(session, user, charge_id, "small", 100)
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
        payment.status = "refund_pending"
        payment.refund_requested_at = datetime.now(timezone.utc) - timedelta(minutes=6)

    async with pg_db.sessions() as session:
        payment = await session.scalar(
            select(Payment).where(Payment.telegram_charge_id == charge_id)
        )
        payment_id = payment.id
    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", pg_db.sessions)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=admin_id),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await admin_handlers._reconcile_admin_payment_refund(
        callback,
        str(user_id),
        str(payment_id),
        external_result,
    )

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        payment = await session.get(Payment, payment_id)
    assert payment.status == expected_status
    assert user.balance == expected_balance
    callback.message.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_first_purchase_campaign_does_not_grant_bonus(pg_db):
    user_id = await pg_db.create_user()
    charge_id = f"expired-campaign-{user_id}"
    now = datetime.now(timezone.utc)
    async with pg_db.sessions.begin() as session:
        campaign = FirstPurchaseCampaign(
            percent=50,
            duration_hours=24,
            started_at=now - timedelta(days=2),
            expires_at=now - timedelta(days=1),
            is_active=True,
        )
        session.add_all([
            campaign,
            Payment(
                user_id=user_id,
                telegram_charge_id=charge_id,
                stars=100,
                kind="currency_pack",
                payload="coins:small",
                status="completed",
            ),
        ])

    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        result = await apply_first_purchase_bonus(
            session,
            user,
            100,
            f"stars-pack-first:{charge_id}",
        )
        assert result["applied"] is False
        assert result["bonus"] == 0

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        grant_count = await session.scalar(
            select(func.count(FirstPurchaseBonusGrant.id)).where(
                FirstPurchaseBonusGrant.user_id == user_id,
            )
        )
    assert user.balance == 0
    assert grant_count == 0


@pytest.mark.asyncio
async def test_admin_profile_review_and_complaint_queues_are_paginated(
    pg_db,
    monkeypatch,
):
    admin_id = 900000002
    monkeypatch.setenv("ADMIN_IDS", str(admin_id))
    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", pg_db.sessions)

    profile_owner_ids = [await pg_db.create_user() for _ in range(26)]
    profile_ids = []
    async with pg_db.sessions.begin() as session:
        for index, owner_id in enumerate(profile_owner_ids):
            profile = CreatorProfile(
                user_id=owner_id,
                nickname=f"Pending {index:02d}",
                description="",
                moderation_status="pending",
                submitted_at=datetime.now(timezone.utc) + timedelta(seconds=index),
            )
            session.add(profile)
            await session.flush()
            profile_ids.append(profile.id)

    complaint_profile_id = profile_ids[0]
    complainer_ids = [await pg_db.create_user() for _ in range(26)]
    async with pg_db.sessions.begin() as session:
        session.add_all([
            ProfileComplaint(
                complainer_id=user_id,
                profile_id=complaint_profile_id,
                reason="spam",
                status="open",
            )
            for user_id in complainer_ids
        ])

    def callback(callback_data):
        return SimpleNamespace(
            data=callback_data,
            from_user=SimpleNamespace(id=admin_id),
            message=SimpleNamespace(edit_text=AsyncMock()),
            answer=AsyncMock(),
        )

    first_profiles_page = callback("admin:profile_queue")
    await admin_handlers.admin_callbacks(first_profiles_page, None)
    first_profiles_text = first_profiles_page.message.edit_text.await_args.args[0]
    first_profiles_keyboard = first_profiles_page.message.edit_text.await_args.kwargs[
        "reply_markup"
    ]
    first_profiles_callbacks = [
        button.callback_data
        for row in first_profiles_keyboard.inline_keyboard
        for button in row
    ]
    assert "Показано 1–25 из 26." in first_profiles_text
    assert "admin:profile_queue:page:25" in first_profiles_callbacks

    last_profiles_page = callback("admin:profile_queue:page:25")
    await admin_handlers.admin_callbacks(last_profiles_page, None)
    last_profiles_text = last_profiles_page.message.edit_text.await_args.args[0]
    last_profiles_keyboard = last_profiles_page.message.edit_text.await_args.kwargs[
        "reply_markup"
    ]
    last_profiles_callbacks = [
        button.callback_data
        for row in last_profiles_keyboard.inline_keyboard
        for button in row
    ]
    assert "Показано 26–26 из 26." in last_profiles_text
    assert f"admin:profile_review:{profile_ids[-1]}" in last_profiles_callbacks
    assert "admin:profile_queue:page:0" in last_profiles_callbacks

    first_complaints_page = callback("admin:profile_complaints")
    await admin_handlers.admin_callbacks(first_complaints_page, None)
    first_complaints_text = first_complaints_page.message.edit_text.await_args.args[0]
    first_complaints_keyboard = first_complaints_page.message.edit_text.await_args.kwargs[
        "reply_markup"
    ]
    first_complaints_callbacks = [
        button.callback_data
        for row in first_complaints_keyboard.inline_keyboard
        for button in row
    ]
    assert "Показано 1–25 из 26." in first_complaints_text
    assert "admin:profile_complaints:page:25" in first_complaints_callbacks

    last_complaints_page = callback("admin:profile_complaints:page:25")
    await admin_handlers.admin_callbacks(last_complaints_page, None)
    last_complaints_text = last_complaints_page.message.edit_text.await_args.args[0]
    last_complaints_keyboard = last_complaints_page.message.edit_text.await_args.kwargs[
        "reply_markup"
    ]
    last_complaints_callbacks = [
        button.callback_data
        for row in last_complaints_keyboard.inline_keyboard
        for button in row
    ]
    assert "Показано 26–26 из 26." in last_complaints_text
    assert "admin:profile_complaints:page:0" in last_complaints_callbacks


@pytest.mark.asyncio
async def test_admin_advertising_tasks_are_paginated(pg_db, monkeypatch):
    admin_id = 900000001
    monkeypatch.setenv("ADMIN_IDS", str(admin_id))
    monkeypatch.setattr(admin_handlers, "AsyncSessionLocal", pg_db.sessions)

    task_ids = []
    async with pg_db.sessions() as session:
        existing_task_count = await session.scalar(
            select(func.count()).select_from(AdvertisingTask)
        )
    expected_total = (existing_task_count or 0) + 26
    async with pg_db.sessions.begin() as session:
        for index in range(26):
            task = AdvertisingTask(
                code=f"pagination-test-{index}",
                title=f"Pagination test {index}",
                description="Integration fixture",
                url="https://example.com",
                reward_amount=0,
            )
            session.add(task)
            await session.flush()
            task_ids.append(task.id)

    def callback(callback_data):
        return SimpleNamespace(
            data=callback_data,
            from_user=SimpleNamespace(id=admin_id),
            message=SimpleNamespace(edit_text=AsyncMock()),
            answer=AsyncMock(),
        )

    try:
        first_page = callback("admin:advertising_tasks")
        await admin_handlers.admin_callbacks(first_page, None)
        first_text = first_page.message.edit_text.await_args.args[0]
        first_keyboard = first_page.message.edit_text.await_args.kwargs[
            "reply_markup"
        ]
        first_callbacks = [
            button.callback_data
            for row in first_keyboard.inline_keyboard
            for button in row
        ]
        assert f"Показано 1–25 из {expected_total}." in first_text
        assert "admin:advertising_tasks:page:25" in first_callbacks

        last_page = callback("admin:advertising_tasks:page:25")
        await admin_handlers.admin_callbacks(last_page, None)
        last_text = last_page.message.edit_text.await_args.args[0]
        last_keyboard = last_page.message.edit_text.await_args.kwargs[
            "reply_markup"
        ]
        last_callbacks = [
            button.callback_data
            for row in last_keyboard.inline_keyboard
            for button in row
        ]
        expected_page_end = min(50, expected_total)
        assert f"Показано 26–{expected_page_end} из {expected_total}." in last_text
        assert f"admin:advertising_task_set:{task_ids[0]}:0" in last_callbacks
        assert "admin:advertising_tasks:page:0" in last_callbacks
    finally:
        async with pg_db.sessions.begin() as session:
            await session.execute(
                delete(AdvertisingTask).where(AdvertisingTask.id.in_(task_ids))
            )


@pytest.mark.asyncio
async def test_reactivation_targets_all_inactive_users_and_cannot_be_opted_out(
    pg_db,
    monkeypatch,
):
    from app.services import reactivation

    due_id = await pg_db.create_user(disable_ads=True)
    legacy_disabled_id = await pg_db.create_user(disable_reactivation=True)
    blocked_id = await pg_db.create_user(is_blocked=True)
    active_id = await pg_db.create_user()

    # Keep simulated time behind migration-seeded users so only this test's
    # explicitly aged recipients can enter the notification batch.
    now = datetime.now(timezone.utc) - timedelta(hours=10)
    async with pg_db.sessions.begin() as session:
        for user_id in (due_id, legacy_disabled_id, blocked_id):
            user = await session.get(User, user_id)
            user.last_activity_at = now - timedelta(hours=8)
        active = await session.get(User, active_id)
        active.last_activity_at = now

    async with pg_db.sessions() as session:
        due_user = await session.get(User, due_id)
        legacy_disabled_user = await session.get(User, legacy_disabled_id)
        due_telegram_id = due_user.telegram_id
        legacy_disabled_telegram_id = legacy_disabled_user.telegram_id

    monkeypatch.setattr(reactivation, "AsyncSessionLocal", pg_db.sessions)
    monkeypatch.setenv("REACTIVATION_ENABLED", "true")
    monkeypatch.setenv("REACTIVATION_INACTIVE_HOURS", "1")
    monkeypatch.setenv("REACTIVATION_REPEAT_HOURS", "1")

    class Bot:
        def __init__(self):
            self.sent = []

        async def send_message(self, chat_id, text, reply_markup=None):
            self.sent.append((chat_id, text, reply_markup))

    bot = Bot()
    first = await reactivation.send_due_reactivation_notifications(bot, now=now)
    assert first == {"claimed": 2, "delivered": 2, "blocked": 0, "failed": 0}
    assert {item[0] for item in bot.sent} == {
        due_telegram_id,
        legacy_disabled_telegram_id,
    }
    assert all(item[1] == "Кружки ждут тебя 😘" for item in bot.sent)
    callbacks = [
        button.callback_data
        for row in bot.sent[0][2].inline_keyboard
        for button in row
    ]
    assert "feed:new" in callbacks
    assert "notifications:reactivation:disable" not in callbacks

    async with pg_db.sessions() as session:
        due_user = await session.get(User, due_id)
        legacy_disabled = await session.get(User, legacy_disabled_id)
        blocked = await session.get(User, blocked_id)
        assert due_user.last_reactivation_at == now
        assert due_user.reactivation_claimed_at is None
        assert legacy_disabled.last_reactivation_at == now
        assert legacy_disabled.reactivation_claimed_at is None
        assert blocked.last_reactivation_at is None
        assert due_user.disable_ads is True
        # The legacy flag is ignored by the scheduler; the migration clears it.
        assert legacy_disabled.disable_reactivation is True

    # Neither inactive recipient is sent again before the one-hour repeat window.
    second = await reactivation.send_due_reactivation_notifications(
        bot,
        now=now + timedelta(minutes=30),
    )
    assert second["delivered"] == 0
    assert len(bot.sent) == 2

    # Fresh visits restart the inactivity clock for both recipients.
    async with pg_db.sessions.begin() as session:
        due_user = await session.get(User, due_id)
        due_user.last_activity_at = now + timedelta(minutes=30)
        legacy_disabled = await session.get(User, legacy_disabled_id)
        legacy_disabled.last_activity_at = now + timedelta(minutes=30)
        active_user = await session.get(User, active_id)
        active_user.last_activity_at = now + timedelta(hours=8, minutes=30)

    early = await reactivation.send_due_reactivation_notifications(
        bot,
        now=now + timedelta(minutes=80),
    )
    assert early["delivered"] == 0
    after_new_idle_period = await reactivation.send_due_reactivation_notifications(
        bot,
        now=now + timedelta(minutes=90),
    )
    assert after_new_idle_period["delivered"] == 2
    assert len(bot.sent) == 4


@pytest.mark.asyncio
async def test_reactivation_marks_telegram_forbidden_users_as_blocked(
    pg_db,
    monkeypatch,
):
    from aiogram.exceptions import TelegramForbiddenError

    from app.services import reactivation

    user_id = await pg_db.create_user()
    now = datetime.now(timezone.utc)
    async with pg_db.sessions.begin() as session:
        user = await session.get(User, user_id)
        user.last_activity_at = now - timedelta(hours=10)
        telegram_id = user.telegram_id

    monkeypatch.setattr(reactivation, "AsyncSessionLocal", pg_db.sessions)
    monkeypatch.setenv("REACTIVATION_ENABLED", "true")
    monkeypatch.setenv("REACTIVATION_INACTIVE_HOURS", "1")

    class Bot:
        async def send_message(self, chat_id, text, reply_markup=None):
            assert chat_id == telegram_id
            raise TelegramForbiddenError(method=None, message="bot was blocked")

    stats = await reactivation.send_due_reactivation_notifications(Bot(), now=now)
    assert stats == {"claimed": 1, "delivered": 0, "blocked": 1, "failed": 0}

    async with pg_db.sessions() as session:
        user = await session.get(User, user_id)
        assert user.is_blocked is False
        assert user.last_reactivation_at == now
        assert user.reactivation_claimed_at is None


@pytest.mark.asyncio
async def test_concurrent_circle_ratings_keep_counters_and_unique_rows(pg_db, monkeypatch):
    from app.handlers import feed as feed_handlers
    from app.models.rating import Rating

    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", pg_db.sessions)
    author_id = await pg_db.create_user(telegram_id=700000101)
    await pg_db.create_user(telegram_id=700000102)
    await pg_db.create_user(telegram_id=700000103)
    circle_id = await pg_db.create_circle(author_id)

    async def submit_rating(telegram_id):
        callback = SimpleNamespace(
            data=f"rate:like:{circle_id}:0",
            from_user=SimpleNamespace(id=telegram_id),
            message=SimpleNamespace(edit_reply_markup=AsyncMock()),
            answer=AsyncMock(),
        )
        state = SimpleNamespace(
            get_data=AsyncMock(return_value={"feed_index": 0, "feed_mode": "new"})
        )
        await feed_handlers.rate(callback, state)

    await asyncio.gather(
        submit_rating(700000102),
        submit_rating(700000102),
        submit_rating(700000103),
    )

    async with pg_db.sessions() as session:
        circle = await session.get(VideoCircle, circle_id)
        rating_count = await session.scalar(
            select(func.count()).select_from(Rating).where(
                Rating.videocircle_id == circle_id
            )
        )
    assert circle.likes == 2
    assert circle.dislikes == 0
    assert rating_count == 2


@pytest.mark.asyncio
async def test_rate_handler_rejects_malformed_or_unknown_reactions_without_database_access(
    monkeypatch,
):
    from app.handlers import feed as feed_handlers

    class UnexpectedSession:
        def __call__(self):
            pytest.fail("Malformed reaction must not access the database")

    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", UnexpectedSession())
    for data in (
        "rate:other:1:0",
        "rate:like:-1:0",
        "rate:like:1:٠",
        "rate:like:999999999999999999999:0",
        "rate:like:1",
    ):
        callback = SimpleNamespace(
            data=data,
            answer=AsyncMock(),
        )
        await feed_handlers.rate(callback, SimpleNamespace())
        callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_unique_views_preserve_author_xp_and_level(pg_db):
    author_id = await pg_db.create_user()
    first_viewer_id = await pg_db.create_user()
    second_viewer_id = await pg_db.create_user()
    first_circle_id = await pg_db.create_circle(author_id)
    second_circle_id = await pg_db.create_circle(author_id)
    start_together = asyncio.Barrier(2)

    async with pg_db.sessions.begin() as session:
        author = await session.get(User, author_id)
        author.xp = 99
        author.level = 1

    async def record_unique_view(viewer_id, circle_id):
        async with pg_db.sessions.begin() as session:
            viewer = await session.get(User, viewer_id)
            circle = await session.get(VideoCircle, circle_id)
            await start_together.wait()
            return await _record_unique_view(session, viewer, circle)

    outcomes = await asyncio.gather(
        record_unique_view(first_viewer_id, first_circle_id),
        record_unique_view(second_viewer_id, second_circle_id),
    )

    assert outcomes == [True, True]
    async with pg_db.sessions() as session:
        author = await session.get(User, author_id)

    assert author.xp == 101
    assert author.level == 2


@pytest.mark.asyncio
async def test_concurrent_duplicate_circle_complaints_are_idempotent(pg_db, monkeypatch):
    from app.handlers import feed as feed_handlers
    from app.models.complaint import Complaint

    author_id = await pg_db.create_user()
    reporter_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)
    async with pg_db.sessions() as session:
        reporter = await session.get(User, reporter_id)
        reporter_telegram_id = reporter.telegram_id

    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", pg_db.sessions)
    notify_admins = AsyncMock()
    monkeypatch.setattr(feed_handlers, "notify_admins", notify_admins)

    def callback():
        return SimpleNamespace(
            data=f"complain_reason:{circle_id}:spam",
            from_user=SimpleNamespace(id=reporter_telegram_id),
            bot=SimpleNamespace(),
            message=SimpleNamespace(edit_text=AsyncMock()),
            answer=AsyncMock(),
        )

    first = callback()
    second = callback()
    await asyncio.gather(
        feed_handlers.submit_complaint(first),
        feed_handlers.submit_complaint(second),
    )

    async with pg_db.sessions() as session:
        complaint_count = await session.scalar(
            select(func.count()).select_from(Complaint).where(
                Complaint.user_id == reporter_id,
                Complaint.videocircle_id == circle_id,
            )
        )
        complaint = await session.scalar(
            select(Complaint).where(
                Complaint.user_id == reporter_id,
                Complaint.videocircle_id == circle_id,
            )
        )

    assert complaint_count == 1
    assert complaint.status == "open"
    assert notify_admins.await_count == 1
    assert sorted(
        callback.answer.await_args.args[0]
        for callback in (first, second)
    ) == ["Ваша жалоба уже отправлена", "Жалоба отправлена"]


@pytest.mark.asyncio
async def test_resubmitting_closed_circle_complaint_reopens_existing_record(
    pg_db,
    monkeypatch,
):
    from app.handlers import feed as feed_handlers
    from app.models.complaint import Complaint

    author_id = await pg_db.create_user()
    reporter_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)
    async with pg_db.sessions() as session:
        reporter = await session.get(User, reporter_id)
        reporter_telegram_id = reporter.telegram_id
    async with pg_db.sessions.begin() as session:
        old = Complaint(
            user_id=reporter_id,
            videocircle_id=circle_id,
            reason="Спам",
            status="closed",
        )
        session.add(old)
        await session.flush()
        old_id = old.id

    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", pg_db.sessions)
    notify_admins = AsyncMock()
    monkeypatch.setattr(feed_handlers, "notify_admins", notify_admins)
    callback = SimpleNamespace(
        data=f"complain_reason:{circle_id}:rights",
        from_user=SimpleNamespace(id=reporter_telegram_id),
        bot=SimpleNamespace(),
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await feed_handlers.submit_complaint(callback)

    async with pg_db.sessions() as session:
        complaint = await session.get(Complaint, old_id)
        count = await session.scalar(
            select(func.count()).select_from(Complaint).where(
                Complaint.user_id == reporter_id,
                Complaint.videocircle_id == circle_id,
            )
        )
    assert count == 1
    assert complaint.status == "open"
    assert complaint.reason == "Нарушение прав"
    notify_admins.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_moderation_approval_rewards_are_reported_once(pg_db):
    from app.models.transaction import Transaction
    from app.services.moderation import award_circle_approval_rewards

    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id)
    barrier = asyncio.Barrier(2)

    async def award():
        async with pg_db.sessions() as session:
            author = await session.get(User, author_id)
            circle = await session.get(VideoCircle, circle_id)
            await barrier.wait()
            result = await award_circle_approval_rewards(session, circle, author)
            await session.commit()
            return result

    first, second = await asyncio.gather(award(), award())

    assert sorted((first[0], second[0])) == [0, 6]
    async with pg_db.sessions() as session:
        author = await session.get(User, author_id)
        transactions = await session.scalar(
            select(func.count()).select_from(Transaction).where(
                Transaction.idempotency_key == f"circle-approval-reward:{circle_id}"
            )
        )
    assert author.balance == 6
    assert transactions == 1



@pytest.mark.asyncio
async def test_bundle_purchase_waits_for_circle_moderation_before_charging(pg_db, monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "900000001")
    buyer_id = await pg_db.create_user(balance=100)
    author_id = await pg_db.create_user(referrer_id=buyer_id)
    circle_id = await pg_db.create_circle(author_id)

    async with pg_db.sessions.begin() as session:
        session.add(CreatorProfile(
            user_id=author_id,
            nickname="Moderation Race Author",
            description="",
            moderation_status="approved",
        ))
        bundle = await create_author_bundle(
            session,
            author_id,
            name="Moderation race",
            description="",
            cover_file_id=None,
            circle_ids=[circle_id],
            price=25,
        )
        bundle_id = bundle.id

    author_locked = asyncio.Event()
    release_moderation = asyncio.Event()
    purchase_started = asyncio.Event()
    original_lock_author = admin_preview_handlers.lock_author_for_moderation

    async def pause_after_author_lock(session, locked_author_id):
        author = await original_lock_author(session, locked_author_id)
        author_locked.set()
        await release_moderation.wait()
        return author

    monkeypatch.setattr(
        admin_preview_handlers,
        "lock_author_for_moderation",
        pause_after_author_lock,
    )

    async def moderate_circle():
        async with pg_db.sessions() as session:
            await apply_preview_action(
                session,
                admin_telegram_id=900000001,
                circle_id=circle_id,
                action="delete",
            )

    async def purchase_bundle():
        async with pg_db.sessions.begin() as session:
            buyer = await session.get(User, buyer_id)
            purchase_started.set()
            return await purchase_author_bundle(
                session,
                buyer,
                bundle_id,
                expected_price=25,
            )

    moderation_task = asyncio.create_task(moderate_circle())
    await asyncio.wait_for(author_locked.wait(), timeout=5)
    purchase_task = asyncio.create_task(purchase_bundle())
    await asyncio.wait_for(purchase_started.wait(), timeout=5)
    await asyncio.sleep(0.05)
    assert not purchase_task.done()

    release_moderation.set()
    await asyncio.wait_for(moderation_task, timeout=5)
    with pytest.raises(ValueError, match="одобренных кружков"):
        await asyncio.wait_for(purchase_task, timeout=5)

    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        circle = await session.get(VideoCircle, circle_id)
        purchases = await session.scalar(
            select(func.count()).select_from(AuthorBundlePurchase).where(
                AuthorBundlePurchase.buyer_id == buyer_id,
                AuthorBundlePurchase.bundle_id == bundle_id,
            )
        )
    assert buyer.balance == 100
    assert circle.status == "deleted"
    assert purchases == 0



@pytest.mark.asyncio
async def test_concurrent_first_profile_creation_serializes_on_user_row(pg_db):
    author_id = await pg_db.create_user(full_name="Concurrent profile creator")

    async def create_profile():
        async with pg_db.sessions.begin() as session:
            user = await session.get(User, author_id)
            assert user is not None
            profile = await get_or_create_profile(session, user)
            return profile.id

    profile_ids = await asyncio.gather(create_profile(), create_profile())

    assert profile_ids[0] == profile_ids[1]
    async with pg_db.sessions() as session:
        count = await session.scalar(
            select(func.count()).select_from(CreatorProfile).where(
                CreatorProfile.user_id == author_id
            )
        )
    assert count == 1
