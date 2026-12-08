import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.handlers.admin_preview import apply_preview_action
from app.handlers.feed import _get_feed, _mark_preview_seen, _record_unique_view
from app.models import (
    AdminActionLog,
    AdvertisingTask,
    CreatorCollectionPurchase,
    CreatorProfile,
    FirstPurchaseBonusGrant,
    FirstPurchaseCampaign,
    Payment,
    ProfileModerationDecision,
    Transaction,
    User,
    VideoCircle,
    ViewRecord,
)
from app.services.marketplace import (
    profile_is_public,
    purchase_collection,
    set_profile_moderation,
    submit_profile_for_moderation,
)
from app.services.economy import apply_first_purchase_bonus
from app.services.retention import complete_advertising_task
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
async def test_paid_preview_is_permanently_excluded_and_promoted_to_real_view(pg_db):
    viewer_id = await pg_db.create_user(balance=100)
    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(
        author_id,
        is_paid=True,
        price=25,
    )

    async with pg_db.sessions.begin() as session:
        viewer = await session.get(User, viewer_id)
        circle = await session.get(VideoCircle, circle_id)
        await _mark_preview_seen(session, viewer, circle)

    async with pg_db.sessions.begin() as session:
        circle, total, _ = await _get_feed(
            session,
            mode="new",
            user_id=viewer_id,
        )
        assert circle is None
        assert total == 0

    async with pg_db.sessions.begin() as session:
        viewer = await session.get(User, viewer_id)
        circle = await session.get(VideoCircle, circle_id)
        assert await _record_unique_view(session, viewer, circle)

    async with pg_db.sessions() as session:
        view = await session.scalar(
            select(ViewRecord).where(
                ViewRecord.user_id == viewer_id,
                ViewRecord.videocircle_id == circle_id,
            )
        )
        circle = await session.get(VideoCircle, circle_id)
        author = await session.get(User, author_id)

    assert view.source == "feed"
    assert circle.views == 1
    assert circle.earnings == 1
    assert author.balance == 1


@pytest.mark.asyncio
async def test_previously_charged_feed_preview_is_excluded_for_legacy_users(pg_db):
    viewer_id = await pg_db.create_user(balance=100)
    author_id = await pg_db.create_user()
    circle_id = await pg_db.create_circle(author_id, is_paid=True, price=25)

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
async def test_free_collection_purchase_records_snapshot_without_balance_changes(pg_db):
    author_id = await pg_db.create_user()
    buyer_id = await pg_db.create_user(balance=50)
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
            collection_price=0,
        ))

    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        purchase, purchased_ids, created = await purchase_collection(
            session,
            buyer,
            author_id,
        )
        assert created is True
        assert purchase.amount == 0
        assert set(purchased_ids) == set(circle_ids)

    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        author = await session.get(User, author_id)
        purchase_count = await session.scalar(
            select(func.count(CreatorCollectionPurchase.id)).where(
                CreatorCollectionPurchase.buyer_id == buyer_id,
                CreatorCollectionPurchase.author_id == author_id,
            )
        )
    assert buyer.balance == 50
    assert author.balance == 0
    assert purchase_count == 1


@pytest.mark.asyncio
async def test_opposing_collection_purchases_lock_users_in_consistent_order(pg_db):
    first_user_id = await pg_db.create_user(balance=100)
    second_user_id = await pg_db.create_user(balance=100)
    await pg_db.create_circle(first_user_id)
    await pg_db.create_circle(second_user_id)
    async with pg_db.sessions.begin() as session:
        session.add_all([
            CreatorProfile(
                user_id=first_user_id,
                nickname="First Author",
                description="",
                moderation_status="approved",
                collection_price=10,
            ),
            CreatorProfile(
                user_id=second_user_id,
                nickname="Second Author",
                description="",
                moderation_status="approved",
                collection_price=10,
            ),
        ])

    start_together = asyncio.Barrier(2)

    async def buy_collection(buyer_id, author_id):
        async with pg_db.sessions.begin() as session:
            buyer = await session.get(User, buyer_id)
            await start_together.wait()
            purchase, _, created = await purchase_collection(
                session,
                buyer,
                author_id,
            )
            return purchase.id, created

    outcomes = await asyncio.wait_for(
        asyncio.gather(
            buy_collection(first_user_id, second_user_id),
            buy_collection(second_user_id, first_user_id),
        ),
        timeout=5,
    )
    assert all(created for _, created in outcomes)


@pytest.mark.asyncio
async def test_collection_purchase_charges_once_and_splits_commission(pg_db):
    author_id = await pg_db.create_user()
    buyer_id = await pg_db.create_user(balance=200)
    circle_id = await pg_db.create_circle(author_id)
    async with pg_db.sessions.begin() as session:
        session.add(CreatorProfile(
            user_id=author_id,
            nickname="Commission Author",
            description="",
            moderation_status="approved",
            collection_price=100,
        ))

    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        purchase, ids, created = await purchase_collection(session, buyer, author_id)
        assert created is True
        assert purchase.amount == 100
        assert purchase.creator_amount == 80
        assert purchase.commission_amount == 20
        assert ids == [circle_id]

    async with pg_db.sessions.begin() as session:
        buyer = await session.get(User, buyer_id)
        purchase, ids, created = await purchase_collection(session, buyer, author_id)
        assert created is False
        assert purchase.amount == 100
        assert ids == [circle_id]

    async with pg_db.sessions() as session:
        buyer = await session.get(User, buyer_id)
        author = await session.get(User, author_id)
        sales_count = await session.scalar(
            select(func.count(Transaction.id)).where(
                Transaction.user_id == author_id,
                Transaction.type == "collection_sale",
            )
        )
    assert buyer.balance == 100
    assert author.balance == 80
    assert sales_count == 1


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
