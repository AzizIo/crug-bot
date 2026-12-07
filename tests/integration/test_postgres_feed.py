import asyncio
import os

import pytest
from sqlalchemy import func, select, text

from app.handlers.admin_preview import apply_preview_action
from app.handlers.feed import _get_feed, _record_unique_view
from app.models import AdminActionLog, User, VideoCircle, ViewRecord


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
