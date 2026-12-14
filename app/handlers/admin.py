import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.elements import ColumnElement

from app.db import AsyncSessionLocal
from app.handlers.admin_preview import (
    _send_video_preview,
    handle_preview_callback,
    router as admin_preview_router,
)
from app.handlers.states import (
    AdminBalanceChange,
    AdminAdvertisingTask,
    AdminBulkAddCircles,
    AdminCircleAuthor,
    AdminCircleSearch,
    AdminCampaign,
    AdminSponsor,
    AdminStarPricing,
    AdminCoinPackAmount,
    AdminUserSearch,
)
from app.models.complaint import Complaint
from app.models.admin_action_log import AdminActionLog
from app.models.payment import Payment
from app.models.sponsor import SponsorChannel
from app.models.transaction import Transaction
from app.models.user import User
from app.models.creator_profile import CreatorProfile
from app.models.profile_support import AdvertisingTask, ProfileComplaint
from app.models.promotion import FirstPurchaseBonusGrant, FirstPurchaseCampaign
from app.models.videocircle import VideoCircle
from app.models.videocircle_purchase import VideoCirclePurchase
from app.models.viewrecord import ViewRecord
from app.services.economy import (
    MAX_BALANCE,
    change_balance,
    REFUND_RECONCILIATION_DELAY,
    cancel_pending_refund,
    change_balance,
    configured_first_purchase_bonus,
    confirm_pending_refund,
    refund_payment,
)
from app.services.users import get_or_create_user
from app.services.content_notifications import (
    CAMPAIGN_THRESHOLDS,
    finalize_published_circle_batch,
    register_published_circle,
)
from app.services.sponsors import invalidate_sponsor_cache
from app.services.advertising_task_notifications import queue_advertising_task_notification
from app.services.admin_author import (
    get_admin_circle_author_username,
    normalize_admin_circle_author_username,
    set_admin_circle_author_username,
)
from app.services.star_pricing import (
    COIN_PACKS,
    DEFAULT_STAR_PRICES,
    MAX_COIN_PACK_AMOUNT,
    MAX_STAR_PRICE,
    PURCHASABLE_PREMIUM_PERIODS,
    STAR_PRICE_LABELS,
    get_coin_pack_amounts,
    get_star_prices,
    set_coin_pack_amount,
    set_star_price,
)
from app.services.reactivation import get_reactivation_config, send_reactivation_test
from app.services.moderation import (
    award_circle_approval_rewards,
    lock_author_for_moderation,
)
from app.utils.callbacks import parse_bounded_int

logger = logging.getLogger(__name__)
router = Router(name="admin")
CAMPAIGN_RECIPIENT_BATCH_SIZE = 500
ADMIN_QUEUE_PAGE_SIZE = 25
NEW_CIRCLES_BROADCAST_TEXT = (
    "🎬 В KRUGIO появились новые кружки!\n\n"
    "Загляни в ленту, смотри свежие публикации и оценивай кружки. "
    "Новые видео уже ждут тебя 👀"
)


async def _finalize_admin_circle_import() -> tuple[int | None, int]:
    async with AsyncSessionLocal() as session:
        campaign_id, circle_count = await finalize_published_circle_batch(
            session,
            source="admin_import",
        )
        await session.commit()
        return campaign_id, circle_count


def _admin_circle_import_completion_text(
    campaign_id: int | None,
    circle_count: int,
) -> str:
    if campaign_id is not None:
        return (
            "✅ Загрузка завершена.\n\n"
            f"📢 Подготовлена <b>одна рассылка</b> на пачку из {circle_count} кружков.\n"
            "Каждый пользователь получит только <b>1 бесплатный просмотр</b>."
        )
    if circle_count:
        remaining = max(0, CAMPAIGN_THRESHOLDS["admin_import"] - circle_count)
        return (
            "✅ Загрузка завершена.\n\n"
            f"В очереди накоплено: <b>{circle_count}</b> кружков.\n"
            f"Для одной рассылки нужно ещё <b>{remaining}</b>."
        )
    return "✅ Загрузка завершена. Новых кружков для рассылки пока нет."


MAX_ADMIN_CALLBACK_INTEGER = 2_147_483_647

def _parse_admin_callback_int(value: str, *, allow_zero: bool = False) -> int | None:
    """Parse bounded ASCII integer values from admin callback data."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 10
        or not value.isascii()
        or not value.isdecimal()
    ):
        return None
    parsed = int(value)
    minimum = 0 if allow_zero else 1
    return parsed if minimum <= parsed <= MAX_ADMIN_CALLBACK_INTEGER else None


def _admin_ids() -> set[int]:
    raw = os.getenv("ADMIN_IDS", "")
    ids: set[int] = set()
    for item in raw.split(","):
        value = item.strip()
        if not value or len(value) > 19 or not value.isascii() or not value.isdecimal():
            continue
        telegram_id = int(value)
        if 0 < telegram_id <= 9_223_372_036_854_775_807:
            ids.add(telegram_id)
    return ids


def _admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📥 Модерация и жалобы", callback_data="admin:group:moderation", style=ButtonStyle.PRIMARY)],
        [InlineKeyboardButton(text="👥 Пользователи и платежи", callback_data="admin:group:users", style=ButtonStyle.PRIMARY)],
        [InlineKeyboardButton(text="📣 Рост и коммуникации", callback_data="admin:group:growth", style=ButtonStyle.SUCCESS)],
        [InlineKeyboardButton(text="🎬 Контент и категории", callback_data="admin:group:content", style=ButtonStyle.PRIMARY)],
        [InlineKeyboardButton(text="📊 Аналитика · 7 дней", callback_data="admin:stats:7", style=ButtonStyle.PRIMARY)],
    ])


def _admin_group_keyboard(group: str) -> InlineKeyboardMarkup:
    groups = {
        "moderation": [
            [InlineKeyboardButton(text="🎬 Очередь кружков", callback_data="admin:moderation")],
            [InlineKeyboardButton(text="👤 Очередь анкет", callback_data="admin:profile_queue")],
            [InlineKeyboardButton(text="⚠️ Жалобы на кружки", callback_data="admin:complaints")],
            [InlineKeyboardButton(text="⚠️ Жалобы на анкеты", callback_data="admin:profile_complaints")],
            [InlineKeyboardButton(text="👁 Предпросмотр кружков", callback_data="admin:preview:filters")],
        ],
        "users": [
            [InlineKeyboardButton(text="👤 Пользователи", callback_data="admin:users")],
            [InlineKeyboardButton(text="🧾 Журнал баланса", callback_data="admin:audit")],
            [InlineKeyboardButton(text="⭐ Цены Stars", callback_data="admin:star_pricing")],
            [InlineKeyboardButton(text="💸 Заявки на вывод", callback_data="admin:withdrawals")],
        ],
        "growth": [
            [
                InlineKeyboardButton(text="📨 Рассылка", callback_data="admin:broadcast"),
                InlineKeyboardButton(text="📢 Реклама", callback_data="admin:ad"),
            ],
            [InlineKeyboardButton(
                text="🧪 Тест: появились новые кружки",
                callback_data="admin:broadcast_new_circles",
                style=ButtonStyle.SUCCESS,
            )],
            [InlineKeyboardButton(text="📋 Рекламные задания", callback_data="admin:advertising_tasks")],
            [InlineKeyboardButton(text="🎁 Бонус первой покупки", callback_data="admin:first_purchase_bonus")],
            [InlineKeyboardButton(text="🤝 Каналы спонсоров", callback_data="admin:sponsors")],
            [InlineKeyboardButton(text="🎟 Создать чек", callback_data="coincheck:create"), InlineKeyboardButton(text="📋 Чеки", callback_data="coincheck:list")],
        ],
        "content": [
            [InlineKeyboardButton(text="👤 Автор админских кружков", callback_data="admin:circle_author")],
            [InlineKeyboardButton(text="➕ Доверенный импорт кружков", callback_data="admin:add_circles")],
            [InlineKeyboardButton(text="🗑 Удалить кружки", callback_data="admin:delete_circles", style=ButtonStyle.DANGER)],
            [InlineKeyboardButton(text="📂 Управление категориями", callback_data="admin:categories")],
            [InlineKeyboardButton(text="🔎 Найти кружок по ID", callback_data="admin:circle_search")],
        ],
    }
    rows = [list(row) for row in groups.get(group, [])]
    rows.append([InlineKeyboardButton(text="↩️ В панель", callback_data="admin:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_star_pricing(callback: CallbackQuery) -> None:
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
        coin_amounts = await get_coin_pack_amounts(session)

    rows = []
    for pack_id in COIN_PACKS:
        rows.append([
            InlineKeyboardButton(
                text=f"🪙 {coin_amounts[pack_id]:,} CC".replace(",", " "),
                callback_data=f"admin:coin_amount:{pack_id}",
            ),
            InlineKeyboardButton(
                text=f"⭐ {prices[f'coins:{pack_id}']:,}".replace(",", " "),
                callback_data=f"admin:star_price:coins_{pack_id}",
            ),
        ])
    for period in PURCHASABLE_PREMIUM_PERIODS:
        key = f"premium:{period}"
        rows.append([InlineKeyboardButton(
            text=f"{STAR_PRICE_LABELS[key]} · {prices[key]:,} ⭐".replace(",", " "),
            callback_data=f"admin:star_price:{key.replace(':', '_')}",
        )])

    rows.append([
        InlineKeyboardButton(text="↩️ Назад", callback_data="admin:group:users")
    ])
    await callback.message.edit_text(
        "<b>⭐ Настройка пакетов CC и Premium</b>\n\n"
        "В каждой строке можно отдельно изменить количество CC и цену в Stars. "
        "Новые значения применяются только к новым счетам.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()



async def _show_admin_circle_author(callback: CallbackQuery, *, answer_callback: bool = True) -> None:
    async with AsyncSessionLocal() as session:
        username = await get_admin_circle_author_username(session)

    current = (
        f"Текущий автор: <b>@{escape(username)}</b>"
        if username
        else "<i>Username пока не задан.</i>"
    )
    rows = [
        [InlineKeyboardButton(
            text="✏️ Изменить username",
            callback_data="admin:circle_author:edit",
            style=ButtonStyle.PRIMARY,
        )],
        [InlineKeyboardButton(
            text="↩️ К контенту",
            callback_data="admin:group:content",
        )],
    ]
    await callback.message.edit_text(
        "<b>👤 Автор админских кружков</b>\n\n"
        f"{current}\n\n"
        "Этот username показывается после платного раскрытия для всех кружков, "
        "загруженных через доверенный импорт администратором. Настройка действует "
        "и на уже загруженные кружки, и на новые. Обычные публикации пользователей "
        "не затрагиваются.\n\n"
        "Цена раскрытия — 30 CC за каждый кружок. Открыл автора одного кружка — "
        "для другого админского кружка потребуется отдельная оплата. Повторное "
        "открытие того же кружка повторно не списывает CC. Username обязателен: "
        "удалить его нельзя, чтобы контакт оставался доступен.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    if answer_callback:
        await callback.answer()


async def _admin_dashboard_text(session: AsyncSession) -> str:
    pending_circles = await session.scalar(
        select(func.count()).select_from(VideoCircle).where(
            VideoCircle.status == "pending",
            VideoCircle.is_moderated.is_(False),
        )
    )
    pending_profiles = await session.scalar(
        select(func.count()).select_from(CreatorProfile).where(
            CreatorProfile.moderation_status == "pending"
        )
    )
    circle_complaints = await session.scalar(
        select(func.count(func.distinct(Complaint.videocircle_id))).where(
            Complaint.status == "open"
        )
    )
    profile_complaints = await session.scalar(
        select(func.count()).select_from(ProfileComplaint).where(
            ProfileComplaint.status == "open"
        )
    )
    return (
        "<b>🛡 ADMIN CONSOLE</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>Требуют внимания</b>\n"
        f"🎬 Кружки на модерации: <b>{pending_circles or 0}</b>\n"
        f"👤 Анкеты на модерации: <b>{pending_profiles or 0}</b>\n"
        f"⚠️ Жалобы: <b>{(circle_complaints or 0) + (profile_complaints or 0)}</b>\n\n"
        "Выберите раздел:"
    )


async def _show_admin_analytics(callback: CallbackQuery, days: int) -> None:
    if days not in {7, 30}:
        await callback.answer("Некорректный период", show_alert=True)
        return
    since = datetime.now(timezone.utc) - timedelta(days=days)
    async with AsyncSessionLocal() as session:
        users = await session.scalar(
            select(func.count()).select_from(User).where(User.created_at >= since)
        )
        circles = await session.scalar(
            select(func.count()).select_from(VideoCircle).where(
                VideoCircle.created_at >= since
            )
        )
        views = await session.scalar(
            select(func.count()).select_from(ViewRecord).where(
                ViewRecord.created_at >= since,
                ViewRecord.source == "feed",
            )
        )
        payments, stars = (
            await session.execute(
                select(func.count(Payment.id), func.coalesce(func.sum(Payment.stars), 0))
                .where(
                    Payment.created_at >= since,
                    Payment.status == "completed",
                )
            )
        ).one()
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="7 дней", callback_data="admin:stats:7"),
            InlineKeyboardButton(text="30 дней", callback_data="admin:stats:30"),
        ],
        [InlineKeyboardButton(text="↩️ В панель", callback_data="admin:main")],
    ])
    await callback.message.edit_text(
        f"<b>📊 Аналитика · последние {days} дней</b>\n\n"
        f"👥 Новые пользователи: <b>{users or 0}</b>\n"
        f"🎬 Новые публикации: <b>{circles or 0}</b>\n"
        f"▶️ Уникальные просмотры ленты: <b>{views or 0}</b>\n"
        f"⭐ Завершённые платежи: <b>{payments or 0}</b> · "
        f"<b>{stars or 0} Stars</b>\n\n"
        "<i>Stars указаны по завершённым платежам; возвраты отдельно не вычитаются.</i>",
        reply_markup=keyboard,
    )
    await callback.answer()
def _queue_keyboard(
    circles: list[VideoCircle],
    *,
    action: str,
    complaint_counts: dict[int, int] | None = None,
    offset: int = 0,
    total: int = 0,
) -> InlineKeyboardMarkup:
    rows = []
    for circle in circles:
        if action == "review":
            label = f"🔎 Проверить кружок #{circle.id}"
        else:
            count = (complaint_counts or {}).get(circle.id, 0)
            label = f"⚠️ Кружок #{circle.id} · жалоб: {count}"
        rows.append([
            InlineKeyboardButton(
                text=label,
                callback_data=f"admin:{action}:{circle.id}",
                style=ButtonStyle.PRIMARY,
            )
        ])
    navigation = []
    callback_prefix = "moderation" if action == "review" else "complaints"
    if offset:
        navigation.append(InlineKeyboardButton(
            text="⬅️",
            callback_data=f"admin:{callback_prefix}:page:{max(0, offset - 20)}",
        ))
    if offset + len(circles) < total:
        navigation.append(InlineKeyboardButton(
            text="➡️",
            callback_data=f"admin:{callback_prefix}:page:{offset + 20}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _load_complaint_queue(
    session: AsyncSession,
    *,
    offset: int = 0,
) -> tuple[list[VideoCircle], dict[int, int]]:
    rows = (await session.execute(
        select(VideoCircle, func.count(Complaint.id))
        .join(Complaint, Complaint.videocircle_id == VideoCircle.id)
        .options(selectinload(VideoCircle.author))
        .where(
            Complaint.status == "open",
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        )
        .group_by(VideoCircle.id)
        .order_by(VideoCircle.created_at.asc(), VideoCircle.id.asc())
        .offset(offset)
        .limit(20)
    )).all()
    circles = [circle for circle, _ in rows]
    counts = {circle.id: count for circle, count in rows}
    return circles, counts


def _moderation_keyboard(circle_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="✅ Одобрить",
                callback_data=f"admin:approve:{circle_id}",
                style=ButtonStyle.SUCCESS,
            ),
            InlineKeyboardButton(
                text="❌ Отклонить",
                callback_data=f"admin:reject:{circle_id}",
                style=ButtonStyle.DANGER,
            ),
        ],
        [InlineKeyboardButton(text="⬅️ Очередь", callback_data="admin:moderation")],
    ])


def _complaint_keyboard(circle_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="🗑 Удалить кружок из ленты",
                callback_data=f"admin:remove:{circle_id}",
                style=ButtonStyle.DANGER,
            )
        ],
        [
            InlineKeyboardButton(
                text="✅ Оставить в ленте",
                callback_data=f"admin:dismiss:{circle_id}",
                style=ButtonStyle.SUCCESS,
            )
        ],
        [InlineKeyboardButton(text="⬅️ К жалобам", callback_data="admin:complaints")],
    ])


def _admin_user_keyboard(users: list[User]) -> InlineKeyboardMarkup:
    rows = []
    for user in users:
        label = "🔓 Разблокировать" if user.is_blocked else "🔒 Заблокировать"
        style = ButtonStyle.SUCCESS if user.is_blocked else ButtonStyle.DANGER
        rows.append([
            InlineKeyboardButton(
                text=f"👤 {user.telegram_id}",
                callback_data=f"admin:user:{user.id}",
                style=ButtonStyle.PRIMARY,
            ),
            InlineKeyboardButton(
                text=label,
                callback_data=f"admin:toggle_block_confirm:{user.id}",
                style=style,
            )
        ])
    rows.append([InlineKeyboardButton(text="🔎 Найти пользователя", callback_data="admin:user_search")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _admin_user_profile_keyboard(user: User) -> InlineKeyboardMarkup:
    block_label = "🔓 Разблокировать" if user.is_blocked else "🔒 Заблокировать"
    block_style = ButtonStyle.SUCCESS if user.is_blocked else ButtonStyle.DANGER
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="➕ Начислить",
                callback_data=f"admin:balance_add:{user.id}",
                style=ButtonStyle.SUCCESS,
            ),
            InlineKeyboardButton(
                text="➖ Списать",
                callback_data=f"admin:balance_remove:{user.id}",
                style=ButtonStyle.DANGER,
            ),
        ],
        [InlineKeyboardButton(
            text=block_label,
            callback_data=f"admin:toggle_block_confirm:{user.id}",
            style=block_style,
        )],
        [InlineKeyboardButton(
            text="⭐ Возврат Stars",
            callback_data=f"admin:payments:{user.id}",
            style=ButtonStyle.PRIMARY,
        )],
        [InlineKeyboardButton(text="⬅️ К пользователям", callback_data="admin:users")],
    ])


def _admin_search_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К пользователям", callback_data="admin:users")],
    ])


def _admin_search_results_keyboard(users: list[User]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=(
                f"👤 {user.telegram_id} · @{user.username[:24]}"
                if user.username
                else f"👤 {user.telegram_id}"
            ),
            callback_data=f"admin:user:{user.id}",
            style=ButtonStyle.PRIMARY,
        )]
        for user in users
    ]
    rows.extend([
        [InlineKeyboardButton(text="🔎 Искать снова", callback_data="admin:user_search")],
        [InlineKeyboardButton(text="⬅️ К пользователям", callback_data="admin:users")],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _admin_payment_list_keyboard(payments: list[Payment], user_id: int) -> InlineKeyboardMarkup:
    rows = []
    for payment in payments:
        status = {
            "refund_pending": " · ⚠️ сверка",
            "refund_confirmed": " · ✅ завершить",
        }.get(payment.status, "")
        rows.append([InlineKeyboardButton(
            text=f"{payment.stars} ⭐ · {payment.kind} · #{payment.id}{status}",
            callback_data=f"admin:refund_payment:{user_id}:{payment.id}",
            style=ButtonStyle.PRIMARY,
        )])
    rows.append([InlineKeyboardButton(text="⬅️ К профилю", callback_data=f"admin:user:{user_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _admin_refund_confirmation_keyboard(
    user_id: int,
    payment_id: int,
    *,
    button_text: str = "✅ Подтвердить возврат",
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=button_text,
            callback_data=f"admin:refund_confirm:{user_id}:{payment_id}",
            style=ButtonStyle.DANGER,
        )],
        [InlineKeyboardButton(
            text="⬅️ К платежам",
            callback_data=f"admin:payments:{user_id}",
        )],
    ])


def _admin_refund_reconciliation_keyboard(
    user_id: int,
    payment_id: int,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="✅ Telegram подтверждает возврат",
            callback_data=f"admin:refund_reconcile:{user_id}:{payment_id}:confirmed",
            style=ButtonStyle.SUCCESS,
        )],
        [InlineKeyboardButton(
            text="↩️ Telegram не вернул Stars",
            callback_data=f"admin:refund_reconcile:{user_id}:{payment_id}:not_refunded",
            style=ButtonStyle.DANGER,
        )],
        [InlineKeyboardButton(
            text="⬅️ К платежам",
            callback_data=f"admin:payments:{user_id}",
        )],
    ])


def _refund_pending_is_reconcilable(payment: Payment) -> bool:
    requested_at = payment.refund_requested_at
    if requested_at is None:
        return False
    if requested_at.tzinfo is None:
        requested_at = requested_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= requested_at + REFUND_RECONCILIATION_DELAY


def _parse_admin_user_query(query: str) -> tuple[str, int | str] | None:
    value = query.strip()
    if not value or len(value) > 64:
        return None
    if value.isdecimal():
        telegram_id = int(value)
        if 0 < telegram_id <= 9_223_372_036_854_775_807:
            return "telegram_id", telegram_id
        return None
    username = value[1:] if value.startswith("@") else value
    if not username or username.startswith("@") or any(char.isspace() for char in username):
        return None
    return "username", username.lower()


def _parse_balance_amount(value: str) -> int | None:
    amount_text = value.strip()
    if not amount_text.isdecimal():
        return None
    if len(amount_text) > 19:
        return None
    amount = int(amount_text)
    return amount if 1 <= amount <= MAX_BALANCE else None


def _admin_bulk_add_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Завершить загрузку", callback_data="admin:bulk_done")],
        [InlineKeyboardButton(text="⬅️ В админ-панель", callback_data="admin:main")],
    ])


def _admin_delete_queue_keyboard(
    circles: list[VideoCircle],
    *,
    offset: int,
    total: int,
    page_size: int,
) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"🗑 Удалить кружок #{circle.id}",
            callback_data=f"admin:delete_circle:{circle.id}",
            style=ButtonStyle.DANGER,
        )]
        for circle in circles
    ]
    navigation = []
    if offset > 0:
        navigation.append(InlineKeyboardButton(
            text="⬅️ Предыдущие",
            callback_data=f"admin:delete_page:{max(0, offset - page_size)}",
        ))
    if offset + page_size < total:
        navigation.append(InlineKeyboardButton(
            text="Следующие ➡️",
            callback_data=f"admin:delete_page:{offset + page_size}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _admin_delete_confirm_keyboard(circle_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🗑 Подтвердить удаление",
            callback_data=f"admin:delete_confirm:{circle_id}",
            style=ButtonStyle.DANGER,
        )],
        [InlineKeyboardButton(text="⬅️ К списку", callback_data="admin:delete_circles")],
    ])


def _campaign_confirmation_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Отправить всем", callback_data="admin:campaign_send", style=ButtonStyle.SUCCESS)],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:campaign_cancel", style=ButtonStyle.DANGER)],
    ])


def _campaign_markup(
    button_url: str | None,
    button_callback: str | None = None,
) -> InlineKeyboardMarkup | None:
    if isinstance(button_url, str):
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Подробнее", url=button_url)
        ]])
    if button_callback == "feed:new":
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎬 Смотреть новые кружки", callback_data="feed:new")
        ]])
    return None


def _sponsor_admin_keyboard(sponsors: list[SponsorChannel]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(
            text=f"🗑 Удалить: {sponsor.title}",
            callback_data=f"admin:sponsor_remove:{sponsor.id}",
            style=ButtonStyle.DANGER,
        )]
        for sponsor in sponsors
    ]
    rows.extend([
        [InlineKeyboardButton(text="➕ Добавить канал", callback_data="admin:sponsor_add", style=ButtonStyle.SUCCESS)],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _confirm_action_keyboard(
    confirm_callback: str,
    cancel_callback: str,
    confirm_text: str,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=confirm_text,
            callback_data=confirm_callback,
            style=ButtonStyle.DANGER,
        )],
        [InlineKeyboardButton(text="↩️ Отмена", callback_data=cancel_callback)],
    ])


@router.message(Command("test_reactivation"))
async def test_reactivation(message: Message) -> None:
    if message.from_user.id not in _admin_ids():
        await message.answer("⛔ Доступ запрещён.")
        return
    config = get_reactivation_config()
    try:
        await send_reactivation_test(message.bot, message.from_user.id)
    except TelegramAPIError:
        logger.exception("Could not send admin reactivation test to %s", message.from_user.id)
        await message.answer(
            "Не удалось отправить тестовое напоминание. Проверьте, что бот не заблокирован."
        )
        return
    await message.answer(
        "✅ Тестовое напоминание отправлено отдельным сообщением.\n"
        f"Автоматическая отправка: {'включена' if config.enabled else 'ВЫКЛЮЧЕНА в .env'}.\n"
        f"Первое напоминание: после {config.inactive_hours} ч без активности; "
        f"повтор: каждые {config.repeat_hours} ч."
    )


@router.message(Command("admin"))
async def admin(message: Message):
    if message.from_user.id not in _admin_ids():
        await message.answer("⛔ Доступ запрещён.")
        return
    async with AsyncSessionLocal() as session:
        text = await _admin_dashboard_text(session)
    await message.answer(text, reply_markup=_admin_keyboard())


@router.callback_query(F.data.startswith("admin:"))
async def admin_callbacks(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return

    data = callback.data
    if data.startswith("admin:preview:"):
        await handle_preview_callback(callback, state)
        return
    if data.startswith("admin:group:"):
        await state.clear()
        group = data.rsplit(":", 1)[-1]
        if group not in {"moderation", "users", "growth", "content"}:
            await callback.answer("Неизвестный раздел", show_alert=True)
            return
        await callback.message.edit_text(
            {
                "moderation": "📥 <b>Модерация и жалобы</b>\nВыберите очередь или откройте предпросмотр.",
                "users": "👥 <b>Пользователи и платежи</b>\nПоиск, профиль, баланс и платежи.",
                "growth": "📣 <b>Рост и коммуникации</b>\nРассылки, рекламные задания и акции.",
                "content": "🎬 <b>Контент и категории</b>\nИмпорт, управление публикациями и категориями.",
            }[group],
            reply_markup=_admin_group_keyboard(group),
        )
        await callback.answer()
        return
    if data in {"admin:stats:7", "admin:stats:30"}:
        await _show_admin_analytics(callback, int(data.rsplit(":", 1)[1]))
        return
    if data == "admin:stats":
        await _show_admin_analytics(callback, 7)
        return
    if data == "admin:main":
        async with AsyncSessionLocal() as session:
            text = await _admin_dashboard_text(session)
        await callback.message.edit_text(text, reply_markup=_admin_keyboard())
        await callback.answer()
        return
    if data == "admin:circle_search":
        await state.set_data({})
        await state.set_state(AdminCircleSearch.waiting_for_id)
        await callback.message.edit_text(
            "<b>🔎 Поиск кружка по номеру</b>\n\n"
            "Отправьте ID кружка. Например: <code>123</code> или <code>#123</code>.\n"
            "Бот пришлёт найденный кружок. Для отмены отправьте /cancel.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="↩️ Назад к контенту",
                    callback_data="admin:group:content",
                )],
            ]),
        )
        await callback.answer()
        return
    if data == "admin:star_pricing":
        await _show_star_pricing(callback)
        return
    if data.startswith("admin:coin_amount:"):
        pack_id = data.removeprefix("admin:coin_amount:")
        if pack_id not in COIN_PACKS:
            await callback.answer("Неизвестный пакет CC", show_alert=True)
            return
        await state.set_data({"coin_pack_id": pack_id})
        await state.set_state(AdminCoinPackAmount.waiting_for_value)
        await callback.message.edit_text(
            f"Введите новое количество CC для пакета «{STAR_PRICE_LABELS[f'coins:{pack_id}']}» "
            f"(от 1 до {MAX_COIN_PACK_AMOUNT}).\n\n"
            "Это количество будет начисляться после оплаты. Текущие счета не изменятся.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="↩️ Назад", callback_data="admin:star_pricing")],
            ]),
        )
        await callback.answer()
        return
    if data.startswith("admin:star_price:"):
        product = data.removeprefix("admin:star_price:").replace("_", ":")
        if (
            product not in DEFAULT_STAR_PRICES
            or product == "premium:year"
        ):
            await callback.answer("Этот тариф больше недоступен", show_alert=True)
            return
        await state.set_data({"star_price_key": product})
        await state.set_state(AdminStarPricing.waiting_for_value)
        await callback.message.edit_text(
            f"Введите новую цену в Telegram Stars для «{STAR_PRICE_LABELS[product]}» "
            f"(от 1 до {MAX_STAR_PRICE}).\n\n"
            "Чтобы отменить, нажмите «Назад» или отправьте /admin.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="↩️ Назад", callback_data="admin:star_pricing")],
            ]),
        )
        await callback.answer()
        return
    if data == "admin:circle_author":
        await state.clear()
        await _show_admin_circle_author(callback)
        return
    if data == "admin:circle_author:edit":
        await state.set_state(AdminCircleAuthor.waiting_for_username)
        await callback.message.edit_text(
            "<b>Изменить автора админских кружков</b>\n\n"
            "Отправьте Telegram username, например <code>@creator_name</code>. "
            "Ссылки и другие символы не принимаются.\n"
            "Чтобы отменить, нажмите «Назад» или отправьте /cancel.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="↩️ Назад",
                    callback_data="admin:circle_author",
                )],
            ]),
        )
        await callback.answer()
        return
    if data == "admin:circle_author:clear":
        await callback.answer(
            "Удаление отключено: контакт автора админских кружков должен оставаться доступен.",
            show_alert=True,
        )
        await _show_admin_circle_author(callback, answer_callback=False)
        return
    if data == "admin:add_circles":
        async with AsyncSessionLocal() as session:
            admin_author_username = await get_admin_circle_author_username(session)
        if not admin_author_username:
            await callback.message.edit_text(
                "<b>Сначала настройте автора админских кружков</b>\n\n"
                "Без действующего Telegram username платное раскрытие контакта невозможно, "
                "поэтому импорт новых админских кружков временно заблокирован.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(
                        text="👤 Настроить автора",
                        callback_data="admin:circle_author",
                    )],
                    [InlineKeyboardButton(
                        text="↩️ Отмена",
                        callback_data="admin:group:content",
                    )],
                ]),
            )
            await callback.answer("Сначала укажите обязательный контакт автора.", show_alert=True)
            return
        await callback.message.edit_text(
            "<b>Доверенный импорт кружков</b>\n\n"
            "Импортированные видео будут сразу опубликованы без обычной модерации. "
            "Контакт автора будет доступен для платного раскрытия. "
            "Используйте импорт только для проверенного контента.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(
                    text="✅ Продолжить импорт",
                    callback_data="admin:add_circles:confirm",
                    style=ButtonStyle.SUCCESS,
                )],
                [InlineKeyboardButton(text="↩️ Отмена", callback_data="admin:group:content")],
            ]),
        )
        await callback.answer()
        return
    if data == "admin:add_circles:confirm":
        async with AsyncSessionLocal() as session:
            admin_author_username = await get_admin_circle_author_username(session)
        if not admin_author_username:
            await state.clear()
            await callback.answer(
                "Импорт заблокирован: сначала настройте постоянный контакт автора админских кружков.",
                show_alert=True,
            )
            await _show_admin_circle_author(callback, answer_callback=False)
            return
        await state.set_state(AdminBulkAddCircles.waiting_for_video)
        await callback.message.edit_text(
            "<b>Доверенный импорт</b>\n"
            "Отправляйте проверенные видеокружки по одному — они сразу появятся в ленте "
            "без обычной модерации. Контакт автора останется доступен для платного раскрытия.\n"
            "Когда закончите, нажмите кнопку ниже.",
            reply_markup=_admin_bulk_add_keyboard(),
        )
        await callback.answer()
        return
    if data == "admin:broadcast_new_circles":
        await state.set_data({
            "campaign_type": "broadcast",
            "content": NEW_CIRCLES_BROADCAST_TEXT,
            "button_url": None,
            "button_callback": "feed:new",
        })
        await _show_campaign_preview(callback.message, state)
        await callback.answer()
        return
    if data in {"admin:broadcast", "admin:ad"}:
        campaign_type = "ad" if data == "admin:ad" else "broadcast"
        await state.set_data({"campaign_type": campaign_type})
        await state.set_state(AdminCampaign.waiting_for_content)
        prompt = (
            "Пришлите рекламный текст. После предпросмотра можно добавить кнопку со ссылкой."
            if campaign_type == "ad"
            else "Пришлите текст рассылки. Перед отправкой бот покажет предпросмотр."
        )
        await callback.message.edit_text(
            f"<b>{'Новая реклама' if campaign_type == 'ad' else 'Новая рассылка'}</b>\n"
            f"{prompt}\n\nДля отмены отправьте /admin."
        )
        await callback.answer()
        return
    if data == "admin:campaign_send":
        await _send_admin_campaign(callback, state)
        return
    if data == "admin:campaign_cancel":
        await state.clear()
        await callback.message.edit_text(
            "Отправка отменена.",
            reply_markup=_admin_keyboard(),
        )
        await callback.answer()
        return
    if data == "admin:sponsors":
        await state.clear()
        await _show_sponsor_channels(callback)
        return
    if data == "admin:sponsor_add":
        await state.set_state(AdminSponsor.waiting_for_channel)
        await callback.message.edit_text(
            "<b>Добавление спонсорского канала</b>\n"
            "Просто отправьте ссылку на канал или пригласительную ссылку.\n"
            "Название будет создано автоматически: «Спонсор 1», «Спонсор 2» и так далее.\n\n"
            "Перед добавлением сделайте бота администратором канала."
        )
        await callback.answer()
        return
    if data.startswith("admin:sponsor_remove_confirm:"):
        await state.clear()
        await _remove_sponsor_channel(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:sponsor_remove:"):
        await _show_sponsor_remove_confirmation(callback, data.rsplit(":", 1)[1])
        return
    if data == "admin:bulk_done":
        campaign_id, circle_count = await _finalize_admin_circle_import()
        await state.clear()
        await callback.message.edit_text(
            _admin_circle_import_completion_text(campaign_id, circle_count),
            reply_markup=_admin_keyboard(),
        )
        await callback.answer()
        return
    if data == "admin:delete_circles":
        await state.clear()
        await _show_admin_delete_queue(callback, offset=0)
        return
    if data.startswith("admin:delete_page:"):
        page_offset = data.rsplit(":", 1)[1]
        if _parse_admin_callback_int(page_offset, allow_zero=True) is None:
            await callback.answer("Некорректная страница", show_alert=True)
            return
        await _show_admin_delete_queue(callback, offset=int(page_offset))
        return
    if data.startswith("admin:delete_circle:"):
        await _show_admin_delete_confirmation(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:delete_confirm:"):
        await _delete_admin_circle(callback, data.rsplit(":", 1)[1])
        return
    if data == "admin:users":
        await state.clear()
        await _show_admin_users(callback)
        return
    if data == "admin:user_search":
        await state.set_data({})
        await state.set_state(AdminUserSearch.waiting_for_query)
        await callback.message.edit_text(
            "<b>Поиск пользователя</b>\n\n"
            "Отправьте Telegram ID или username (можно с @).",
            reply_markup=_admin_search_keyboard(),
        )
        await callback.answer()
        return
    if data.startswith("admin:user:"):
        await state.clear()
        await _show_admin_user_profile(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:payments:"):
        await state.clear()
        await _show_admin_user_payments(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:refund_payment:"):
        await state.clear()
        parts = data.split(":")
        if len(parts) != 4:
            await callback.answer("Некорректный платёж", show_alert=True)
            return
        await _show_admin_refund_confirmation(callback, parts[2], parts[3])
        return
    if data.startswith("admin:refund_confirm:"):
        await state.clear()
        parts = data.split(":")
        if len(parts) != 4:
            await callback.answer("Некорректный платёж", show_alert=True)
            return
        await _confirm_admin_payment_refund(callback, parts[2], parts[3])
        return
    if data.startswith("admin:refund_reconcile:"):
        await state.clear()
        parts = data.split(":")
        if len(parts) != 5:
            await callback.answer("Некорректный платёж", show_alert=True)
            return
        await _reconcile_admin_payment_refund(
            callback,
            parts[2],
            parts[3],
            parts[4],
        )
        return
    if data.startswith("admin:toggle_block_apply:"):
        await state.clear()
        parts = data.split(":")
        if (
            len(parts) != 4
            or _parse_admin_callback_int(parts[2]) is None
            or parts[3] not in {"0", "1"}
        ):
            await callback.answer("Некорректная команда блокировки", show_alert=True)
            return
        await _set_admin_user_block(
            callback,
            parts[2],
            blocked=parts[3] == "1",
        )
        return
    if data.startswith("admin:toggle_block_confirm:") or data.startswith("admin:toggle_block:"):
        await _show_toggle_block_confirmation(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:profile:"):
        parts = data.split(":")
        if len(parts) != 4:
            await callback.answer("Некорректная команда профиля", show_alert=True)
            return
        action, profile_id_text = parts[2], parts[3]
        if _parse_admin_callback_int(profile_id_text) is None or action not in {"approve", "reject", "suspend", "pending"}:
            await callback.answer("Некорректный статус профиля", show_alert=True)
            return
        status = {"approve": "approved", "reject": "rejected", "suspend": "suspended", "pending": "pending"}[action]
        async with AsyncSessionLocal() as session:
            actor = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
            profile = await session.scalar(
                select(CreatorProfile)
                .where(CreatorProfile.id == int(profile_id_text))
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if not profile or profile.moderation_status != "pending":
                await callback.answer("Анкета больше не ожидает модерации", show_alert=True)
                return
            from app.services.marketplace import set_profile_moderation
            await set_profile_moderation(
                session,
                profile,
                status,
                actor_id=actor.id if actor else None,
            )
            await session.commit()
        await callback.answer("Статус профиля обновлён")
        return
    if data == "admin:profile_queue":
        await _show_profile_queue(callback)
        return
    if data.startswith("admin:profile_queue:page:"):
        page_text = data.rsplit(":", 1)[1]
        if _parse_admin_callback_int(page_text, allow_zero=True) is None:
            await callback.answer("Некорректная страница", show_alert=True)
            return
        await _show_profile_queue(callback, offset=int(page_text))
        return
    if data == "admin:advertising_tasks":
        await _show_advertising_tasks(callback)
        return
    if data.startswith("admin:advertising_tasks:page:"):
        page_text = data.rsplit(":", 1)[1]
        if _parse_admin_callback_int(page_text, allow_zero=True) is None:
            await callback.answer("Некорректная страница", show_alert=True)
            return
        await _show_advertising_tasks(callback, offset=int(page_text))
        return
    if data == "admin:first_purchase_bonus":
        await _show_first_purchase_bonus(callback)
        return
    if data.startswith("admin:first_purchase_bonus_set:"):
        parts = data.split(":")
        if len(parts) != 3 or parts[2] not in {"0", "1"}:
            await callback.answer("Некорректное действие кампании", show_alert=True)
            return
        await _set_first_purchase_bonus(callback, enabled=parts[2] == "1")
        return
    if data == "admin:first_purchase_bonus_toggle":
        # Old keyboards contain a non-idempotent toggle callback. Refresh only;
        # never let a stale button reverse the current campaign state.
        await _show_first_purchase_bonus(callback)
        return
    if data == "admin:advertising_task_create":
        await state.set_state(AdminAdvertisingTask.waiting_for_code)
        await callback.message.edit_text(
            "Введите уникальный код задания (3–64 символа: латиница, цифры, _ или -). "
            "Для отмены отправьте /cancel."
        )
        await callback.answer()
        return
    if data.startswith("admin:advertising_task_set:"):
        parts = data.split(":")
        if (
            len(parts) != 4
            or _parse_admin_callback_int(parts[2]) is None
            or parts[3] not in {"0", "1"}
        ):
            await callback.answer("Некорректное действие с заданием", show_alert=True)
            return
        await _set_advertising_task_active(
            callback,
            parts[2],
            active=parts[3] == "1",
        )
        return
    if data.startswith("admin:advertising_task_toggle:"):
        # Old keyboards contain a toggle callback without the requested state.
        await _show_advertising_tasks(callback)
        return
    if data.startswith("admin:profile_review:"):
        await _show_profile_review(callback, data.rsplit(":", 1)[1])
        return
    if data == "admin:profile_complaints":
        await _show_profile_complaints(callback)
        return
    if data.startswith("admin:profile_complaints:page:"):
        page_text = data.rsplit(":", 1)[1]
        if _parse_admin_callback_int(page_text, allow_zero=True) is None:
            await callback.answer("Некорректная страница", show_alert=True)
            return
        await _show_profile_complaints(callback, offset=int(page_text))
        return
    if data.startswith("admin:profile_complaint:"):
        await _show_profile_complaint(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:profile_complaint_action:"):
        parts = data.split(":")
        if len(parts) != 4 or parts[2] not in {"suspend", "dismiss"}:
            await callback.answer("Некорректное действие с жалобой", show_alert=True)
            return
        await _act_on_profile_complaint(
            callback,
            parts[3],
            suspend=parts[2] == "suspend",
        )
        return
    if data.startswith("admin:balance_add:") or data.startswith("admin:balance_remove:"):
        target_user_id = data.rsplit(":", 1)[1]
        direction = "add" if data.startswith("admin:balance_add:") else "remove"
        await _begin_admin_balance_change(callback, state, target_user_id, direction)
        return
    if data == "admin:audit":
        await state.clear()
        await _show_admin_balance_audit(callback)
        return
    await state.clear()
    if data == "admin:moderation":
        await _show_pending_queue(callback)
        return
    if data.startswith("admin:moderation:page:"):
        page_text = data.rsplit(":", 1)[1]
        if _parse_admin_callback_int(page_text, allow_zero=True) is None:
            await callback.answer("Некорректная страница", show_alert=True)
            return
        await _show_pending_queue(callback, offset=int(page_text))
        return
    if data == "admin:complaints":
        await _show_complaint_queue(callback)
        return
    if data.startswith("admin:complaints:page:"):
        page_text = data.rsplit(":", 1)[1]
        if _parse_admin_callback_int(page_text, allow_zero=True) is None:
            await callback.answer("Некорректная страница", show_alert=True)
            return
        await _show_complaint_queue(callback, offset=int(page_text))
        return
    if data.startswith("admin:review:"):
        await _show_pending_circle(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:complaint:"):
        await _show_reported_circle(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:approve:") or data.startswith("admin:reject:"):
        circle_id = data.rsplit(":", 1)[1]
        await _moderate_pending_circle(callback, circle_id, approve=data.startswith("admin:approve:"))
        return
    if data.startswith("admin:remove:"):
        await _remove_reported_circle(callback, data.rsplit(":", 1)[1])
        return
    if data.startswith("admin:dismiss:"):
        await _dismiss_complaints(callback, data.rsplit(":", 1)[1])
        return

    await callback.answer("Неизвестный модуль", show_alert=True)


async def _show_admin_users(
    callback: CallbackQuery,
    *,
    answer_callback: bool = True,
) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(select(func.count()).select_from(User))
        blocked = await session.scalar(
            select(func.count()).select_from(User).where(User.is_blocked.is_(True))
        )
        users = list((await session.scalars(
            select(User).order_by(User.created_at.desc()).limit(10)
        )).all())
    text = (
        f"👤 <b>Пользователи</b>\n\n"
        f"Всего: <b>{total or 0}</b>\n"
        f"Заблокировано: <b>{blocked or 0}</b>"
    )
    await callback.message.edit_text(text, reply_markup=_admin_user_keyboard(users))
    if answer_callback:
        await callback.answer()


async def _show_admin_user_profile(
    callback: CallbackQuery,
    user_id_text: str,
    *,
    answer_callback: bool = True,
) -> None:
    if _parse_admin_callback_int(user_id_text) is None:
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.id == int(user_id_text)))
        if not user:
            await callback.answer("Пользователь не найден", show_alert=True)
            return
        circle_count = await session.scalar(
            select(func.count(VideoCircle.id)).where(VideoCircle.author_id == user.id)
        )
        published_count = await session.scalar(
            select(func.count(VideoCircle.id)).where(
                VideoCircle.author_id == user.id,
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
        pending_count = await session.scalar(
            select(func.count(VideoCircle.id)).where(
                VideoCircle.author_id == user.id,
                VideoCircle.status == "pending",
            )
        )
        purchase_count = await session.scalar(
            select(func.count(VideoCirclePurchase.id)).where(
                VideoCirclePurchase.buyer_id == user.id
            )
        )
        referral_count = await session.scalar(
            select(func.count(User.id)).where(User.referrer_id == user.id)
        )
        transaction_count = await session.scalar(
            select(func.count(Transaction.id)).where(Transaction.user_id == user.id)
        )
        history = list((await session.scalars(
            select(Transaction)
            .where(Transaction.user_id == user.id)
            .order_by(Transaction.created_at.desc(), Transaction.id.desc())
            .limit(10)
        )).all())

        full_name = escape(user.full_name or "—")
        username = f"@{escape(user.username)}" if user.username else "—"
        premium_status = "активен" if user.is_premium else "нет"
        created_at = user.created_at.strftime("%d.%m.%Y %H:%M") if user.created_at else "—"
        history_lines = []
        for transaction in history:
            amount = f"+{transaction.amount}" if transaction.amount > 0 else str(transaction.amount)
            raw_description = transaction.description or transaction.type
            description = escape(raw_description[:80])
            if len(raw_description) > 80:
                description += "…"
            created = transaction.created_at.strftime("%d.%m.%Y %H:%M")
            history_lines.append(
                f"• {created} · <b>{amount}</b> · {description}"
            )

        text = (
            "<b>👤 Профиль пользователя</b>\n\n"
            f"Имя: {full_name}\n"
            f"Username: {username}\n"
            f"Telegram ID: <code>{user.telegram_id}</code>\n"
            f"Внутренний ID: <code>{user.id}</code>\n"
            f"Баланс: <b>{user.balance} CC</b>\n"
            f"Доступно к выводу: <b>{user.withdrawable_balance} VC</b>\n"
            f"Уровень / XP: <b>{user.level}</b> / {user.xp}\n"
            f"Premium: {premium_status}\n"
            f"Статус: {'заблокирован' if user.is_blocked else 'активен'}\n"
            f"Роль: {escape(user.role)}\n"
            f"Регистрация: {created_at}\n\n"
            "<b>Статистика</b>\n"
            f"Кружков: {circle_count or 0} (опубликовано {published_count or 0}, "
            f"на модерации {pending_count or 0})\n"
            f"Покупок кружков: {purchase_count or 0}\n"
            f"Приглашено пользователей: {referral_count or 0}\n"
            f"Операций баланса: {transaction_count or 0}\n\n"
            "<b>Последние операции баланса</b>\n"
            + ("\n".join(history_lines) if history_lines else "История пока пуста.")
        )
        profile_markup = _admin_user_profile_keyboard(user)

    await callback.message.edit_text(text, reply_markup=profile_markup)
    if answer_callback:
        await callback.answer()


async def _show_admin_user_payments(
    callback: CallbackQuery,
    user_id_text: str,
) -> None:
    if _parse_admin_callback_int(user_id_text) is None:
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    user_id = int(user_id_text)
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.id == user_id))
        if not user:
            await callback.answer("Пользователь не найден", show_alert=True)
            return
        payments = list((await session.scalars(
            select(Payment)
            .where(
                Payment.user_id == user_id,
                Payment.status.in_(
                    ("completed", "refund_pending", "refund_confirmed")
                ),
                Payment.refunded_at.is_(None),
                Payment.kind.in_(("currency_pack", "premium")),
            )
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(20)
        )).all())

    text = (
        f"<b>⭐ Платежи пользователя <code>{user.telegram_id}</code></b>\n\n"
        "Выберите платёж для возврата или сверки незавершённой операции."
        if payments
        else f"У пользователя <code>{user.telegram_id}</code> нет платежей для возврата или сверки."
    )
    await callback.message.edit_text(
        text,
        reply_markup=_admin_payment_list_keyboard(payments, user_id),
    )
    await callback.answer()


async def _show_admin_refund_confirmation(
    callback: CallbackQuery,
    user_id_text: str,
    payment_id_text: str,
) -> None:
    if _parse_admin_callback_int(user_id_text) is None or _parse_admin_callback_int(payment_id_text) is None:
        await callback.answer("Некорректный платёж", show_alert=True)
        return
    user_id = int(user_id_text)
    payment_id = int(payment_id_text)
    async with AsyncSessionLocal() as session:
        payment = await session.scalar(
            select(Payment).where(
                Payment.id == payment_id,
                Payment.user_id == user_id,
                Payment.status.in_(
                    ("completed", "refund_pending", "refund_confirmed")
                ),
                Payment.refunded_at.is_(None),
                Payment.kind.in_(("currency_pack", "premium")),
            )
        )
        user = await session.scalar(select(User).where(User.id == user_id)) if payment else None
    if not payment or not user or payment.user_id != user.id:
        await callback.answer("Платёж не найден для этого пользователя", show_alert=True)
        return

    created = payment.created_at.strftime("%d.%m.%Y %H:%M") if payment.created_at else "—"
    if payment.status == "refund_pending":
        if not _refund_pending_is_reconcilable(payment):
            await callback.message.edit_text(
                "<b>Возврат ожидает результата Telegram</b>\n\n"
                f"Пользователь: <code>{user.telegram_id}</code>\n"
                f"Платёж: <code>#{payment.id}</code> · {escape(payment.kind)}\n"
                f"Stars: <b>{payment.stars} ⭐</b>\n\n"
                "Запрос ещё выполняется или не завершился однозначно. "
                "Подождите не менее пяти минут перед ручной сверкой.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="⬅️ К платежам",
                        callback_data=f"admin:payments:{user.id}",
                    )
                ]]),
            )
            await callback.answer()
            return
        await callback.message.edit_text(
            "<b>⚠️ Требуется ручная сверка возврата</b>\n\n"
            f"Пользователь: <code>{user.telegram_id}</code>\n"
            f"Платёж: <code>#{payment.id}</code> · {escape(payment.kind)}\n"
            f"Сумма: <b>{payment.stars} ⭐</b>\n"
            f"Начат: {created}\n\n"
            "Проверьте историю Stars в Telegram и выберите подтверждённый "
            "внешний результат. Не отмечайте возврат по предположению.",
            reply_markup=_admin_refund_reconciliation_keyboard(
                user.id,
                payment.id,
            ),
        )
        await callback.answer()
        return

    button_text = (
        "✅ Завершить локальный учёт"
        if payment.status == "refund_confirmed"
        else "✅ Подтвердить возврат"
    )
    description = (
        "Telegram уже подтвердил возврат. Завершить сторно локального баланса?"
        if payment.status == "refund_confirmed"
        else "Возврат будет отправлен в Telegram и отражён в балансе/подписке. Продолжить?"
    )
    await callback.message.edit_text(
        "<b>Возврат Stars</b>\n\n"
        f"Пользователь: <code>{user.telegram_id}</code>\n"
        f"Платёж: <code>#{payment.id}</code> · {escape(payment.kind)}\n"
        f"Сумма: <b>{payment.stars} ⭐</b>\n"
        f"Дата: {created}\n\n{description}",
        reply_markup=_admin_refund_confirmation_keyboard(
            user.id,
            payment.id,
            button_text=button_text,
        ),
    )
    await callback.answer()


async def _reconcile_admin_payment_refund(
    callback: CallbackQuery,
    user_id_text: str,
    payment_id_text: str,
    external_result: str,
) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    if (
        _parse_admin_callback_int(user_id_text) is None
        or _parse_admin_callback_int(payment_id_text) is None
        or external_result not in {"confirmed", "not_refunded"}
    ):
        await callback.answer("Некорректная сверка платежа", show_alert=True)
        return

    user_id = int(user_id_text)
    payment_id = int(payment_id_text)
    try:
        async with AsyncSessionLocal() as session:
            payment = await session.scalar(
                select(Payment).where(
                    Payment.id == payment_id,
                    Payment.user_id == user_id,
                )
            )
            user = await session.scalar(select(User).where(User.id == user_id))
            if not payment or not user or payment.user_id != user.id:
                await callback.answer("Платёж не найден", show_alert=True)
                return
            if payment.status != "refund_pending":
                await callback.answer(
                    "Платёж уже обработан или больше не ожидает сверки",
                    show_alert=True,
                )
                return

            if external_result == "confirmed":
                changed = await confirm_pending_refund(
                    session,
                    user,
                    payment.telegram_charge_id,
                )
            else:
                changed = await cancel_pending_refund(
                    session,
                    user,
                    payment.telegram_charge_id,
                )
            if not changed:
                await callback.answer("Состояние платежа уже изменилось", show_alert=True)
                return
            await session.commit()
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    if external_result == "confirmed":
        logger.warning(
            "admin_audit reconciled_stars_refund actor=%s user=%s payment=%s external=confirmed",
            callback.from_user.id,
            user.telegram_id,
            payment_id,
        )
        await callback.message.edit_text(
            f"✅ Возврат {payment.stars} ⭐ подтверждён в Telegram; "
            f"локальный учёт завершён для пользователя "
            f"<code>{user.telegram_id}</code>."
        )
    else:
        logger.warning(
            "admin_audit reopened_stars_payment actor=%s user=%s payment=%s external=not_refunded",
            callback.from_user.id,
            user.telegram_id,
            payment_id,
        )
        await callback.message.edit_text(
            "Платёж возвращён в доступные завершённые платежи. "
            "Telegram не подтвердил возврат."
        )
    await callback.answer("Сверка сохранена")


async def _confirm_admin_payment_refund(
    callback: CallbackQuery,
    user_id_text: str,
    payment_id_text: str,
) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    if _parse_admin_callback_int(user_id_text) is None or _parse_admin_callback_int(payment_id_text) is None:
        await callback.answer("Некорректный платёж", show_alert=True)
        return
    user_id = int(user_id_text)
    payment_id = int(payment_id_text)
    try:
        async with AsyncSessionLocal() as session:
            payment = await session.scalar(select(Payment).where(Payment.id == payment_id))
            if not payment or payment.user_id != user_id:
                await callback.answer("Платёж не принадлежит выбранному пользователю", show_alert=True)
                return
            user = await session.scalar(select(User).where(User.id == user_id))
            if not user or user.id != payment.user_id:
                await callback.answer("Владелец платежа не найден", show_alert=True)
                return
            if (
                payment.status not in {"completed", "refund_confirmed"}
                or payment.refunded_at is not None
                or payment.kind not in {"currency_pack", "premium"}
            ):
                await callback.answer("Платёж уже возвращён или не подлежит возврату", show_alert=True)
                return

            from app.handlers.premium import refund_telegram_payment

            refunded = await refund_telegram_payment(
                callback.bot,
                session,
                user,
                payment.telegram_charge_id,
            )
    except (TelegramAPIError, ValueError, RuntimeError) as exc:
        logger.warning(
            "Admin Stars refund failed actor=%s user=%s payment=%s: %s",
            callback.from_user.id,
            user_id,
            payment_id,
            exc,
        )
        await callback.answer("Возврат не выполнен. Проверьте статус платежа.", show_alert=True)
        return

    if not refunded:
        await callback.answer(
            "Telegram не подтвердил возврат; платёж не изменён",
            show_alert=True,
        )
        return

    logger.info(
        "admin_audit stars_refund actor=%s user=%s payment=%s",
        callback.from_user.id,
        user.telegram_id,
        payment_id,
    )
    await callback.answer("Возврат Stars выполнен")
    await callback.message.edit_text(
        f"✅ Возврат {payment.stars} ⭐ для пользователя "
        f"<code>{user.telegram_id}</code> завершён.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="К профилю", callback_data=f"admin:user:{user.id}")
        ]]),
    )


async def _begin_admin_balance_change(
    callback: CallbackQuery,
    state: FSMContext,
    user_id_text: str,
    direction: str,
) -> None:
    if _parse_admin_callback_int(user_id_text) is None or direction not in {"add", "remove"}:
        await callback.answer("Некорректная операция", show_alert=True)
        return
    user_id = int(user_id_text)
    async with AsyncSessionLocal() as session:
        target = await session.scalar(select(User).where(User.id == user_id))
    if not target:
        await callback.answer("Пользователь не найден", show_alert=True)
        return

    await state.set_data({"target_user_id": user_id, "direction": direction})
    await state.set_state(AdminBalanceChange.waiting_for_amount)
    action = "начислить" if direction == "add" else "списать"
    await callback.message.edit_text(
        f"Введите целую положительную сумму CC, которую нужно {action} пользователю "
        f"<code>{target.telegram_id}</code> (от 1 до 9 223 372 036 854 775 807).\n"
        "Операция будет записана в историю баланса.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="Отмена",
                callback_data=f"admin:user:{target.id}",
            )
        ]]),
    )
    await callback.answer()


async def _show_admin_balance_audit(callback: CallbackQuery) -> None:
    async with AsyncSessionLocal() as session:
        rows = list((await session.execute(
            select(Transaction, User)
            .join(User, User.id == Transaction.user_id)
            .where(Transaction.type == "admin_adjustment")
            .order_by(Transaction.created_at.desc(), Transaction.id.desc())
            .limit(20)
        )).all())
    if not rows:
        text = "<b>🧾 Журнал изменений баланса</b>\n\nАдминистративных операций пока нет."
    else:
        lines = []
        for transaction, user in rows:
            created = transaction.created_at.strftime("%d.%m.%Y %H:%M")
            amount = f"+{transaction.amount}" if transaction.amount > 0 else str(transaction.amount)
            raw_reason = transaction.description or "Причина не указана"
            reason = escape(raw_reason[:120])
            if len(raw_reason) > 120:
                reason += "…"
            lines.append(
                f"• {created} · пользователь <code>{user.telegram_id}</code> · "
                f"<b>{amount} CC</b>\n  {reason}"
            )
        text = "<b>🧾 Последние изменения баланса</b>\n\n" + "\n".join(lines)
    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")
        ]]),
    )
    await callback.answer()


async def _set_admin_user_block(
    callback: CallbackQuery,
    user_id_text: str,
    *,
    blocked: bool,
) -> None:
    if _parse_admin_callback_int(user_id_text) is None:
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        target = await session.scalar(
            select(User)
            .where(User.id == int(user_id_text))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not target:
            await callback.answer("Пользователь не найден", show_alert=True)
            return
        if blocked and target.telegram_id in _admin_ids():
            await callback.answer(
                "Нельзя блокировать аккаунт администратора.",
                show_alert=True,
            )
            return
        target.is_blocked = blocked
        await session.commit()
        telegram_id = target.telegram_id
    logger.info(
        "admin_audit user_block actor=%s target=%s blocked=%s",
        callback.from_user.id,
        telegram_id,
        blocked,
    )
    await callback.answer(
        f"Пользователь {telegram_id} {'заблокирован' if blocked else 'разблокирован'}"
    )
    await _show_admin_users(callback, answer_callback=False)


async def _show_toggle_block_confirmation(
    callback: CallbackQuery,
    user_id_text: str,
) -> None:
    if _parse_admin_callback_int(user_id_text) is None:
        await callback.answer("Некорректный пользователь", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        target = await session.scalar(
            select(User).where(User.id == int(user_id_text))
        )
    if not target:
        await callback.answer("Пользователь не найден", show_alert=True)
        return
    should_block = not target.is_blocked
    if should_block and target.telegram_id in _admin_ids():
        await callback.answer(
            "Нельзя блокировать аккаунт администратора.",
            show_alert=True,
        )
        return
    action = "заблокировать" if should_block else "разблокировать"
    await callback.message.edit_text(
        f"Подтвердите действие: {action} пользователя "
        f"<code>{target.telegram_id}</code>?",
        reply_markup=_confirm_action_keyboard(
            f"admin:toggle_block_apply:{target.id}:{1 if should_block else 0}",
            f"admin:user:{target.id}",
            f"✅ Да, {action}",
        ),
    )
    await callback.answer()


async def _ensure_admin_message(message: Message, state: FSMContext) -> bool:
    if message.from_user.id in _admin_ids():
        return True
    await state.clear()
    await message.answer("⛔ Доступ запрещён.")
    return False


async def _cancel_admin_flow_if_requested(message: Message, state: FSMContext) -> bool:
    if (message.text or "").strip() not in {"/admin", "/cancel"}:
        return False
    await state.clear()
    if message.text and message.text.strip() == "/admin":
        await admin(message)
    else:
        await message.answer("Операция отменена.", reply_markup=_admin_keyboard())
    return True


def _parse_admin_circle_id(value: str) -> int | None:
    raw = (value or "").strip()
    if raw.startswith("#"):
        raw = raw[1:]
    return _parse_admin_callback_int(raw)


def _admin_circle_search_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="↩️ К контенту",
            callback_data="admin:group:content",
        )],
    ])


@router.message(AdminCircleSearch.waiting_for_id, F.text)
async def receive_admin_circle_search(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return

    circle_id = _parse_admin_circle_id(message.text or "")
    if circle_id is None:
        await message.answer(
            "Введите корректный номер кружка, например <code>123</code> или <code>#123</code>.",
            reply_markup=_admin_circle_search_keyboard(),
        )
        return

    async with AsyncSessionLocal() as session:
        circle = await session.scalar(
            select(VideoCircle).where(VideoCircle.id == circle_id)
        )
        if circle is not None:
            circle_id = circle.id
            status = circle.status
            file_id = circle.file_id

    await state.clear()
    if circle is None:
        await message.answer(
            f"Кружок #{circle_id} не найден.",
            reply_markup=_admin_circle_search_keyboard(),
        )
        return

    _, error = await _send_video_preview(message.bot, message.chat.id, file_id)
    if error:
        await message.answer(
            f"Кружок #{circle_id} найден, но Telegram не смог отправить видео: {escape(error)}",
            reply_markup=_admin_circle_search_keyboard(),
        )
        return
    await message.answer(
        f"✅ Найден кружок <b>#{circle_id}</b> · Статус: <b>{escape(status)}</b>.",
        reply_markup=_admin_circle_search_keyboard(),
    )


@router.message(AdminUserSearch.waiting_for_query, F.text)
async def receive_admin_user_search(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    parsed = _parse_admin_user_query(message.text or "")
    if parsed is None:
        await message.answer(
            "Введите корректный Telegram ID или username (до 64 символов).",
            reply_markup=_admin_search_keyboard(),
        )
        return
    kind, query = parsed
    condition = (
        User.telegram_id == query
        if kind == "telegram_id"
        else func.lower(User.username) == query
    )
    async with AsyncSessionLocal() as session:
        users = list((await session.scalars(
            select(User).where(condition).order_by(User.id).limit(10)
        )).all())
    await state.clear()
    if not users:
        await message.answer(
            "Пользователь не найден.",
            reply_markup=_admin_search_results_keyboard([]),
        )
        return
    await message.answer(
        f"Найдено пользователей: {len(users)}. Выберите профиль:",
        reply_markup=_admin_search_results_keyboard(users),
    )



@router.message(AdminCircleAuthor.waiting_for_username, F.text)
async def receive_admin_circle_author_username(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return

    try:
        username = normalize_admin_circle_author_username(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    if not username:
        await message.answer(
            "Username не может быть пустым. Для отключения нажмите «Удалить username» в настройке."
        )
        return

    async with AsyncSessionLocal() as session:
        await set_admin_circle_author_username(
            session, username, message.from_user.id
        )
        await session.commit()
    await state.clear()
    await message.answer(
        f"✅ Автор админских кружков установлен: <b>@{escape(username)}</b>.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text="👤 К настройке автора",
                callback_data="admin:circle_author",
            )],
            [InlineKeyboardButton(
                text="⌂ Панель администратора",
                callback_data="admin:main",
            )],
        ]),
    )


@router.message(AdminCoinPackAmount.waiting_for_value, F.text)
async def receive_admin_coin_pack_amount(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    raw_value = (message.text or "").strip()
    value = parse_bounded_int(raw_value, minimum=1, maximum=MAX_COIN_PACK_AMOUNT)
    if value is None:
        await message.answer(f"Введите целое число от 1 до {MAX_COIN_PACK_AMOUNT}.")
        return

    data = await state.get_data()
    pack_id = data.get("coin_pack_id")
    if not isinstance(pack_id, str) or pack_id not in COIN_PACKS:
        await state.clear()
        await message.answer("Сценарий настройки устарел. Откройте /admin.")
        return

    async with AsyncSessionLocal() as session:
        await set_coin_pack_amount(
            session,
            pack_id,
            value,
            message.from_user.id,
        )
        await session.commit()
    await state.clear()
    await message.answer(
        f"✅ Количество в пакете установлено: {value:,} CC.".replace(",", " "),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⭐ К настройкам пакетов", callback_data="admin:star_pricing")],
            [InlineKeyboardButton(text="⌂ Панель администратора", callback_data="admin:main")],
        ]),
    )


@router.message(AdminStarPricing.waiting_for_value, F.text)
async def receive_admin_star_price(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    raw_value = (message.text or "").strip()
    value = parse_bounded_int(raw_value, minimum=1, maximum=MAX_STAR_PRICE)
    if value is None:
        await message.answer(f"Введите целое число от 1 до {MAX_STAR_PRICE}.")
        return

    data = await state.get_data()
    setting_key = data.get("star_price_key")
    if not isinstance(setting_key, str) or setting_key not in DEFAULT_STAR_PRICES:
        await state.clear()
        await message.answer("Сценарий настройки устарел. Откройте /admin.")
        return

    async with AsyncSessionLocal() as session:
        await set_star_price(
            session,
            setting_key,
            value,
            message.from_user.id,
        )
        await session.commit()
    await state.clear()
    await message.answer(
        f"✅ Цена «{STAR_PRICE_LABELS[setting_key]}» установлена: {value:,} ⭐.".replace(",", " "),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⭐ К ценам Stars", callback_data="admin:star_pricing")],
            [InlineKeyboardButton(text="⌂ Панель администратора", callback_data="admin:main")],
        ]),
    )


@router.message(AdminBalanceChange.waiting_for_amount, F.text)
async def receive_admin_balance_amount(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    amount = _parse_balance_amount(message.text or "")
    if amount is None:
        await message.answer("Введите целое число от 1 до 9 223 372 036 854 775 807.")
        return
    data = await state.get_data()
    if not isinstance(data.get("target_user_id"), int) or data.get("direction") not in {"add", "remove"}:
        await state.clear()
        await message.answer("Операция устарела. Откройте профиль пользователя заново.")
        return
    await state.update_data(amount=amount)
    await state.set_state(AdminBalanceChange.waiting_for_reason)
    await message.answer(
        "Укажите обязательную причину изменения баланса (до 200 символов). "
        "Причина попадёт в историю пользователя и журнал администратора."
    )


@router.message(AdminBalanceChange.waiting_for_reason, F.text)
async def receive_admin_balance_reason(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    reason = (message.text or "").strip()
    if not reason:
        await message.answer("Причина обязательна. Опишите основание операции.")
        return
    if len(reason) > 200:
        await message.answer("Причина слишком длинная. Максимум — 200 символов.")
        return

    data = await state.get_data()
    user_id = data.get("target_user_id")
    amount = data.get("amount")
    direction = data.get("direction")
    if (
        not isinstance(user_id, int)
        or not isinstance(amount, int)
        or direction not in {"add", "remove"}
    ):
        await state.clear()
        await message.answer("Операция устарела. Откройте профиль пользователя заново.")
        return

    signed_amount = amount if direction == "add" else -amount
    description = f"Администратор {message.from_user.id}; причина: {reason}"
    try:
        async with AsyncSessionLocal() as session:
            target = await session.scalar(select(User).where(User.id == user_id))
            if not target:
                await state.clear()
                await message.answer("Пользователь не найден. Операция отменена.")
                return
            transaction = await change_balance(
                session,
                target,
                signed_amount,
                "admin_adjustment",
                description,
                idempotency_key=(
                    f"admin-adjustment:{message.from_user.id}:"
                    f"{message.chat.id}:{message.message_id}"
                ),
            )
            await session.commit()
            telegram_id = target.telegram_id
            new_balance = target.balance
            transaction_id = transaction.id
    except ValueError as exc:
        if "Недостаточно" in str(exc):
            await message.answer(
                "Недостаточно средств на балансе. Введите меньшую сумму или /cancel."
            )
            await state.set_state(AdminBalanceChange.waiting_for_amount)
            return
        if "Баланс выходит за пределы хранения" in str(exc):
            await message.answer(
                "После операции баланс превысит технический предел Circles Coin. "
                "Введите меньшую сумму или /cancel."
            )
            await state.set_state(AdminBalanceChange.waiting_for_amount)
            return
        raise

    await state.clear()
    logger.info(
        "admin_audit balance_change actor=%s target=%s amount=%s transaction=%s reason=%r",
        message.from_user.id,
        telegram_id,
        signed_amount,
        transaction_id,
        reason,
    )
    await message.answer(
        f"Изменение записано в журнал. Баланс пользователя <code>{telegram_id}</code>: "
        f"<b>{new_balance} CC</b>.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="Открыть профиль",
                callback_data=f"admin:user:{user_id}",
            )
        ]]),
    )


@router.message(AdminCampaign.waiting_for_content, F.text)
async def receive_campaign_content(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in _admin_ids():
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    content = (message.text or "").strip()
    if not content:
        await message.answer("Текст не должен быть пустым.")
        return
    if len(content) > 4000:
        await message.answer("Слишком длинный текст. Максимум — 4000 символов.")
        return
    campaign_type = (await state.get_data()).get("campaign_type")
    await state.update_data(content=content, button_url=None)
    if campaign_type == "ad":
        await state.set_state(AdminCampaign.waiting_for_button_url)
        await message.answer(
            "Пришлите ссылку для кнопки или отправьте /skip, чтобы пропустить."
        )
        return
    await _show_campaign_preview(message, state)


@router.message(AdminCampaign.waiting_for_content)
async def require_campaign_text(message: Message) -> None:
    await message.answer("Для рассылки отправьте текстовое сообщение.")


@router.message(AdminCampaign.waiting_for_button_url, F.text)
async def receive_campaign_button_url(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in _admin_ids():
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    raw_url = (message.text or "").strip()
    if raw_url == "/skip":
        await state.update_data(button_url=None)
        await _show_campaign_preview(message, state)
        return
    parsed_url = urlsplit(raw_url)
    if (
        parsed_url.scheme not in {"https", "http"}
        or not parsed_url.netloc
        or len(raw_url) > 512
    ):
        await message.answer("Нужна корректная ссылка, начинающаяся с https:// или http://, либо /skip.")
        return
    await state.update_data(button_url=raw_url)
    await _show_campaign_preview(message, state)


@router.message(AdminCampaign.waiting_for_button_url)
async def require_campaign_button_url(message: Message) -> None:
    await message.answer("Отправьте ссылку текстом или /skip.")


@router.message(AdminCampaign.confirming)
async def remind_campaign_confirmation(message: Message) -> None:
    await message.answer("Предпросмотр готов. Отправьте или отмените кампанию кнопками выше.")


async def _show_campaign_preview(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    content = data.get("content")
    if not isinstance(content, str) or not content:
        await state.clear()
        await message.answer("Черновик не найден. Начните создание кампании заново через /admin.")
        return
    is_ad = data.get("campaign_type") == "ad"
    preview = (
        f"📢 <b>Реклама</b>\n\n{escape(content)}"
        if is_ad
        else escape(content)
    )
    button_url = data.get("button_url")
    markup = _campaign_markup(button_url, data.get("button_callback"))
    await message.answer(preview, parse_mode=ParseMode.HTML, reply_markup=markup)
    await state.set_state(AdminCampaign.confirming)
    await message.answer(
        f"Предпросмотр {'рекламы' if is_ad else 'рассылки'}. "
        "Отправить всем активным пользователям?",
        reply_markup=_campaign_confirmation_keyboard(),
    )


def _campaign_recipient_filters(
    campaign_type: str,
) -> list[ColumnElement[bool]]:
    recipient_filters = [User.is_blocked.is_(False)]
    if campaign_type == "ad":
        recipient_filters.append(User.disable_ads.is_(False))
    return recipient_filters


async def _campaign_recipient_window(campaign_type: str) -> tuple[int, int]:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(func.count(User.id), func.max(User.id)).where(
                *_campaign_recipient_filters(campaign_type)
            )
        )
        total, max_user_id = result.one()
    return total or 0, max_user_id or 0


async def _campaign_recipient_page(
    campaign_type: str,
    *,
    after_user_id: int,
    max_user_id: int,
) -> list[tuple[int, int]]:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(User.id, User.telegram_id)
            .where(
                *_campaign_recipient_filters(campaign_type),
                User.id > after_user_id,
                User.id <= max_user_id,
            )
            .order_by(User.id)
            .limit(CAMPAIGN_RECIPIENT_BATCH_SIZE)
        )
        return list(result.all())


async def _send_admin_campaign(
    callback: CallbackQuery,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    content = data.get("content")
    campaign_type = data.get("campaign_type")
    button_url = data.get("button_url")
    if (
        await state.get_state() != AdminCampaign.confirming.state
        or not isinstance(content, str)
        or campaign_type not in {"broadcast", "ad"}
    ):
        await callback.answer("Черновик не найден. Создайте кампанию заново.", show_alert=True)
        await state.clear()
        return

    text = (
        f"📢 <b>Реклама</b>\n\n{escape(content)}"
        if campaign_type == "ad"
        else escape(content)
    )
    markup = _campaign_markup(button_url, data.get("button_callback"))

    recipient_count, max_user_id = await _campaign_recipient_window(campaign_type)
    await state.clear()
    await callback.answer("Отправка началась")
    progress = await callback.bot.send_message(
        callback.from_user.id,
        f"Отправляю {'рекламу' if campaign_type == 'ad' else 'рассылку'}: "
        f"0/{recipient_count}",
        parse_mode=None,
    )

    sent = 0
    failed = 0
    processed = 0
    last_user_id = 0
    while last_user_id < max_user_id:
        recipients = await _campaign_recipient_page(
            campaign_type,
            after_user_id=last_user_id,
            max_user_id=max_user_id,
        )
        if not recipients:
            break
        for user_id, telegram_id in recipients:
            last_user_id = user_id
            processed += 1
            attempts = 0
            while True:
                try:
                    await callback.bot.send_message(
                        telegram_id,
                        text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                    )
                    sent += 1
                    break
                except TelegramRetryAfter as exc:
                    await asyncio.sleep(exc.retry_after + 0.1)
                except TelegramForbiddenError:
                    failed += 1
                    break
                except TelegramBadRequest as exc:
                    logger.warning("Campaign delivery rejected for one recipient: %s", exc.message)
                    failed += 1
                    break
                except TelegramNetworkError as exc:
                    attempts += 1
                    if attempts >= 3:
                        logger.warning("Campaign delivery failed after retries: %s", exc)
                        failed += 1
                        break
                    await asyncio.sleep(attempts)
                except TelegramServerError as exc:
                    attempts += 1
                    if attempts >= 3:
                        logger.warning("Campaign server error after retries: %s", exc)
                        failed += 1
                        break
                    await asyncio.sleep(attempts)

            if processed % 100 == 0:
                await progress.edit_text(
                    f"Отправка: {processed}/{recipient_count} · "
                    f"доставлено {sent} · ошибок {failed}",
                    parse_mode=None,
                )
            await asyncio.sleep(0.05)

    await progress.edit_text(
        f"Готово. Доставлено: {sent} из {recipient_count}. "
        f"Обработано: {processed}. Не удалось: {failed}.",
        parse_mode=None,
    )


async def _show_sponsor_channels(
    callback: CallbackQuery,
    *,
    answer_callback: bool = True,
) -> None:
    async with AsyncSessionLocal() as session:
        sponsors = list((await session.scalars(
            select(SponsorChannel).order_by(SponsorChannel.id)
        )).all())
    names = "\n".join(f"• {escape(sponsor.title)}" for sponsor in sponsors)
    text = (
        "<b>Каналы обязательной подписки</b>\n"
        f"{names}\n\n"
        "Пользователи должны подписаться на все каналы. "
        "Бот должен быть администратором каждого канала."
        if sponsors
        else "Каналы спонсоров не настроены. Обязательная подписка выключена."
    )
    await callback.message.edit_text(text, reply_markup=_sponsor_admin_keyboard(sponsors))
    if answer_callback:
        await callback.answer()


async def _show_sponsor_remove_confirmation(
    callback: CallbackQuery,
    sponsor_id_text: str,
) -> None:
    if _parse_admin_callback_int(sponsor_id_text) is None:
        await callback.answer("Некорректный канал", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        sponsor = await session.scalar(
            select(SponsorChannel).where(SponsorChannel.id == int(sponsor_id_text))
        )
    if not sponsor:
        await callback.answer("Канал не найден", show_alert=True)
        return
    await callback.message.edit_text(
        f"Удалить канал <b>{escape(sponsor.title)}</b> из списка обязательной подписки?\n"
        "Пользователи больше не будут проверяться на его подписку.",
        reply_markup=_confirm_action_keyboard(
            f"admin:sponsor_remove_confirm:{sponsor.id}",
            "admin:sponsors",
            "🗑 Да, удалить канал",
        ),
    )
    await callback.answer()


@router.message(AdminSponsor.waiting_for_channel, F.text)
async def receive_sponsor_channel(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in _admin_ids():
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    invite_url = (message.text or "").strip()
    parsed_url = urlsplit(invite_url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.netloc.lower() not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}
        or not parsed_url.path.strip("/")
        or len(invite_url) > 512
    ):
        await message.answer("Отправьте обычную ссылку Telegram на канал или приглашение вида https://t.me/...")
        return
    channel_username = parsed_url.path.strip("/").split("/", 1)[0]
    if channel_username.startswith(("+", "joinchat")):
        await message.answer(
            "Пригласительная ссылка не позволяет боту определить канал. "
            "Отправьте публичную ссылку вида https://t.me/channel."
        )
        return

    try:
        bot_user = await message.bot.get_me()
        chat = await message.bot.get_chat(f"@{channel_username}")
        bot_member = await message.bot.get_chat_member(chat.id, bot_user.id)
    except TelegramAPIError:
        await message.answer(
            "Не удалось открыть этот канал. Проверьте ссылку и убедитесь, что бот добавлен в канал."
        )
        return
    if bot_member.status not in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}:
        await message.answer("Сначала назначьте бота администратором этого канала.")
        return

    async with AsyncSessionLocal() as session:
        sponsors = list((await session.scalars(
            select(SponsorChannel).order_by(SponsorChannel.id)
        )).all())
        if len(sponsors) >= 10:
            await message.answer("Можно добавить не более 10 каналов.")
            return
        if any(sponsor.chat_id == str(chat.id) for sponsor in sponsors):
            await message.answer("Этот канал уже добавлен.")
            return
        sponsor = SponsorChannel(
            chat_id=str(chat.id),
            invite_url=invite_url,
            title=(getattr(chat, "title", None) or f"Спонсор {len(sponsors) + 1}")[:128],
        )
        session.add(sponsor)
        await session.flush()
        from app.services.sponsor_notifications import queue_sponsor_notification
        await queue_sponsor_notification(session, sponsor.id)
        await session.commit()
    invalidate_sponsor_cache()
    await state.clear()
    await message.answer(
        "Канал добавлен в обязательную подписку. Рассылка приглашений с наградой +1 CC поставлена в очередь.",
        reply_markup=_admin_keyboard(),
    )


@router.message(AdminSponsor.waiting_for_channel)
async def require_sponsor_channel_text(message: Message) -> None:
    await message.answer("Отправьте данные канала одной текстовой строкой.")


async def _remove_sponsor_channel(
    callback: CallbackQuery,
    sponsor_id_text: str,
) -> None:
    if _parse_admin_callback_int(sponsor_id_text) is None:
        await callback.answer("Некорректный канал", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        sponsor = await session.scalar(
            select(SponsorChannel).where(SponsorChannel.id == int(sponsor_id_text))
        )
        if not sponsor:
            await callback.answer("Канал не найден", show_alert=True)
            return
        await session.delete(sponsor)
        await session.commit()
    invalidate_sponsor_cache()
    await callback.answer("Канал удалён из обязательной подписки")
    await _show_sponsor_channels(callback, answer_callback=False)


@router.message(AdminBulkAddCircles.waiting_for_video, F.video_note)
async def add_admin_circle(message: Message, state: FSMContext) -> None:
    if message.from_user.id not in _admin_ids():
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    async with AsyncSessionLocal() as session:
        admin_author_username = await get_admin_circle_author_username(session)
        if not admin_author_username:
            await session.rollback()
            await state.clear()
            await message.answer(
                "⛔ Импорт остановлен: сначала настройте постоянный контакт автора админских кружков.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(
                        text="👤 Настроить автора",
                        callback_data="admin:circle_author",
                    )],
                    [InlineKeyboardButton(
                        text="⌂ Панель администратора",
                        callback_data="admin:main",
                    )],
                ]),
            )
            return
        user = await get_or_create_user(session, message.from_user)
        circle = VideoCircle(
            author_id=user.id,
            file_id=message.video_note.file_id,
            status="approved",
            is_moderated=True,
            is_anonymous=True,
        )
        session.add(circle)
        await session.flush()
        await register_published_circle(
            session,
            circle.id,
            source="admin_import",
        )
        session.add(AdminActionLog(
            admin_telegram_id=message.from_user.id,
            action="trusted_import",
            videocircle_id=circle.id,
            reason="Trusted administrator import; immediate publication",
        ))
        await session.commit()
    await message.answer(
        "✅ Кружок добавлен в ленту. Отправьте следующий или завершите загрузку.",
        reply_markup=_admin_bulk_add_keyboard(),
    )


@router.message(AdminBulkAddCircles.waiting_for_video)
async def require_admin_circle(message: Message) -> None:
    await message.answer("Отправьте именно видеокружок или завершите загрузку кнопкой.")


async def _show_admin_delete_queue(
    callback: CallbackQuery,
    *,
    offset: int,
    page_size: int = 15,
) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count()).select_from(VideoCircle).where(
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
        circles = list((await session.scalars(
            select(VideoCircle)
            .where(
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
            .order_by(VideoCircle.created_at.desc(), VideoCircle.id.desc())
            .offset(offset)
            .limit(page_size)
        )).all())
    text = (
        "Выберите кружок для удаления:"
        if circles
        else "В ленте пока нет кружков."
    )
    await callback.message.edit_text(
        f"{text}\nСтраница {offset // page_size + 1}."
        if total
        else text,
        reply_markup=_admin_delete_queue_keyboard(
            circles,
            offset=offset,
            total=total or 0,
            page_size=page_size,
        ),
    )
    await callback.answer()


async def _show_admin_delete_confirmation(
    callback: CallbackQuery,
    circle_id_text: str,
) -> None:
    if _parse_admin_callback_int(circle_id_text) is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        circle = await session.scalar(
            select(VideoCircle).where(
                VideoCircle.id == int(circle_id_text),
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
    if not circle:
        await callback.answer("Кружок уже удалён или не найден", show_alert=True)
        return
    await callback.message.answer_video_note(
        video_note=circle.file_id,
        protect_content=True,
        reply_markup=_admin_delete_confirm_keyboard(circle.id),
    )
    await callback.answer()


async def _delete_admin_circle(
    callback: CallbackQuery,
    circle_id_text: str,
) -> None:
    if _parse_admin_callback_int(circle_id_text) is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        author_id = await session.scalar(
            select(VideoCircle.author_id).where(VideoCircle.id == int(circle_id_text))
        )
        author = (
            await lock_author_for_moderation(session, author_id)
            if author_id is not None
            else None
        )
        if author is None:
            await callback.answer("Кружок уже удалён или не найден", show_alert=True)
            return
        circle = await session.scalar(
            select(VideoCircle)
            .where(VideoCircle.id == int(circle_id_text))
            .with_for_update(of=VideoCircle)
            .execution_options(populate_existing=True)
        )
        if not circle or circle.author_id != author.id or circle.status != "approved" or not circle.is_moderated:
            await callback.answer("Кружок уже удалён или не найден", show_alert=True)
            return
        circle.status = "rejected"
        await session.execute(
            update(Complaint)
            .where(Complaint.videocircle_id == circle.id, Complaint.status == "open")
            .values(status="actioned")
        )
        circle_id = circle.id
        await session.commit()
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Кружок удалён из ленты")
    await callback.message.answer(
        f"Кружок #{circle_id} удалён из ленты.",
        reply_markup=_admin_keyboard(),
    )


async def _show_pending_queue(
    callback: CallbackQuery,
    *,
    offset: int = 0,
) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count()).select_from(VideoCircle).where(
                VideoCircle.status == "pending",
                VideoCircle.is_moderated.is_(False),
            )
        )
        total = total or 0
        offset = min(
            (max(0, offset) // 20) * 20,
            max(0, ((total - 1) // 20) * 20),
        )
        circles = list((await session.scalars(
            select(VideoCircle)
            .options(selectinload(VideoCircle.author))
            .where(VideoCircle.status == "pending", VideoCircle.is_moderated.is_(False))
            .order_by(VideoCircle.created_at.asc(), VideoCircle.id.asc())
            .offset(offset)
            .limit(20)
        )).all())

    if not circles:
        text = "✅ Нет кружков для модерации."
    else:
        text = "<b>📝 Кружки на проверку</b>\nВыберите кружок, чтобы посмотреть видео и данные автора."
    if circles:
        text += f"\nПоказано {offset + 1}–{offset + len(circles)} из {total}."
    await callback.message.edit_text(
        text,
        reply_markup=_queue_keyboard(
            circles,
            action="review",
            offset=offset,
            total=total,
        ),
    )
    await callback.answer()


async def _show_profile_queue(
    callback: CallbackQuery,
    *,
    offset: int = 0,
) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count()).select_from(CreatorProfile).where(
                CreatorProfile.moderation_status == "pending"
            )
        )
        total = total or 0
        offset = min(
            (max(0, offset) // ADMIN_QUEUE_PAGE_SIZE) * ADMIN_QUEUE_PAGE_SIZE,
            max(0, ((total - 1) // ADMIN_QUEUE_PAGE_SIZE) * ADMIN_QUEUE_PAGE_SIZE),
        )
        profiles = list((await session.scalars(
            select(CreatorProfile)
            .where(CreatorProfile.moderation_status == "pending")
            .order_by(CreatorProfile.submitted_at.asc(), CreatorProfile.id.asc())
            .offset(offset)
            .limit(ADMIN_QUEUE_PAGE_SIZE)
        )).all())
    if not profiles:
        await callback.message.edit_text(
            "Очередь модерации анкет пуста.",
            reply_markup=_admin_keyboard(),
        )
        await callback.answer()
        return
    rows = [
        [InlineKeyboardButton(
            text=f"👤 Анкета #{profile.id}",
            callback_data=f"admin:profile_review:{profile.id}",
            style=ButtonStyle.PRIMARY,
        )]
        for profile in profiles
    ]
    navigation = []
    if offset:
        navigation.append(InlineKeyboardButton(
            text="⬅️",
            callback_data=f"admin:profile_queue:page:{offset - ADMIN_QUEUE_PAGE_SIZE}",
        ))
    if offset + len(profiles) < total:
        navigation.append(InlineKeyboardButton(
            text="➡️",
            callback_data=f"admin:profile_queue:page:{offset + ADMIN_QUEUE_PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")])
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    await callback.message.edit_text(
        f"👤 <b>Анкеты на модерации</b>\n"
        f"Показано {offset + 1}–{offset + len(profiles)} из {total}.",
        reply_markup=keyboard,
    )
    await callback.answer()


async def _show_profile_review(callback: CallbackQuery, profile_id_text: str) -> None:
    if _parse_admin_callback_int(profile_id_text) is None:
        await callback.answer("Некорректная анкета", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.id == int(profile_id_text))
        )
        user = await session.scalar(
            select(User).where(User.id == profile.user_id)
        ) if profile else None
        if not profile or not user or profile.moderation_status != "pending":
            await callback.answer("Анкета больше не ожидает модерации", show_alert=True)
            return
        nickname = profile.pending_nickname or profile.nickname
        description = (
            profile.pending_description
            if profile.pending_description is not None
            else profile.description
        )
        photo_file_id = profile.pending_photo_file_id or profile.photo_file_id
        collection_price = (
            profile.pending_collection_price
            if profile.pending_collection_price is not None
            else profile.collection_price
        )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="✅ Одобрить",
                callback_data=f"admin:profile:approve:{profile_id_text}",
                style=ButtonStyle.SUCCESS,
            ),
            InlineKeyboardButton(
                text="❌ Отклонить",
                callback_data=f"admin:profile:reject:{profile_id_text}",
                style=ButtonStyle.DANGER,
            ),
        ],
        [InlineKeyboardButton(text="⬅️ К очереди", callback_data="admin:profile_queue")],
    ])
    await callback.message.edit_text(
        f"👤 <b>Проверка анкеты #{profile.id}</b>\n"
        f"Автор: {escape(user.full_name or f'User {user.id}')}\n"
        f"Никнейм: <b>{escape(nickname)}</b>\n"
        f"Цена полного набора: <b>{collection_price if collection_price is not None else 'не указана'} CC</b>\n\n"
        f"{escape(description or 'Описание не указано')}",
        reply_markup=keyboard,
    )
    if photo_file_id:
        await callback.message.answer_photo(photo_file_id)
    await callback.answer()


async def _show_profile_complaints(
    callback: CallbackQuery,
    *,
    offset: int = 0,
) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count()).select_from(ProfileComplaint).where(
                ProfileComplaint.status == "open"
            )
        )
        total = total or 0
        offset = min(
            (max(0, offset) // ADMIN_QUEUE_PAGE_SIZE) * ADMIN_QUEUE_PAGE_SIZE,
            max(0, ((total - 1) // ADMIN_QUEUE_PAGE_SIZE) * ADMIN_QUEUE_PAGE_SIZE),
        )
        complaints = list((await session.scalars(
            select(ProfileComplaint)
            .where(ProfileComplaint.status == "open")
            .order_by(ProfileComplaint.created_at.asc(), ProfileComplaint.id.asc())
            .offset(offset)
            .limit(ADMIN_QUEUE_PAGE_SIZE)
        )).all())
    if not complaints:
        await callback.message.edit_text(
            "Открытых жалоб на анкеты нет.",
            reply_markup=_admin_keyboard(),
        )
        await callback.answer()
        return
    rows = [
        [InlineKeyboardButton(
            text=f"⚠️ Жалоба #{complaint.id} · анкета #{complaint.profile_id}",
            callback_data=f"admin:profile_complaint:{complaint.id}",
            style=ButtonStyle.DANGER,
        )]
        for complaint in complaints
    ]
    navigation = []
    if offset:
        navigation.append(InlineKeyboardButton(
            text="⬅️",
            callback_data=f"admin:profile_complaints:page:{offset - ADMIN_QUEUE_PAGE_SIZE}",
        ))
    if offset + len(complaints) < total:
        navigation.append(InlineKeyboardButton(
            text="➡️",
            callback_data=f"admin:profile_complaints:page:{offset + ADMIN_QUEUE_PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")])
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
    await callback.message.edit_text(
        f"⚠️ <b>Открытые жалобы на анкеты</b>\n"
        f"Показано {offset + 1}–{offset + len(complaints)} из {total}.",
        reply_markup=keyboard,
    )
    await callback.answer()


async def _show_advertising_tasks(
    callback: CallbackQuery,
    *,
    offset: int = 0,
) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count()).select_from(AdvertisingTask)
        )
        total = total or 0
        offset = min(
            (max(0, offset) // ADMIN_QUEUE_PAGE_SIZE) * ADMIN_QUEUE_PAGE_SIZE,
            max(0, ((total - 1) // ADMIN_QUEUE_PAGE_SIZE) * ADMIN_QUEUE_PAGE_SIZE),
        )
        tasks = list((await session.scalars(
            select(AdvertisingTask)
            .order_by(AdvertisingTask.id.desc())
            .offset(offset)
            .limit(ADMIN_QUEUE_PAGE_SIZE)
        )).all())
    rows = [[InlineKeyboardButton(
        text=f"{'🟢 Выключить' if task.is_active else '⚪ Включить'} · {task.title[:30]} · {task.reward_amount} CC",
        callback_data=f"admin:advertising_task_set:{task.id}:{0 if task.is_active else 1}",
    )] for task in tasks]
    navigation = []
    if offset:
        navigation.append(InlineKeyboardButton(
            text="⬅️",
            callback_data=f"admin:advertising_tasks:page:{offset - ADMIN_QUEUE_PAGE_SIZE}",
        ))
    if offset + len(tasks) < total:
        navigation.append(InlineKeyboardButton(
            text="➡️",
            callback_data=f"admin:advertising_tasks:page:{offset + ADMIN_QUEUE_PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.extend([
        [InlineKeyboardButton(
            text="➕ Создать задание",
            callback_data="admin:advertising_task_create",
            style=ButtonStyle.SUCCESS,
        )],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")],
    ])
    await callback.message.edit_text(
        "<b>📋 Рекламные задания</b>\n"
        "Нажмите на задание, чтобы переключить его активность.\n"
        + (
            f"Показано {offset + 1}–{offset + len(tasks)} из {total}."
            if tasks
            else "Заданий пока нет."
        ),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


async def _show_first_purchase_bonus(callback: CallbackQuery) -> None:
    config = configured_first_purchase_bonus()
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        campaign = await session.scalar(
            select(FirstPurchaseCampaign)
            .where(
                FirstPurchaseCampaign.is_active.is_(True),
                FirstPurchaseCampaign.started_at <= now,
                FirstPurchaseCampaign.expires_at > now,
            )
            .order_by(FirstPurchaseCampaign.id.desc())
            .limit(1)
        )
        grants = await session.scalar(
            select(func.count(FirstPurchaseBonusGrant.id))
        )
    if campaign:
        campaign_status = (
            f"✅ Активна до <b>{campaign.expires_at.strftime('%d.%m.%Y %H:%M UTC')}</b>\n"
            f"Награда: <b>{campaign.percent}%</b> · длительность: <b>{campaign.duration_hours} ч.</b>"
        )
        button_text = "⏹ Отключить кампанию"
        desired_enabled = False
    else:
        campaign_status = "⚪ Кампания не активна."
        button_text = f"▶️ Активировать на {config['hours']} ч. · {config['percent']}%"
        desired_enabled = True
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=button_text,
            callback_data=f"admin:first_purchase_bonus_set:{1 if desired_enabled else 0}",
            style=ButtonStyle.SUCCESS if desired_enabled else ButtonStyle.DANGER,
        )],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")],
    ])
    await callback.message.edit_text(
        "<b>🎁 Бонус первой покупки</b>\n\n"
        f"{campaign_status}\n"
        f"Всего выдано бонусов: <b>{grants or 0}</b>\n"
        f"Настройки новой кампании: <b>{config['percent']}%</b> на <b>{config['hours']} ч.</b>",
        reply_markup=keyboard,
    )
    await callback.answer()


async def _set_first_purchase_bonus(
    callback: CallbackQuery,
    *,
    enabled: bool,
) -> None:
    config = None
    if enabled:
        try:
            config = configured_first_purchase_bonus()
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        if config["percent"] < 1:
            await callback.answer("Процент бонуса должен быть больше нуля", show_alert=True)
            return

    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        # Serialize campaign changes across bot instances.
        await session.execute(select(func.pg_advisory_xact_lock(184227, 0)))
        active_campaign = await session.scalar(
            select(FirstPurchaseCampaign)
            .where(
                FirstPurchaseCampaign.is_active.is_(True),
                FirstPurchaseCampaign.started_at <= now,
                FirstPurchaseCampaign.expires_at > now,
            )
            .order_by(FirstPurchaseCampaign.id.desc())
            .limit(1)
            .with_for_update()
        )
        if enabled:
            if active_campaign is None:
                await session.execute(
                    update(FirstPurchaseCampaign)
                    .where(FirstPurchaseCampaign.is_active.is_(True))
                    .values(is_active=False)
                )
                admin_user = await session.scalar(
                    select(User).where(User.telegram_id == callback.from_user.id)
                )
                session.add(FirstPurchaseCampaign(
                    percent=config["percent"],
                    duration_hours=config["hours"],
                    started_at=now,
                    expires_at=now + timedelta(hours=config["hours"]),
                    is_active=True,
                    created_by=admin_user.id if admin_user else None,
                ))
        else:
            await session.execute(
                update(FirstPurchaseCampaign)
                .where(FirstPurchaseCampaign.is_active.is_(True))
                .values(is_active=False)
            )
        await session.commit()
    await _show_first_purchase_bonus(callback)


async def _set_advertising_task_active(
    callback: CallbackQuery,
    task_id_text: str,
    *,
    active: bool,
) -> None:
    if _parse_admin_callback_int(task_id_text) is None:
        await callback.answer("Некорректное задание", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        task = await session.scalar(
            select(AdvertisingTask)
            .where(AdvertisingTask.id == int(task_id_text))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not task:
            await callback.answer("Задание не найдено", show_alert=True)
            return
        task.is_active = active
        await session.commit()
    await _show_advertising_tasks(callback)


@router.message(AdminAdvertisingTask.waiting_for_code, F.text)
async def receive_advertising_task_code(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    code = (message.text or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{3,64}", code):
        await message.answer("Код может содержать 3–64 символа: латиница, цифры, _ или -.")
        return
    await state.update_data(advertising_task_code=code)
    await state.set_state(AdminAdvertisingTask.waiting_for_title)
    await message.answer("Введите название задания (2–128 символов).")


@router.message(AdminAdvertisingTask.waiting_for_title, F.text)
async def receive_advertising_task_title(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    title = (message.text or "").strip()
    if not 2 <= len(title) <= 128:
        await message.answer("Название должно содержать 2–128 символов.")
        return
    await state.update_data(advertising_task_title=title)
    await state.set_state(AdminAdvertisingTask.waiting_for_description)
    await message.answer("Введите описание задания (до 300 символов).")


@router.message(AdminAdvertisingTask.waiting_for_description, F.text)
async def receive_advertising_task_description(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    description = (message.text or "").strip()
    if not description or len(description) > 300:
        await message.answer("Описание должно содержать 1–300 символов.")
        return
    await state.update_data(advertising_task_description=description)
    await state.set_state(AdminAdvertisingTask.waiting_for_channel)
    await message.answer(
        "Введите @username канала или его числовой chat ID. "
        "Бот должен иметь доступ к списку участников."
    )


@router.message(AdminAdvertisingTask.waiting_for_channel, F.text)
async def receive_advertising_task_channel(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    channel_id = (message.text or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_]{5,32}", channel_id):
        channel_id = f"@{channel_id}"
    elif not re.fullmatch(r"-100[0-9]{6,13}", channel_id):
        await message.answer("Введите @username канала или ID вида -1001234567890.")
        return
    await state.update_data(advertising_task_channel_id=channel_id)
    await state.set_state(AdminAdvertisingTask.waiting_for_url)
    await message.answer("Введите ссылку на канал или публикацию (https://t.me/...).")


@router.message(AdminAdvertisingTask.waiting_for_url, F.text)
async def receive_advertising_task_url(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    url = (message.text or "").strip()
    parsed_url = urlsplit(url)
    if (
        parsed_url.scheme != "https"
        or parsed_url.netloc.lower() not in {"t.me", "www.t.me", "telegram.me"}
        or not parsed_url.path.strip("/")
        or len(url) > 512
    ):
        await message.answer("Введите корректную ссылку https://t.me/... длиной до 512 символов.")
        return
    await state.update_data(advertising_task_url=url)
    await state.set_state(AdminAdvertisingTask.waiting_for_reward)
    await message.answer("Введите целую награду от 1 до 1000000 CC.")


@router.message(AdminAdvertisingTask.waiting_for_reward, F.text)
async def receive_advertising_task_reward(message: Message, state: FSMContext) -> None:
    if not await _ensure_admin_message(message, state):
        return
    if await _cancel_admin_flow_if_requested(message, state):
        return
    raw_reward = (message.text or "").strip()
    reward = parse_bounded_int(raw_reward, minimum=1, maximum=1_000_000)
    if reward is None:
        await message.answer("Введите целое число от 1 до 1000000 CC.")
        return
    data = await state.get_data()
    async with AsyncSessionLocal() as session:
        inserted_id = await session.scalar(
            pg_insert(AdvertisingTask)
            .values(
                code=data["advertising_task_code"],
                title=data["advertising_task_title"],
                description=data["advertising_task_description"],
                channel_id=data["advertising_task_channel_id"],
                url=data["advertising_task_url"],
                reward_kind="cc",
                reward_amount=reward,
                is_active=True,
            )
            .on_conflict_do_nothing(constraint="uq_advertising_task_code")
            .returning(AdvertisingTask.id)
        )
        if inserted_id is None:
            await state.clear()
            await message.answer(
                "Такой код уже используется. Создайте задание заново с другим кодом.",
                reply_markup=_admin_keyboard(),
            )
            return
        await queue_advertising_task_notification(session, inserted_id)
        await session.commit()
    await state.clear()
    await message.answer(
        "Рекламное задание создано. Рассылка пользователям, у которых рекламные задания включены, поставлена в очередь.",
        reply_markup=_admin_keyboard(),
    )


async def _show_profile_complaint(callback: CallbackQuery, complaint_id_text: str) -> None:
    if _parse_admin_callback_int(complaint_id_text) is None:
        await callback.answer("Некорректная жалоба", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        complaint = await session.scalar(
            select(ProfileComplaint).where(ProfileComplaint.id == int(complaint_id_text))
        )
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.id == complaint.profile_id)
        ) if complaint else None
        owner = await session.scalar(
            select(User).where(User.id == profile.user_id)
        ) if profile else None
        if not complaint or complaint.status != "open" or not profile:
            await callback.answer("Жалоба уже закрыта или анкета удалена", show_alert=True)
            return
        nickname = profile.nickname
        description = profile.description
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="⛔ Приостановить анкету",
                callback_data=f"admin:profile_complaint_action:suspend:{complaint_id_text}",
                style=ButtonStyle.DANGER,
            ),
            InlineKeyboardButton(
                text="✅ Отклонить жалобу",
                callback_data=f"admin:profile_complaint_action:dismiss:{complaint_id_text}",
                style=ButtonStyle.SUCCESS,
            ),
        ],
        [InlineKeyboardButton(text="⬅️ К жалобам", callback_data="admin:profile_complaints")],
    ])
    await callback.message.edit_text(
        f"⚠️ <b>Жалоба #{complaint.id}</b>\n"
        f"Анкета #{profile.id} · автор {escape(owner.full_name or f'User {owner.id}') if owner else 'не найден'}\n"
        f"Статус профиля: <b>{escape(profile.moderation_status)}</b>\n\n"
        f"<b>{escape(nickname)}</b>\n{escape(description or 'Описание не указано')}",
        reply_markup=keyboard,
    )
    await callback.answer()


async def _act_on_profile_complaint(
    callback: CallbackQuery,
    complaint_id_text: str,
    *,
    suspend: bool,
) -> None:
    if _parse_admin_callback_int(complaint_id_text) is None:
        await callback.answer("Некорректная жалоба", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        complaint = await session.scalar(
            select(ProfileComplaint)
            .where(ProfileComplaint.id == int(complaint_id_text))
            .with_for_update()
        )
        if not complaint or complaint.status != "open":
            await callback.answer("Жалоба уже рассмотрена", show_alert=True)
            return
        if suspend:
            profile = await session.scalar(
                select(CreatorProfile)
                .where(CreatorProfile.id == complaint.profile_id)
                .with_for_update()
            )
            if not profile:
                await callback.answer("Анкета не найдена", show_alert=True)
                return
            actor = await session.scalar(
                select(User).where(User.telegram_id == callback.from_user.id)
            )
            from app.services.marketplace import set_profile_moderation

            await set_profile_moderation(
                session,
                profile,
                "suspended",
                actor_id=actor.id if actor else None,
                reason=f"Profile complaint #{complaint.id}",
            )
            complaint.status = "actioned"
        else:
            complaint.status = "dismissed"
        await session.commit()
    await callback.message.edit_text(
        "Анкета приостановлена." if suspend else "Жалоба отклонена.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ К жалобам", callback_data="admin:profile_complaints")],
            [InlineKeyboardButton(text="⌂ Панель администратора", callback_data="admin:main")],
        ]),
    )
    await callback.answer("Решение сохранено")


async def _show_complaint_queue(
    callback: CallbackQuery,
    *,
    offset: int = 0,
) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count(func.distinct(VideoCircle.id)))
            .select_from(VideoCircle)
            .join(Complaint, Complaint.videocircle_id == VideoCircle.id)
            .where(
                Complaint.status == "open",
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
        total = total or 0
        offset = min(
            (max(0, offset) // 20) * 20,
            max(0, ((total - 1) // 20) * 20),
        )
        circles, counts = await _load_complaint_queue(session, offset=offset)

    if not circles:
        text = "✅ Открытых жалоб нет."
    else:
        text = (
            "<b>⚠️ Жалобы на кружки</b>\n"
            "Откройте карточку, чтобы посмотреть видео и причины.\n"
            f"Показано {offset + 1}–{offset + len(circles)} из {total}."
        )
    await callback.message.edit_text(
        text,
        reply_markup=_queue_keyboard(
            circles,
            action="complaint",
            complaint_counts=counts,
            offset=offset,
            total=total,
        ),
    )
    await callback.answer()


async def _show_pending_circle(callback: CallbackQuery, circle_id_text: str) -> None:
    if _parse_admin_callback_int(circle_id_text) is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        circle = await session.scalar(
            select(VideoCircle)
            .options(selectinload(VideoCircle.author))
            .where(
                VideoCircle.id == int(circle_id_text),
                VideoCircle.status == "pending",
                VideoCircle.is_moderated.is_(False),
            )
        )
    if not circle:
        await callback.answer("Кружок уже обработан или не найден", show_alert=True)
        return

    video = await callback.message.answer_video_note(
        video_note=circle.file_id,
        protect_content=True,
        reply_markup=_moderation_keyboard(circle.id),
    )
    await callback.message.answer(
        _circle_details(circle, "ПРОВЕРКА ПУБЛИКАЦИИ"),
        reply_parameters={"message_id": video.message_id},
        disable_notification=True,
    )
    await callback.answer()


async def _show_reported_circle(callback: CallbackQuery, circle_id_text: str) -> None:
    if _parse_admin_callback_int(circle_id_text) is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    circle_id = int(circle_id_text)
    async with AsyncSessionLocal() as session:
        circle = await session.scalar(
            select(VideoCircle)
            .options(selectinload(VideoCircle.author))
            .where(
                VideoCircle.id == circle_id,
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
        reports = list((await session.execute(
            select(Complaint, User)
            .join(User, User.id == Complaint.user_id)
            .where(Complaint.videocircle_id == circle_id, Complaint.status == "open")
            .order_by(Complaint.created_at.desc(), Complaint.id.desc())
            .limit(10)
        )).all())
        report_count = await session.scalar(
            select(func.count(Complaint.id)).where(
                Complaint.videocircle_id == circle_id,
                Complaint.status == "open",
            )
        )

    if not circle or not reports:
        await callback.answer("Жалоба уже обработана или кружок недоступен", show_alert=True)
        return
    video = await callback.message.answer_video_note(
        video_note=circle.file_id,
        protect_content=True,
        reply_markup=_complaint_keyboard(circle.id),
    )
    report_lines = []
    for report, reporter in reports:
        reporter_name = f"@{escape(reporter.username)}" if reporter.username else escape(reporter.full_name or "пользователь")
        report_lines.append(f"• {escape(report.reason or 'Причина не указана')} — {reporter_name}")
    await callback.message.answer(
        f"{_circle_details(circle, 'РАССМОТРЕНИЕ ЖАЛОБ')}\n\n"
        f"<b>Открытых жалоб:</b> {report_count or 0}\n"
        f"<i>Показаны последние {len(reports)} жалоб.</i>\n"
        + "\n".join(report_lines),
        reply_parameters={"message_id": video.message_id},
        disable_notification=True,
    )
    await callback.answer()


def _circle_details(circle: VideoCircle, heading: str) -> str:
    author_name = escape(circle.author.full_name or "Автор") if circle.author else "Автор"
    author_username = (
        f" (@{escape(circle.author.username)})"
        if circle.author and circle.author.username
        else ""
    )
    return (
        f"<b>🎬 {heading}</b>\n"
        f"Кружок: <code>#{circle.id}</code>\n"
        f"Автор: {author_name}{author_username}"
    )


async def _moderate_pending_circle(
    callback: CallbackQuery,
    circle_id_text: str,
    *,
    approve: bool,
) -> None:
    if _parse_admin_callback_int(circle_id_text) is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        author_id = await session.scalar(
            select(VideoCircle.author_id).where(VideoCircle.id == int(circle_id_text))
        )
        author = (
            await lock_author_for_moderation(session, author_id)
            if author_id is not None
            else None
        )
        if author is None:
            await callback.answer("Кружок уже обработан или не найден", show_alert=True)
            return
        circle = await session.scalar(
            select(VideoCircle)
            .where(VideoCircle.id == int(circle_id_text))
            .with_for_update(of=VideoCircle)
            .execution_options(populate_existing=True)
        )
        if (
            not circle
            or circle.author_id != author.id
            or circle.status != "pending"
            or circle.is_moderated
        ):
            await callback.answer("Кружок уже обработан или не найден", show_alert=True)
            return
        circle.status = "approved" if approve else "rejected"
        circle.is_moderated = True
        creator_reward = 0
        inviter_telegram_id = None
        referral_reward = 0
        if approve:
            (
                creator_reward,
                inviter_telegram_id,
                referral_reward,
            ) = await award_circle_approval_rewards(
                session,
                circle,
                author,
            )
            await register_published_circle(
                session,
                circle.id,
                source="community",
            )
        session.add(AdminActionLog(
            admin_telegram_id=callback.from_user.id,
            action="approve" if approve else "reject",
            videocircle_id=circle.id,
        ))
        if not approve:
            await session.execute(
                update(Complaint)
                .where(Complaint.videocircle_id == circle.id, Complaint.status == "open")
                .values(status="actioned")
            )
        await session.commit()
        circle_id = circle.id

    if inviter_telegram_id and referral_reward:
        await _notify_referral_reward(
            callback.bot,
            inviter_telegram_id,
            referral_reward,
        )

    await _notify_author(
        callback,
        author,
        (
            f"✅ Ваш кружок одобрен и опубликован! Вам начислено "
            f"<b>{creator_reward} CC</b> на баланс."
            if creator_reward
            else "✅ Ваш кружок одобрен и опубликован!"
        )
        if approve
        else "❌ Ваш кружок отклонён модератором.",
    )
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Кружок одобрен" if approve else "Кружок отклонён")
    await callback.message.answer(
        f"{'✅ Опубликован' if approve else '❌ Отклонён'} кружок #{circle_id}.",
        reply_markup=_admin_keyboard(),
    )


async def _remove_reported_circle(callback: CallbackQuery, circle_id_text: str) -> None:
    if _parse_admin_callback_int(circle_id_text) is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        author_id = await session.scalar(
            select(VideoCircle.author_id).where(VideoCircle.id == int(circle_id_text))
        )
        author = (
            await lock_author_for_moderation(session, author_id)
            if author_id is not None
            else None
        )
        if author is None:
            await callback.answer("Кружок уже обработан или не найден", show_alert=True)
            return
        circle = await session.scalar(
            select(VideoCircle)
            .where(VideoCircle.id == int(circle_id_text))
            .with_for_update(of=VideoCircle)
            .execution_options(populate_existing=True)
        )
        if (
            not circle
            or circle.author_id != author.id
            or circle.status != "approved"
            or not circle.is_moderated
        ):
            await callback.answer("Кружок уже обработан или не найден", show_alert=True)
            return
        circle.status = "rejected"
        circle.is_moderated = True
        session.add(AdminActionLog(
            admin_telegram_id=callback.from_user.id,
            action="remove_reported",
            videocircle_id=circle.id,
        ))
        await session.execute(
            update(Complaint)
            .where(Complaint.videocircle_id == circle.id, Complaint.status == "open")
            .values(status="actioned")
        )
        await session.commit()
        circle_id = circle.id

    await _notify_author(callback, author, "⚠️ Ваш кружок удалён из ленты после проверки жалоб.")
    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Кружок удалён из ленты")
    await callback.message.answer(
        f"🗑 Кружок #{circle_id} удалён из ленты; жалобы закрыты.",
        reply_markup=_admin_keyboard(),
    )


async def _dismiss_complaints(callback: CallbackQuery, circle_id_text: str) -> None:
    if _parse_admin_callback_int(circle_id_text) is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            update(Complaint)
            .where(
                Complaint.videocircle_id == int(circle_id_text),
                Complaint.status == "open",
            )
            .values(status="dismissed")
        )
        if not result.rowcount:
            await callback.answer("Открытых жалоб уже нет", show_alert=True)
            return
        await session.commit()

    await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer("Жалобы закрыты")
    await callback.message.answer(
        "✅ Жалобы закрыты. Кружок остаётся в ленте.",
        reply_markup=_admin_keyboard(),
    )


async def _notify_author(callback: CallbackQuery, author: User | None, text: str) -> None:
    if not author:
        return
    try:
        await callback.bot.send_message(author.telegram_id, text)
    except TelegramForbiddenError:
        logger.info("Could not notify author %s: bot is blocked", author.telegram_id)


async def _notify_referral_reward(
    bot,
    inviter_telegram_id: int,
    reward: int,
) -> None:
    try:
        await bot.send_message(
            inviter_telegram_id,
            f"🎁 Ваш друг опубликовал первый одобренный кружок. "
            f"Вам начислено <b>{reward} CC</b> за приглашение!",
        )
    except TelegramAPIError:
        logger.warning(
            "Could not notify inviter %s about referral reward",
            inviter_telegram_id,
            exc_info=True,
        )


router.include_router(admin_preview_router)
