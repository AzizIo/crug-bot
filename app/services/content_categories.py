from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.content_engagement import CircleCategoryVote
from app.models.content_category import ContentCategory
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.models.viewrecord import ViewRecord


async def get_circle_category(
    session: AsyncSession,
    circle_id: int,
    *,
    legacy_category_id: int | None = None,
) -> tuple[str | None, int]:
    """Return the viewer consensus category, falling back to legacy metadata."""
    row = (
        await session.execute(
            select(
                ContentCategory.name,
                ContentCategory.emoji,
                func.count(CircleCategoryVote.id).label("votes"),
            )
            .join(CircleCategoryVote, CircleCategoryVote.category_id == ContentCategory.id)
            .where(
                CircleCategoryVote.videocircle_id == circle_id,
                ContentCategory.is_active.is_(True),
            )
            .group_by(ContentCategory.id, ContentCategory.name, ContentCategory.emoji, ContentCategory.sort_order)
            .order_by(func.count(CircleCategoryVote.id).desc(), ContentCategory.sort_order, ContentCategory.id)
            .limit(1)
        )
    ).first()
    if row:
        name, emoji, vote_count = row
        label = f"{emoji} {name}".strip()
        return label, int(vote_count or 0)

    if legacy_category_id is not None:
        category = await session.scalar(
            select(ContentCategory).where(
                ContentCategory.id == legacy_category_id,
                ContentCategory.is_active.is_(True),
            )
        )
        if category:
            return f"{category.emoji} {category.name}".strip(), 0
    return None, 0


async def category_vote_options(
    session: AsyncSession,
    *,
    user_id: int,
    circle_id: int,
) -> tuple[list[ContentCategory], int | None, bool]:
    circle = await session.scalar(
        select(VideoCircle)
        .join(User, User.id == VideoCircle.author_id)
        .where(
            VideoCircle.id == circle_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
            User.is_blocked.is_(False),
        )
    )
    if circle is None:
        raise ValueError("Кружок больше недоступен")
    if circle.author_id == user_id:
        raise ValueError("Нельзя отмечать категорию собственного кружка")
    viewed = await session.scalar(
        select(ViewRecord.id).where(
            ViewRecord.user_id == user_id,
            ViewRecord.videocircle_id == circle_id,
            ViewRecord.source == "feed",
        )
    )
    if viewed is None:
        raise ValueError("Сначала посмотрите кружок")
    categories = list((await session.scalars(
        select(ContentCategory)
        .where(ContentCategory.is_active.is_(True))
        .order_by(ContentCategory.sort_order, ContentCategory.id)
        .limit(40)
    )).all())
    current = await session.scalar(
        select(CircleCategoryVote.category_id).where(
            CircleCategoryVote.user_id == user_id,
            CircleCategoryVote.videocircle_id == circle_id,
        )
    )
    return categories, current, bool(categories)


async def vote_circle_category(
    session: AsyncSession,
    *,
    user_id: int,
    circle_id: int,
    category_id: int,
) -> None:
    circle_author_id = await session.scalar(
        select(VideoCircle.author_id)
        .join(User, User.id == VideoCircle.author_id)
        .where(
            VideoCircle.id == circle_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
            User.is_blocked.is_(False),
        )
    )
    if circle_author_id is None:
        raise ValueError("Кружок больше недоступен")
    if circle_author_id == user_id:
        raise ValueError("Нельзя отмечать категорию собственного кружка")
    watched = await session.scalar(
        select(ViewRecord.id).where(
            ViewRecord.user_id == user_id,
            ViewRecord.videocircle_id == circle_id,
            ViewRecord.source == "feed",
        )
    )
    if watched is None:
        raise ValueError("Сначала посмотрите кружок")
    active_category_id = await session.scalar(
        select(ContentCategory.id).where(
            ContentCategory.id == category_id,
            ContentCategory.is_active.is_(True),
        )
    )
    if active_category_id is None:
        raise ValueError("Эта категория больше недоступна")

    await session.execute(
        pg_insert(CircleCategoryVote)
        .values(
            user_id=user_id,
            videocircle_id=circle_id,
            category_id=category_id,
        )
        .on_conflict_do_update(
            constraint="uq_circle_category_vote_user_circle",
            set_={
                "category_id": category_id,
                "updated_at": func.now(),
            },
        )
    )
    await session.flush()
