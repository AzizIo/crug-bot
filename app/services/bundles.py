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
from app.services.economy import change_balance, lock_user_balances
from app.services.marketplace import is_public_author, profile_is_public
from app.services.creator_revenue import record_creator_share_for_transaction


MAX_BUNDLE_PRICE = 2_147_483_647  # CreatorProfile.collection_price is a PostgreSQL INTEGER.


def validate_bundle_price(value: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("Цена набора должна быть целым числом")
    if value < 0 or value > MAX_BUNDLE_PRICE:
        raise ValueError(f"Цена должна быть от 0 до {MAX_BUNDLE_PRICE} CC")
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


async def sync_full_author_bundle_items(
    session: AsyncSession,
    author_id: int,
    bundle: AuthorBundle,
) -> list[VideoCircle]:
    """Refresh the live full-collection index from all currently approved circles.

    Purchased snapshots live in AuthorBundlePurchaseItem and are never changed here.
    """
    circles = list((await session.scalars(
        select(VideoCircle)
        .where(
            VideoCircle.author_id == author_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
        .order_by(VideoCircle.id)
    )).all())
    by_id = {circle.id: circle for circle in circles}
    existing_items = list((await session.scalars(
        select(AuthorBundleItem).where(AuthorBundleItem.bundle_id == bundle.id)
    )).all())
    indexed = {
        item.videocircle_id: item
        for item in existing_items
        if item.videocircle_id is not None
    }
    for item in existing_items:
        circle_id = item.videocircle_id
        if circle_id is None or circle_id not in by_id:
            await session.delete(item)
    for circle in circles:
        item = indexed.get(circle.id)
        if item is None:
            session.add(AuthorBundleItem(
                bundle_id=bundle.id,
                videocircle_id=circle.id,
                file_id=circle.file_id,
                title=circle.title,
                description=circle.description,
            ))
        else:
            item.file_id = circle.file_id
            item.title = circle.title
            item.description = circle.description
    await session.flush()
    return circles


async def get_or_create_full_author_bundle(
    session: AsyncSession,
    author_id: int,
) -> tuple[AuthorBundle, list[VideoCircle]]:
    """Return the single automatic full collection for an author."""
    author = await session.scalar(
        select(User).where(User.id == author_id).with_for_update()
    )
    if not author:
        raise ValueError("Автор не найден")
    bundle = await session.scalar(
        select(AuthorBundle)
        .where(
            AuthorBundle.author_id == author_id,
            AuthorBundle.is_full_collection.is_(True),
        )
        .with_for_update()
    )
    if bundle is None:
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == author_id)
        )
        configured_price = profile.collection_price if profile else None
        bundle = AuthorBundle(
            author_id=author_id,
            name="Полная коллекция",
            description="",
            cover_file_id=profile.photo_file_id if profile else None,
            price=validate_bundle_price(configured_price if configured_price is not None else 0),
            is_active=configured_price is not None,
            is_full_collection=True,
        )
        session.add(bundle)
        await session.flush()
    circles = await sync_full_author_bundle_items(session, author_id, bundle)
    return bundle, circles


async def list_author_bundles(
    session: AsyncSession,
    author_id: int,
    *,
    active_only: bool = False,
) -> list[AuthorBundle]:
    query = select(AuthorBundle).where(
        AuthorBundle.author_id == author_id,
        AuthorBundle.is_full_collection.is_(True),
    )
    if active_only:
        query = query.where(AuthorBundle.is_active.is_(True))
    result = await session.scalars(
        query.order_by(AuthorBundle.created_at.asc(), AuthorBundle.id.asc())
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
    """Compatibility wrapper: creates/updates the one full collection.

    Legacy metadata and selected circle IDs are intentionally ignored. The live
    composition is always all approved circles owned by the author.
    """
    price = validate_bundle_price(price)
    bundle, _ = await get_or_create_full_author_bundle(session, author_id)
    bundle.price = price
    # Compatibility callers use this helper as an explicit publish/create action.
    # The Telegram flow creates the bundle separately and requires an explicit toggle.
    bundle.is_active = True
    profile = await session.scalar(
        select(CreatorProfile).where(CreatorProfile.user_id == author_id)
    )
    if profile:
        profile.collection_price = price
    await session.flush()
    return bundle


async def update_author_bundle_items(
    session: AsyncSession,
    author_id: int,
    bundle_id: int,
    circle_ids: list[int],
) -> AuthorBundle:
    raise ValueError("Состав полной коллекции формируется автоматически из всех одобренных кружков")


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
            AuthorBundle.is_full_collection.is_(True),
        )
        .with_for_update()
    )
    if not bundle:
        raise ValueError("Полная коллекция не найдена")
    if field != "price" or not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("Для полной коллекции можно изменять только цену")
    bundle.price = validate_bundle_price(value)
    profile = await session.scalar(
        select(CreatorProfile).where(CreatorProfile.user_id == author_id)
    )
    if profile:
        profile.collection_price = bundle.price
    await session.flush()
    return bundle


async def _lock_buyer_and_author(
    session: AsyncSession,
    buyer_id: int,
    author_id: int,
) -> tuple[User, User]:
    users = await lock_user_balances(session, (buyer_id, author_id))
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
    if not initial_bundle or not initial_bundle.is_full_collection:
        raise ValueError("Полная коллекция не найдена")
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
    if not bundle.is_active or not is_public_author(author):
        raise ValueError("Набор автора недоступен")
    profile = await session.scalar(
        select(CreatorProfile).where(CreatorProfile.user_id == author.id)
    )
    if not profile or profile.is_hidden or not profile_is_public(profile):
        raise ValueError("Профиль автора недоступен")

    if not bundle.is_full_collection:
        raise ValueError("Этот набор больше недоступен")
    circles = list((await session.scalars(
        select(VideoCircle)
        .where(
            VideoCircle.author_id == author.id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
        .order_by(VideoCircle.id)
    )).all())
    if not circles:
        raise ValueError("У автора пока нет одобренных кружков")
    await sync_full_author_bundle_items(session, author.id, bundle)
    price = validate_bundle_price(bundle.price)
    if buyer.balance < price:
        raise ValueError("Недостаточно Circles Coin")

    # The 40% creator share is earned only from CC traced to a completed
    # Stars top-up. Promotional and historical CC stay platform-funded.
    creator_amount = 0
    commission_amount = price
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
        for circle in circles
    ]
    session.add_all(items)
    if price:
        transaction = await change_balance(
            session,
            buyer,
            -price,
            "author_bundle_purchase",
            f"Покупка набора #{bundle.id}: {bundle.name}",
            idempotency_key=f"{idempotency_key}:buyer",
        )
        accrual = await record_creator_share_for_transaction(
            session,
            transaction_id=transaction.id,
            buyer_user_id=buyer.id,
            creator_user_id=author.id,
            source_type="author_bundle",
            source_id=purchase.id,
        )
        purchase.creator_amount = accrual.creator_cc_share
        purchase.commission_amount = price - accrual.creator_cc_share
    await session.flush()
    return purchase, items, True
