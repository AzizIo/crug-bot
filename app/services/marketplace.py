from datetime import datetime, timezone
import os
import re

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_circle_author_purchase import AdminCircleAuthorPurchase
from app.models.author_bundle import AuthorBundle
from app.models.creator_collection_purchase import CreatorCollectionPurchase, CreatorCollectionPurchaseItem
from app.models.creator_contact_purchase import CreatorContactPurchase
from app.models.creator_profile import CreatorProfile
from app.models.profile_support import ProfileView
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.admin_author import normalize_admin_circle_author_username
from app.services.economy import change_balance
from app.services.creator_revenue import record_creator_share_for_transaction
from app.utils.telegram_ids import parse_telegram_id_list


NICKNAME_RE = re.compile(r"^[^<>@/\n\r]{2,32}$")
URL_RE = re.compile(r"(?i)(https?://|t\.me/|www\.)")


def configured_admin_telegram_ids() -> set[int]:
    return parse_telegram_id_list(os.getenv("ADMIN_IDS", ""))


def is_public_author(user: User | None) -> bool:
    """Whether an author may be discovered or sold to in public surfaces."""
    telegram_id = getattr(user, "telegram_id", None)
    return bool(
        user
        and not getattr(user, "is_blocked", False)
        and not getattr(user, "is_anonymous", False)
        and telegram_id is not None
        and telegram_id not in configured_admin_telegram_ids()
    )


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


def platform_commission_percent() -> int:
    return configured_int("MARKETPLACE_COMMISSION_PERCENT", 20, minimum=0, maximum=100)


def contact_minimum_cc() -> int:
    return 30


def validate_nickname(value: str) -> str:
    value = " ".join((value or "").strip().split())
    if not NICKNAME_RE.fullmatch(value):
        raise ValueError("Никнейм должен содержать 2–32 символа без ссылок и HTML")
    if URL_RE.search(value):
        raise ValueError("Никнейм не должен содержать ссылки")
    return value


def default_profile_nickname(full_name: str | None, telegram_id: int) -> str:
    candidate = (full_name or "")[:32]
    try:
        return validate_nickname(candidate)
    except ValueError:
        return f"Автор {telegram_id}"


def validate_description(value: str) -> str:
    value = (value or "").strip()
    if len(value) > 300:
        raise ValueError("Описание не должно превышать 300 символов")
    if "<" in value or ">" in value:
        raise ValueError("HTML в описании запрещён")
    if URL_RE.search(value):
        raise ValueError("Ссылки в описании запрещены")
    return value


def profile_is_public(profile: CreatorProfile | None) -> bool:
    if profile is None:
        return False
    status = getattr(profile, "moderation_status", None)
    return status == "approved" or (
        bool(getattr(profile, "has_approved_version", False))
        and status in {"pending", "rejected"}
    )


def can_purchase_author_contact(author: User | None, profile: CreatorProfile | None) -> bool:
    """Contact-sale consent is independent from profile visibility and feed anonymity."""
    username = (getattr(author, "username", None) or "").strip().lstrip("@")
    return bool(
        author
        and not getattr(author, "is_blocked", False)
        and getattr(author, "telegram_id", None) is not None
        and author.telegram_id not in configured_admin_telegram_ids()
        and profile
        and profile_is_public(profile)
        and profile.allow_contact_purchase
        and re.fullmatch(r"[A-Za-z0-9_]{5,32}", username)
    )


def creator_can_publish(user: User | None, profile: CreatorProfile | None) -> bool:
    """Only approved non-admin creators may submit public circles."""
    return bool(
        user
        and not getattr(user, "is_blocked", False)
        and getattr(user, "telegram_id", None) is not None
        and user.telegram_id not in configured_admin_telegram_ids()
        and profile
        and getattr(profile, "moderation_status", None) == "approved"
        and bool(getattr(profile, "has_approved_version", False))
    )


async def get_or_create_profile(session: AsyncSession, user: User) -> CreatorProfile:
    # Lock the stable parent row before checking for the optional profile row.
    # SELECT ... FOR UPDATE on a missing profile cannot serialize concurrent
    # first-time creations because there is no profile row to lock yet.
    locked_user = await session.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_user is None:
        raise ValueError("Пользователь не найден")

    profile = await session.scalar(
        select(CreatorProfile)
        .where(CreatorProfile.user_id == locked_user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if profile:
        return profile
    user = locked_user
    profile = CreatorProfile(
        user_id=user.id,
        nickname=default_profile_nickname(user.full_name, user.telegram_id),
        description="",
        moderation_status="draft",
    )
    session.add(profile)
    await session.flush()
    return profile


async def set_profile_moderation(
    session: AsyncSession,
    profile: CreatorProfile,
    status: str,
    *,
    actor_id: int | None = None,
    reason: str | None = None,
) -> None:
    if status not in {"draft", "pending", "approved", "rejected", "suspended"}:
        raise ValueError("Некорректный статус профиля")
    from app.models.profile_support import ProfileModerationDecision

    from_status = profile.moderation_status
    profile.moderation_status = status
    profile.moderation_note = reason
    if status == "pending":
        profile.submitted_at = datetime.now(timezone.utc)
        profile.reviewed_at = None
    else:
        profile.reviewed_at = datetime.now(timezone.utc)
        if status == "approved":
            if profile.pending_nickname is not None:
                profile.nickname = profile.pending_nickname
            if profile.pending_description is not None:
                profile.description = profile.pending_description
            if profile.pending_photo_file_id is not None:
                profile.photo_file_id = profile.pending_photo_file_id
            if profile.pending_collection_price is not None:
                profile.collection_price = profile.pending_collection_price
                bundle = await session.scalar(
                    select(AuthorBundle)
                    .where(
                        AuthorBundle.author_id == profile.user_id,
                        AuthorBundle.is_full_collection.is_(True),
                    )
                    .with_for_update()
                )
                if bundle:
                    bundle.price = profile.pending_collection_price
                    bundle.is_active = True
                    if profile.pending_photo_file_id is not None:
                        bundle.cover_file_id = profile.pending_photo_file_id
            profile.has_approved_version = True
        if status in {"approved", "rejected", "suspended"}:
            profile.pending_nickname = None
            profile.pending_description = None
            profile.pending_photo_file_id = None
            profile.pending_collection_price = None
    session.add(ProfileModerationDecision(
        profile_id=profile.id,
        actor_id=actor_id,
        from_status=from_status,
        to_status=status,
        reason=reason,
    ))
    await session.flush()


async def submit_profile_for_moderation(
    session: AsyncSession,
    profile: CreatorProfile,
    *,
    nickname: str | None = None,
    description: str | None = None,
    photo_file_id: str | None = None,
    collection_price: int | None = None,
) -> None:
    if nickname is not None:
        profile.pending_nickname = nickname
    if description is not None:
        profile.pending_description = description
    if photo_file_id is not None:
        profile.pending_photo_file_id = photo_file_id
    if collection_price is not None:
        if not isinstance(collection_price, int) or isinstance(collection_price, bool) or not 0 <= collection_price <= 2_147_483_647:
            raise ValueError("Цена полного набора должна быть от 0 до 2147483647 CC")
        profile.pending_collection_price = collection_price
    await set_profile_moderation(session, profile, "pending")


async def available_author_circles_page(
    session: AsyncSession,
    author_id: int,
    *,
    offset: int,
    limit: int,
) -> tuple[list[VideoCircle], int, int]:
    if offset < 0 or limit < 1:
        raise ValueError("Некорректные параметры страницы кружков")

    criteria = (
        VideoCircle.author_id == author_id,
        VideoCircle.status == "approved",
        VideoCircle.is_moderated.is_(True),
    )
    total = await session.scalar(
        select(func.count()).select_from(VideoCircle).where(*criteria)
    )
    total = total or 0
    offset = min(
        (offset // limit) * limit,
        max(0, ((total - 1) // limit) * limit),
    )
    circles = list((await session.scalars(
        select(VideoCircle)
        .where(*criteria)
        .order_by(VideoCircle.created_at.asc(), VideoCircle.id.asc())
        .offset(offset)
        .limit(limit)
    )).all())
    return circles, total, offset


async def claim_next_creator_profile(
    session: AsyncSession,
    viewer_telegram_id: int,
) -> tuple[CreatorProfile | None, int, int]:
    viewer = await session.scalar(
        select(User)
        .where(User.telegram_id == viewer_telegram_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not viewer:
        return None, 0, 0

    profile_query = (
        select(CreatorProfile)
        .join(User, User.id == CreatorProfile.user_id)
        .where(
            CreatorProfile.user_id != viewer.id,
            or_(
                CreatorProfile.moderation_status == "approved",
                and_(
                    CreatorProfile.has_approved_version.is_(True),
                    CreatorProfile.moderation_status.in_(("pending", "rejected")),
                ),
            ),
            CreatorProfile.is_hidden.is_(False),
            User.is_blocked.is_(False),
            User.is_anonymous.is_(False),
            ~select(ProfileView.id).where(
                ProfileView.viewer_id == viewer.id,
                ProfileView.profile_id == CreatorProfile.id,
            ).exists(),
        )
        .order_by(CreatorProfile.updated_at.desc(), CreatorProfile.id.asc())
        .limit(1)
    )
    admin_ids = configured_admin_telegram_ids()
    if admin_ids:
        profile_query = profile_query.where(User.telegram_id.not_in(admin_ids))
    profile = await session.scalar(profile_query)
    if not profile:
        return None, 0, 0

    circle_count = await session.scalar(
        select(func.count()).select_from(VideoCircle).where(
            VideoCircle.author_id == profile.user_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
    )
    bundle_count = await session.scalar(
        select(func.count()).select_from(AuthorBundle).where(
            AuthorBundle.author_id == profile.user_id,
            AuthorBundle.is_full_collection.is_(True),
            AuthorBundle.is_active.is_(True),
        )
    )
    session.add(ProfileView(viewer_id=viewer.id, profile_id=profile.id))
    await session.flush()
    return profile, circle_count or 0, bundle_count or 0


async def _lock_marketplace_users(session: AsyncSession, *user_ids: int) -> dict[int, User]:
    locked_users = await session.scalars(
        select(User)
        .where(User.id.in_(set(user_ids)))
        .order_by(User.id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {user.id: user for user in locked_users}


async def collection_quote(session: AsyncSession, buyer: User, author_id: int) -> dict:
    del session, buyer, author_id
    return {
        "remaining": [],
        "price": None,
        "savings": 0,
        "all_purchased": False,
        "available": False,
        "items": [],
        "repeat": False,
    }


async def purchase_collection(session: AsyncSession, buyer: User, author_id: int) -> tuple[CreatorCollectionPurchase, list[int], bool]:
    del session, buyer, author_id
    raise ValueError("Старая общая коллекция отключена; авторские наборы продаются отдельно")


async def contact_quote(session: AsyncSession, buyer: User, author: User) -> int:
    del session, buyer, author
    return contact_minimum_cc()


async def purchase_contact(session: AsyncSession, buyer: User, author_id: int) -> tuple[CreatorContactPurchase, str, bool]:
    locked_users = await _lock_marketplace_users(session, buyer.id, author_id)
    buyer = locked_users.get(buyer.id)
    author = locked_users.get(author_id)
    if not buyer or not author:
        raise ValueError("Пользователь не найден")
    if buyer.id == author.id:
        raise ValueError("Нельзя открыть собственный контакт")

    # Contact consent is independent from public questionnaire visibility
    # and feed anonymity. Blocked/admin/unapproved accounts are never sold.
    profile = await session.scalar(
        select(CreatorProfile).where(CreatorProfile.user_id == author.id)
    )
    if (
        author.is_blocked
        or author.telegram_id in configured_admin_telegram_ids()
        or not profile
        or not profile_is_public(profile)
    ):
        raise ValueError("Контакт этого автора недоступен для покупки")

    existing = await session.scalar(
        select(CreatorContactPurchase).where(
            CreatorContactPurchase.buyer_id == buyer.id,
            CreatorContactPurchase.author_id == author.id,
        )
    )
    if existing:
        # Keep the paid entitlement, but resolve the author's current public
        # username so a rename does not leave the buyer with a dead t.me link.
        current_username = (author.username or "").strip().lstrip("@")
        if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", current_username):
            raise ValueError("Актуальный Telegram username автора отсутствует")
        if existing.username != current_username:
            existing.username = current_username
        return existing, current_username, False

    if not profile.allow_contact_purchase:
        raise ValueError("Автор запретил платное раскрытие контакта")
    username = (author.username or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", username):
        raise ValueError("Актуальный Telegram username автора отсутствует")

    price = await contact_quote(session, buyer, author)
    if buyer.balance < price:
        raise ValueError("Недостаточно Circles Coin")

    # Only the paid-Star-backed part of the debit can generate a creator share.
    creator_amount = 0
    commission_amount = price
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
    transaction = await change_balance(
        session,
        buyer,
        -price,
        "contact_purchase",
        f"Открытие контакта автора #{author.id}",
        idempotency_key=f"{idempotency_key}:buyer",
    )
    accrual = await record_creator_share_for_transaction(
        session,
        transaction_id=transaction.id,
        buyer_user_id=buyer.id,
        creator_user_id=author.id,
        source_type="contact_purchase",
        source_id=purchase.id,
    )
    purchase.creator_amount = accrual.creator_cc_share
    purchase.commission_amount = price - accrual.creator_cc_share
    await session.flush()
    return purchase, username, True



async def purchase_admin_circle_author_contact(
    session: AsyncSession,
    buyer: User,
    admin_user_id: int,
    videocircle_id: int,
    username: str,
) -> tuple[AdminCircleAuthorPurchase, str, bool]:
    """Unlock one admin-imported circle's global author attribution for one buyer."""
    normalized_username = normalize_admin_circle_author_username(username)
    if not normalized_username:
        raise ValueError("Автор админских кружков пока не указан")

    locked_users = await _lock_marketplace_users(session, buyer.id, admin_user_id)
    buyer = locked_users.get(buyer.id)
    admin_user = locked_users.get(admin_user_id)
    if not buyer or not admin_user:
        raise ValueError("Пользователь не найден")
    if buyer.id == admin_user.id:
        raise ValueError("Нельзя открыть собственный контакт")

    circle = await session.scalar(
        select(VideoCircle)
        .where(
            VideoCircle.id == videocircle_id,
            VideoCircle.author_id == admin_user.id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
        # VideoCircle.category_record is eager-loaded with LEFT OUTER JOIN.
        # Lock only the base videocircles row; PostgreSQL cannot lock the
        # nullable side of that outer join with an unqualified FOR UPDATE.
        .with_for_update(of=VideoCircle)
        .execution_options(populate_existing=True)
    )
    if circle is None:
        raise ValueError("Кружок больше недоступен")
    is_admin_circle = bool(
        getattr(circle, "is_anonymous", False)
        or admin_user.telegram_id in configured_admin_telegram_ids()
    )
    if not is_admin_circle:
        raise ValueError("Раскрытие доступно только для кружков, загруженных администратором")

    existing = await session.scalar(
        select(AdminCircleAuthorPurchase)
        .where(
            AdminCircleAuthorPurchase.buyer_id == buyer.id,
            AdminCircleAuthorPurchase.videocircle_id == circle.id,
        )
        .with_for_update()
    )
    if existing:
        # The configured global username can be changed by the admin.
        # An entitlement remains attached to this circle and follows that username.
        if existing.username != normalized_username:
            existing.username = normalized_username
        return existing, normalized_username, False

    price = contact_minimum_cc()
    if buyer.balance < price:
        raise ValueError("Недостаточно Circles Coin")

    idempotency_key = f"admin-circle-contact:{buyer.id}:{circle.id}"
    purchase = AdminCircleAuthorPurchase(
        buyer_id=buyer.id,
        admin_user_id=admin_user.id,
        videocircle_id=circle.id,
        amount=price,
        username=normalized_username,
        idempotency_key=idempotency_key,
    )
    session.add(purchase)
    await session.flush()
    await change_balance(
        session,
        buyer,
        -price,
        "contact_purchase",
        f"Открытие автора админского кружка #{circle.id}",
        idempotency_key=f"{idempotency_key}:buyer",
    )
    return purchase, normalized_username, True


async def author_activity_stats(session: AsyncSession, author_id: int) -> dict:
    """Return non-financial profile activity; creator payouts are disabled."""
    from app.models.author_bundle import AuthorBundlePurchase

    bundle_sales = await session.scalar(
        select(func.count()).select_from(AuthorBundlePurchase).where(
            AuthorBundlePurchase.author_id == author_id
        )
    )
    contact_sales = await session.scalar(
        select(func.count()).select_from(CreatorContactPurchase).where(
            CreatorContactPurchase.author_id == author_id
        )
    )
    return {
        "bundle_sales": bundle_sales or 0,
        "contact_sales": contact_sales or 0,
    }
