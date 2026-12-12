import itertools
import os
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import (
    AdminActionLog,
    ContentCategory,
    User,
    VideoCircle,
    ViewRecord,
    CoinCheck,
    CoinCheckRedemption,
)
from app.models.complaint import Complaint


@pytest_asyncio.fixture
async def pg_db():
    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("TEST_DATABASE_URL is not configured")

    engine = create_async_engine(database_url, pool_size=5, max_overflow=5)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        if revision != "0029_sponsor_notification_rewards":
            pytest.fail(
                "PostgreSQL integration database must be migrated to "
                "0029_sponsor_notification_rewards; current revision: "
                f"{revision!r}"
            )

        user_ids = []
        circle_ids = []
        category_ids = []
        coin_check_ids = []
        telegram_id_counter = itertools.count()

        async def create_user(**overrides):
            values = {
                "telegram_id": time.time_ns() + next(telegram_id_counter),
                "role": "user",
                "is_blocked": False,
            }
            values.update(overrides)
            async with sessions.begin() as session:
                user = User(**values)
                session.add(user)
                await session.flush()
                user_id = user.id
            user_ids.append(user_id)
            return user_id

        async def create_circle(author_id, **overrides):
            values = {
                "author_id": author_id,
                "file_id": f"postgres-test-{time.time_ns()}",
                "title": "PostgreSQL integration test",
                "description": "Disposable test fixture",
                "category_id": None,
                "status": "approved",
                "is_moderated": True,
                "views": 0,
                "likes": 0,
                "dislikes": 0,
                "earnings": 0,
            }
            values.update(overrides)
            async with sessions.begin() as session:
                circle = VideoCircle(**values)
                session.add(circle)
                await session.flush()
                circle_id = circle.id
            circle_ids.append(circle_id)
            return circle_id

        async def create_category(**overrides):
            values = {
                "name": f"Integration category {time.time_ns()}",
                "description": "Integration fixture",
                "emoji": "🎬",
                "sort_order": 0,
                "is_active": True,
            }
            values.update(overrides)
            async with sessions.begin() as session:
                category = ContentCategory(**values)
                session.add(category)
                await session.flush()
                category_id = category.id
            category_ids.append(category_id)
            return category_id

        async def add_view(user_id, circle_id):
            async with sessions.begin() as session:
                session.add(ViewRecord(
                    user_id=user_id,
                    videocircle_id=circle_id,
                    source="feed",
                ))

        def track_coin_check(coin_check_id):
            coin_check_ids.append(coin_check_id)

        db = SimpleNamespace(
            engine=engine,
            sessions=sessions,
            create_user=create_user,
            create_circle=create_circle,
            create_category=create_category,
            add_view=add_view,
            track_coin_check=track_coin_check,
        )
        yield db
    finally:
        if "user_ids" in locals():
            async with sessions.begin() as session:
                if circle_ids:
                    await session.execute(
                        delete(ViewRecord).where(ViewRecord.videocircle_id.in_(circle_ids))
                    )
                    await session.execute(
                        delete(Complaint).where(
                            Complaint.videocircle_id.in_(circle_ids)
                        )
                    )
                    await session.execute(
                        delete(AdminActionLog).where(
                            AdminActionLog.videocircle_id.in_(circle_ids)
                        )
                    )
                    await session.execute(
                        delete(VideoCircle).where(VideoCircle.id.in_(circle_ids))
                    )
                if category_ids:
                    await session.execute(
                    delete(ContentCategory).where(
                        ContentCategory.id.in_(category_ids)
                    )
                    )
                if coin_check_ids:
                    await session.execute(delete(CoinCheckRedemption).where(CoinCheckRedemption.coin_check_id.in_(coin_check_ids)))
                    await session.execute(delete(CoinCheck).where(CoinCheck.id.in_(coin_check_ids)))
                if user_ids:
                    await session.execute(delete(User).where(User.id.in_(user_ids)))
        await engine.dispose()
