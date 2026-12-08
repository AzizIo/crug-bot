import os
import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.creator_collection_purchase import CreatorCollectionPurchase, CreatorCollectionPurchaseItem
from app.models.creator_contact_purchase import CreatorContactPurchase
from app.models.creator_profile import CreatorProfile
from app.models.transaction import Transaction
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.models.videocircle_purchase import VideoCirclePurchase
from app.services.economy import change_balance


NICKNAME_RE = re.compile(r"^[^<>@/\n\r]{2,32}$")
URL_RE = re.compile(r"(?i)(https?://|t\.me/|www\.)")


def configured_int(name: str, default: int, *, minimum: int = 0, maximum: int = 1_000_000) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def collection_discount_percent() -> int:
    return configured_int("COLLECTION_DISCOUNT_PERCENT", 20, minimum=0, maximum=99)


def platform_commission_percent() -> int:
    return configured_int("MARKETPLACE_COMMISSION_PERCENT", 20, minimum=0, maximum=100)


def contact_minimum_cc() -> int:
    return configured_int("CONTACT_MINIMUM_CC", 10, minimum=1)


def contact_collection_multiplier() -> int:
    return configured_int("CONTACT_COLLECTION_MULTIPLIER", 2, minimum=1, maximum=100)


def validate_nickname(value: str) -> str:
    value = " ".join((value or "").strip().split())
    if not NICKNAME_RE.fullmatch(value):
        raise ValueError("Никнейм должен содержать 2–32 символа без ссылок и HTML")
    if URL_RE.search(value):
        raise ValueError("Никнейм не должен содержать ссылки")
    return value


def validate_description(value: str) -> str:
    value = (value or "").strip()
    if len(value) > 300:
        raise ValueError("Описание не должно превышать 300 символов")
    if "<" in value or ">" in value:
        raise ValueError("HTML в описании запрещён")
    if URL_RE.search(value):
        raise ValueError("Ссылки в описании запрещены")
    return value


async def get_or_create_profile(session: AsyncSession, user: User) -> CreatorProfile:
    profile = await session.scalar(select(CreatorProfile).where(CreatorProfile.user_id == user.id).with_for_update())
    if profile:
        return profile
    profile = CreatorProfile(
        user_id=user.id,
        nickname=validate_nickname(user.full_name or f"Автор {user.telegram_id}"),
        description="",
    )
    session.add(profile)
    await session.flush()
    return profile


async def available_author_circles(session: AsyncSession, author_id: int) -> list[VideoCircle]:
    result = await session.scalars(
        select(VideoCircle)
        .where(
            VideoCircle.author_id == author_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
        .order_by(VideoCircle.created_at.asc(), VideoCircle.id.asc())
    )
    return list(result.all())


async def collection_quote(session: AsyncSession, buyer: User, author_id: int) -> dict:
    if buyer.id == author_id:
        raise ValueError("Нельзя купить собственную коллекцию")
    author = await session.scalar(select(User).where(User.id == author_id).with_for_update())
    if not author:
        raise ValueError("Автор не найден")
    circles = await available_author_circles(session, author_id)
    if not circles:
        raise ValueError("У автора нет доступных кружков")

    circle_ids = [circle.id for circle in circles]
    purchased = set((await session.scalars(
        select(VideoCirclePurchase.videocircle_id).where(
            VideoCirclePurchase.buyer_id == buyer.id,
            VideoCirclePurchase.videocircle_id.in_(circle_ids),
        )
    )).all())
    purchased.update((await session.scalars(
        select(CreatorCollectionPurchaseItem.videocircle_id)
        .join(CreatorCollectionPurchase, CreatorCollectionPurchase.id == CreatorCollectionPurchaseItem.purchase_id)
        .where(
            CreatorCollectionPurchase.buyer_id == buyer.id,
            CreatorCollectionPurchaseItem.videocircle_id.in_(circle_ids),
        )
    )).all())
    remaining = [circle for circle in circles if circle.id not in purchased]
    if len(remaining) <= 1:
        return {"remaining": remaining, "price": 0, "savings": 0, "all_purchased": not remaining}

    full_price = sum(max(0, circle.price) for circle in remaining)
    if full_price <= 0:
        return {"remaining": remaining, "price": 0, "savings": 0, "all_purchased": False}
    discount = collection_discount_percent()
    price = max(1, full_price * (100 - discount) // 100)
    savings = full_price - price
    return {"remaining": remaining, "price": price, "savings": savings, "all_purchased": False}


async def purchase_collection(session: AsyncSession, buyer: User, author_id: int) -> tuple[CreatorCollectionPurchase, list[int], bool]:
    buyer = await session.scalar(select(User).where(User.id == buyer.id).with_for_update())
    if not buyer:
        raise ValueError("Покупатель не найден")

    quote = await collection_quote(session, buyer, author_id)
    remaining = quote["remaining"]
    price = quote["price"]
    if quote["all_purchased"]:
        existing = await session.scalar(select(CreatorCollectionPurchase).where(CreatorCollectionPurchase.buyer_id == buyer.id, CreatorCollectionPurchase.author_id == author_id).order_by(CreatorCollectionPurchase.id.desc()))
        if existing:
            ids = list((await session.scalars(select(CreatorCollectionPurchaseItem.videocircle_id).where(CreatorCollectionPurchaseItem.purchase_id == existing.id))).all())
            return existing, ids, False
        raise ValueError("Все доступные кружки уже приобретены")
    if not remaining or price <= 0:
        raise ValueError("Предложение коллекции недоступно")

    idempotency_key = f"collection:{buyer.id}:{author_id}:{','.join(str(item.id) for item in remaining)}"
    existing = await session.scalar(select(CreatorCollectionPurchase).where(CreatorCollectionPurchase.idempotency_key == idempotency_key))
    if existing:
        ids = list((await session.scalars(select(CreatorCollectionPurchaseItem.videocircle_id).where(CreatorCollectionPurchaseItem.purchase_id == existing.id))).all())
        return existing, ids, False

    if buyer.balance < price:
        raise ValueError("Недостаточно Circles Coin")

    commission = platform_commission_percent()
    commission_amount = price * commission // 100
    creator_amount = price - commission_amount
    purchase = CreatorCollectionPurchase(
        buyer_id=buyer.id,
        author_id=author_id,
        amount=price,
        creator_amount=creator_amount,
        commission_amount=commission_amount,
        idempotency_key=idempotency_key,
    )
    session.add(purchase)
    await session.flush()
    for circle in remaining:
        session.add(CreatorCollectionPurchaseItem(purchase_id=purchase.id, videocircle_id=circle.id))

    await change_balance(session, buyer, -price, "collection_purchase", f"Покупка коллекции автора #{author_id}", idempotency_key=f"{idempotency_key}:buyer")
    await change_balance(session, await session.scalar(select(User).where(User.id == author_id).with_for_update()), creator_amount, "collection_sale", f"Продажа коллекции автору #{author_id}", idempotency_key=f"{idempotency_key}:author")
    return purchase, [circle.id for circle in remaining], True


async def contact_quote(session: AsyncSession, buyer: User, author: User) -> int:
    circles = await available_author_circles(session, author.id)
    full_price = sum(max(0, circle.price) for circle in circles)
    collection_price = max(1, full_price * (100 - collection_discount_percent()) // 100) if full_price else 0
    return max(contact_minimum_cc(), collection_price * contact_collection_multiplier())


async def purchase_contact(session: AsyncSession, buyer: User, author_id: int) -> tuple[CreatorContactPurchase, str, bool]:
    buyer = await session.scalar(select(User).where(User.id == buyer.id).with_for_update())
    author = await session.scalar(select(User).where(User.id == author_id).with_for_update())
    if not buyer or not author:
        raise ValueError("Пользователь не найден")
    if buyer.id == author.id:
        raise ValueError("Нельзя открыть собственный контакт")

    existing = await session.scalar(select(CreatorContactPurchase).where(CreatorContactPurchase.buyer_id == buyer.id, CreatorContactPurchase.author_id == author.id))
    if existing:
        return existing, existing.username, False

    profile = await session.scalar(select(CreatorProfile).where(CreatorProfile.user_id == author.id))
    if not profile or not profile.allow_contact_purchase:
        raise ValueError("Автор запретил платное раскрытие контакта")
    username = (author.username or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
        raise ValueError("Актуальный Telegram username автора отсутствует")

    price = await contact_quote(session, buyer, author)
    if buyer.balance < price:
        raise ValueError("Недостаточно Circles Coin")

    commission = platform_commission_percent()
    commission_amount = price * commission // 100
    creator_amount = price - commission_amount
    idempotency_key = f"contact:{buyer.id}:{author.id}"
    existing_key = await session.scalar(select(CreatorContactPurchase).where(CreatorContactPurchase.idempotency_key == idempotency_key))
    if existing_key:
        return existing_key, existing_key.username, False

    purchase = CreatorContactPurchase(
        buyer_id=buyer.id,
        author_id=author.id,
        amount=price,
        creator_amount=creator_amount,
        commission_amount=commission_amount,
        username=username,
        idempotency_key=idempotency_key,
    )
    session.add(purchase)
    await session.flush()
    await change_balance(session, buyer, -price, "contact_purchase", f"Открытие контакта автора #{author.id}", idempotency_key=f"{idempotency_key}:buyer")
    await change_balance(session, author, creator_amount, "contact_sale", f"Доход от открытия контакта #{buyer.id}", idempotency_key=f"{idempotency_key}:author")
    return purchase, username, True


async def author_earnings(session: AsyncSession, author_id: int) -> dict:
    earned = await session.scalar(select(func.coalesce(func.sum(Transaction.amount), 0)).where(Transaction.user_id == author_id, Transaction.amount > 0, Transaction.type.in_(("circle_sale", "collection_sale", "contact_sale"))))
    circle_sales = await session.scalar(select(func.count()).select_from(VideoCirclePurchase).where(VideoCirclePurchase.author_id == author_id))
    collection_sales = await session.scalar(select(func.count()).select_from(CreatorCollectionPurchase).where(CreatorCollectionPurchase.author_id == author_id))
    contact_sales = await session.scalar(select(func.count()).select_from(CreatorContactPurchase).where(CreatorContactPurchase.author_id == author_id))
    return {"earned": earned or 0, "circle_sales": circle_sales or 0, "collection_sales": collection_sales or 0, "contact_sales": contact_sales or 0}
