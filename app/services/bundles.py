from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.author_bundle import (
    AuthorBundle,
    AuthorBundleItem,
    AuthorBundlePurchase,
    AuthorBundlePurchaseItem,
)
from app.models.creator_profile import CreatorProfile
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.economy import MAX_BALANCE, change_balance
from app.services.marketplace import platform_commission_percent, profile_is_public


def validate_bundle_price(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("Цена набора должна быть целым числом")
    if value < 0 or value > MAX_BALANCE:
        raise ValueError(f"Цена должна быть от 0 до {MAX_BALANCE} CC")
    return value


def validate_bundle_name(value: str) -> str:
    value = " ".join((value or "").strip().split())
    if not value:
        raise ValueError("Название набора не может быть пустым")
    if len(value) > 128:
        raise ValueError("Название набора не должно превышать 128 символов")
    return value


def validate_bundle_description(value: str) -> str:
    value = (value or "").strip()
    if len(value) > 3000:
        raise ValueError("Описание набора не должно превышать 3000 символов")
    return value


async def list_author_bundles(
    session: AsyncSession,
    author_id: int,
    *,
    active_only: bool = False,
) -> list[AuthorBundle]:
    query = select(AuthorBundle).where(AuthorBundle.author_id == author_id)
    if active_only:
        query = query.where(AuthorBundle.is_active.is_(True))
    result = await session.scalars(
        query.order_by(AuthorBundle.created_at.desc(), AuthorBundle.id.desc())
    )
    return list(result.all())


async def _eligible_circles(
    session: AsyncSession,
    author_id: int,
    circle_ids: list[int],
) -> list[VideoCircle]:
    unique_ids = list(dict.fromkeys(circle_ids))
    if not unique_ids:
        raise ValueError("Выберите хотя бы один одобренный кружок")
    circles = list((await session.scalars(
        select(VideoCircle)
        .where(
            VideoCircle.id.in_(unique_ids),
            VideoCircle.author_id == author_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
        .order_by(VideoCircle.id)
    )).all())
    if len(circles) != len(unique_ids):
        raise ValueError("Набор может содержать только ваши одобренные кружки")
    return circles


async def create_author_bundle(
    session: AsyncSession,
    author_id: int,
    *,
    name: str,
    description: str,
    cover_file_id: str | None,
    circle_ids: list[int],
    price: int,
) -> AuthorBundle:
    name = validate_bundle_name(name)
    description = validate_bundle_description(description)
    price = validate_bundle_price(price)
    circles = await _eligible_circles(session, author_id, circle_ids)
    if cover_file_id is not None and len(cover_file_id) > 256:
        raise ValueError("Некорректная обложка")
    bundle = AuthorBundle(
        author_id=author_id,
        name=name,
        description=description,
        cover_file_id=cover_file_id,
        price=price,
        is_active=True,
    )
    session.add(bundle)
    await session.flush()
    session.add_all([
        AuthorBundleItem(
            bundle_id=bundle.id,
            videocircle_id=circle.id,
            file_id=circle.file_id,
            title=circle.title,
            description=circle.description,
        )
        for circle in circles
    ])
    await session.flush()
    return bundle


async def update_author_bundle_items(
    session: AsyncSession,
    author_id: int,
    bundle_id: int,
    circle_ids: list[int],
) -> AuthorBundle:
    bundle = await session.scalar(
        select(AuthorBundle)
        .where(
            AuthorBundle.id == bundle_id,
            AuthorBundle.author_id == author_id,
        )
        .with_for_update()
    )
    if not bundle:
        raise ValueError("Набор не найден")
    circles = await _eligible_circles(session, author_id, circle_ids)
    old_items = list((await session.scalars(
        select(AuthorBundleItem).where(AuthorBundleItem.bundle_id == bundle.id)
    )).all())
    existing_by_circle = {
        item.videocircle_id: item
        for item in old_items
        if item.videocircle_id is not None
    }
    new_by_circle = {circle.id: circle for circle in circles}
    for circle_id, item in existing_by_circle.items():
        if circle_id not in new_by_circle:
            await session.delete(item)
    session.add_all([
        AuthorBundleItem(
            bundle_id=bundle.id,
            videocircle_id=circle.id,
            file_id=circle.file_id,
            title=circle.title,
            description=circle.description,
        )
        for circle in circles
        if circle.id not in existing_by_circle
    ])
    await session.flush()
    return bundle


async def update_author_bundle(
    session: AsyncSession,
    author_id: int,
    bundle_id: int,
    *,
    field: str,
    value: str | int | None,
) -> AuthorBundle:
    bundle = await session.scalar(
        select(AuthorBundle)
        .where(
            AuthorBundle.id == bundle_id,
            AuthorBundle.author_id == author_id,
        )
        .with_for_update()
    )
    if not bundle:
        raise ValueError("Набор не найден")
    if field == "name" and isinstance(value, str):
        bundle.name = validate_bundle_name(value)
    elif field == "description" and isinstance(value, str):
        bundle.description = validate_bundle_description(value)
    elif field == "cover_file_id" and (isinstance(value, str) or value is None):
        if value is not None and len(value) > 256:
            raise ValueError("Некорректная обложка")
        bundle.cover_file_id = value
    elif field == "price" and isinstance(value, int) and not isinstance(value, bool):
        bundle.price = validate_bundle_price(value)
    else:
        raise ValueError("Некорректное поле набора")
    await session.flush()
    return bundle


async def _lock_buyer_and_author(
    session: AsyncSession,
    buyer_id: int,
    author_id: int,
) -> tuple[User, User]:
    users = list((await session.scalars(
        select(User)
        .where(User.id.in_({buyer_id, author_id}))
        .order_by(User.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).all())
    by_id = {user.id: user for user in users}
    buyer, author = by_id.get(buyer_id), by_id.get(author_id)
    if not buyer or not author:
        raise ValueError("Покупатель или автор не найден")
    return buyer, author


async def purchase_author_bundle(
    session: AsyncSession,
    buyer: User,
    bundle_id: int,
    *,
    expected_price: int | None = None,
) -> tuple[AuthorBundlePurchase, list[AuthorBundlePurchaseItem], bool]:
    initial_bundle = await session.get(AuthorBundle, bundle_id)
    if not initial_bundle:
        raise ValueError("Набор не найден")
    buyer, author = await _lock_buyer_and_author(
        session, buyer.id, initial_bundle.author_id
    )
    bundle = await session.scalar(
        select(AuthorBundle)
        .where(AuthorBundle.id == bundle_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not bundle:
        raise ValueError("Набор больше недоступен")

    existing = await session.scalar(
        select(AuthorBundlePurchase).where(
            AuthorBundlePurchase.buyer_id == buyer.id,
            AuthorBundlePurchase.bundle_id == bundle.id,
        )
    )
    if existing:
        items = list((await session.scalars(
            select(AuthorBundlePurchaseItem).where(
                AuthorBundlePurchaseItem.purchase_id == existing.id
            )
        )).all())
        return existing, items, False
    if expected_price is not None and bundle.price != expected_price:
        raise ValueError("Цена набора изменилась. Проверьте стоимость и подтвердите покупку снова.")
    if buyer.id == author.id:
        raise ValueError("Нельзя купить собственный набор")
    if not bundle.is_active or author.is_blocked:
        raise ValueError("Набор автора недоступен")
    profile = await session.scalar(
        select(CreatorProfile).where(CreatorProfile.user_id == author.id)
    )
    if not profile or profile.is_hidden or not profile_is_public(profile):
        raise ValueError("Профиль автора недоступен")

    rows = list((await session.execute(
        select(AuthorBundleItem, VideoCircle)
        .join(VideoCircle, VideoCircle.id == AuthorBundleItem.videocircle_id)
        .where(
            AuthorBundleItem.bundle_id == bundle.id,
            VideoCircle.author_id == author.id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
        .order_by(VideoCircle.id)
    )).all())
    if not rows:
        raise ValueError("В наборе нет доступных одобренных кружков")
    price = validate_bundle_price(bundle.price)
    if buyer.balance < price:
        raise ValueError("Недостаточно Circles Coin")

    commission_amount = price * platform_commission_percent() // 100
    creator_amount = price - commission_amount
    idempotency_key = f"author-bundle:{buyer.id}:{bundle.id}"
    purchase = AuthorBundlePurchase(
        buyer_id=buyer.id,
        author_id=author.id,
        bundle_id=bundle.id,
        amount=price,
        creator_amount=creator_amount,
        commission_amount=commission_amount,
        idempotency_key=idempotency_key,
    )
    session.add(purchase)
    await session.flush()
    items = [
        AuthorBundlePurchaseItem(
            purchase_id=purchase.id,
            videocircle_id=circle.id,
            file_id=circle.file_id,
            title=circle.title,
            description=circle.description,
        )
        for _, circle in rows
    ]
    session.add_all(items)
    if price:
        await change_balance(
            session,
            buyer,
            -price,
            "author_bundle_purchase",
            f"Покупка набора #{bundle.id}: {bundle.name}",
            idempotency_key=f"{idempotency_key}:buyer",
        )
        await change_balance(
            session,
            author,
            creator_amount,
            "author_bundle_sale",
            f"Продажа набора #{bundle.id}",
            idempotency_key=f"{idempotency_key}:author",
        )
    await session.flush()
    return purchase, items, True
