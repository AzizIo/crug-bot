import logging
import os
from html import escape
import random
from datetime import datetime, timezone
from types import SimpleNamespace

from aiogram import F, Router, types
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from sqlalchemy import case, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import AsyncSessionLocal
from app.models.rating import Rating
from app.models.content_category import ContentCategory
from app.models.content_engagement import FreeViewGrant
from app.models.transaction import Transaction
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.models.viewrecord import ViewRecord
from app.services.admin_author import get_admin_circle_author_username
from app.services.admin_notifications import notify_admins
from app.services.marketplace import can_purchase_author_contact, is_public_author, profile_is_public
from app.services.content_categories import (
    category_vote_options,
    get_circle_category,
    vote_circle_category,
)
from app.services.economy import (
    charge_feed_view,
    configured_feed_view_cost,
    has_videocircle_access,
    lock_user_balances,
    premium_is_active,
)
from app.utils.ui import FEED_BUTTON_TEXT, format_number
from app.utils.callbacks import parse_bounded_int
from app.utils.telegram_ids import parse_telegram_id_list

logger = logging.getLogger(__name__)
router = Router(name="feed")
FEED_BUTTON_LABELS = {FEED_BUTTON_TEXT, "🎲 Смотреть кружки", "🎬 Смотреть кружки", "👀 Смотреть кружки", "Смотреть кружки"}

POPULAR_BOOST_CHANCE = 0.10
FRESH_BOOST_CHANCE = 0.15
POPULAR_POOL_SIZE = 32
FRESH_POOL_SIZE = 24


def _is_admin_telegram_user(telegram_id: int) -> bool:
    return telegram_id in parse_telegram_id_list(os.getenv("ADMIN_IDS", ""))


async def _admin_circle_author_is_configured(session, circle: VideoCircle, author: User | None) -> bool:
    """Only trusted admin imports (and admin-owned circles) use global attribution."""
    is_admin_circle = bool(
        getattr(circle, "is_anonymous", False)
        or (
            author
            and _is_admin_telegram_user(getattr(author, "telegram_id", None))
        )
    )
    if not is_admin_circle:
        return False
    return bool(await get_admin_circle_author_username(session))

def _profile_link_author_id(
    circle: VideoCircle,
    author: User | None,
    author_profile,
) -> int | None:
    """Return a public profile target, or the anonymous target for imported admin circles."""
    if author is None:
        return None
    if _is_admin_telegram_user(getattr(author, "telegram_id", 0) or 0):
        return author.id if getattr(circle, "is_anonymous", False) else None
    if (
        getattr(circle, "is_anonymous", False)
        or author_profile is None
        or getattr(author_profile, "is_hidden", False)
        or not profile_is_public(author_profile)
        or not is_public_author(author)
    ):
        return None
    return circle.author_id



def feed_keyboard(
    circle_id: int,
    index: int,
    mode: str = "new",
    likes: int = 0,
    dislikes: int = 0,
    rating: int = 0,
    author_id: int | None = None,
    contact_author_id: int | None = None,
    admin_author_contact: bool = False,
) -> types.InlineKeyboardMarkup:
    like_text = f"❤️ {format_number(likes)}" if rating != 1 else f"❤️ {format_number(likes)} · Вы"
    dislike_text = f"👎 {format_number(dislikes)}" if rating != -1 else f"👎 {format_number(dislikes)} · Вы"
    rows = [[
        types.InlineKeyboardButton(text=like_text, callback_data=f"rate:like:{circle_id}:{index}", style=ButtonStyle.SUCCESS),
        types.InlineKeyboardButton(text=dislike_text, callback_data=f"rate:dislike:{circle_id}:{index}", style=ButtonStyle.DANGER),
    ], [
        types.InlineKeyboardButton(text="⚠️ Жалоба", callback_data=f"complain:{circle_id}:{index}", style=ButtonStyle.DANGER),
    ]]
    if author_id:
        rows.append([
            types.InlineKeyboardButton(text="👤 Профиль автора", callback_data=f"profile_author:{author_id}"),
            types.InlineKeyboardButton(text="🏷 Отметить категорию", callback_data=f"circle_tags:{circle_id}"),
        ])
    else:
        rows.append([
            types.InlineKeyboardButton(text="🏷 Отметить категорию", callback_data=f"circle_tags:{circle_id}"),
        ])
    if contact_author_id:
        rows.append([
            types.InlineKeyboardButton(
                text="🔓 Открыть контакт",
                callback_data=f"contact_buy:{contact_author_id}",
            )
        ])
    elif admin_author_contact:
        rows.append([
            types.InlineKeyboardButton(
                text="👤 Узнать автора",
                callback_data=f"admin_contact_buy:{circle_id}",
                style=ButtonStyle.PRIMARY,
            )
        ])
    rows.append([
        types.InlineKeyboardButton(text="Следующий кружок  ▶️", callback_data=f"feed:next:{index}:{mode}", style=ButtonStyle.PRIMARY),
    ])
    rows.append([types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def _feed_exhausted_keyboard(mode: str) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="🔄 Обновить ленту",
            callback_data="feed:refresh:new",
            style=ButtonStyle.PRIMARY,
        )],
        [
            types.InlineKeyboardButton(
                text="👥 Смотреть анкеты",
                callback_data="profile_feed:next",
            ),
            types.InlineKeyboardButton(
                text="🎁 Бонусы",
                callback_data="daily",
            ),
        ],
        [types.InlineKeyboardButton(
            text="🔗 Пригласить друга",
            callback_data="referral",
        )],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _feed_mode_is_valid(mode: str) -> bool:
    return mode == "new"


def _insufficient_balance_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="👤 Профиль и анкета автора", callback_data="profile")],
        [types.InlineKeyboardButton(text="🎁 Заработать CC", callback_data="daily")],
        [types.InlineKeyboardButton(text="⭐ Купить CC", callback_data="coins")],
        [types.InlineKeyboardButton(text="🔗 Пригласить", callback_data="referral")],
        [types.InlineKeyboardButton(text="💎 Premium · безлимит", callback_data="premium")],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _feed_browse_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="🎲 Смотреть кружки", callback_data="feed:new")],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _feed_preview_keyboard(
    circle_id: int,
    index: int,
    mode: str,
    *,
    has_access: bool,
) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="▶️ Открыть кружок",
            callback_data=f"feed:open:{circle_id}",
            style=ButtonStyle.SUCCESS,
        )],
        [types.InlineKeyboardButton(
            text="⚠️ Жалоба",
            callback_data=f"complain:{circle_id}:{index}",
            style=ButtonStyle.DANGER,
        )],
        [
            types.InlineKeyboardButton(
                text="◀️",
                callback_data=f"feed:prev:{index}:{mode}",
                style=ButtonStyle.PRIMARY,
            ),
            types.InlineKeyboardButton(
                text="Следующий ▶️",
                callback_data=f"feed:next:{index}:{mode}",
                style=ButtonStyle.PRIMARY,
            ),
        ],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _escape_like_term(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _record_unique_view(session, user: User, circle: VideoCircle) -> bool:
    result = await session.execute(
        pg_insert(ViewRecord)
        .values(
            user_id=user.id,
            videocircle_id=circle.id,
            source="feed",
        )
        .on_conflict_do_nothing(
            index_elements=[ViewRecord.user_id, ViewRecord.videocircle_id]
        )
        .returning(ViewRecord.id)
    )
    view_id = result.scalar_one_or_none()
    if view_id is None:
        promoted_view = await session.execute(
            update(ViewRecord)
            .where(
                ViewRecord.user_id == user.id,
                ViewRecord.videocircle_id == circle.id,
                ViewRecord.source == "preview",
            )
            .values(source="feed")
            .returning(ViewRecord.id)
        )
        if promoted_view.scalar_one_or_none() is None:
            return False

    await session.execute(
        update(VideoCircle)
        .where(VideoCircle.id == circle.id)
        .values(views=VideoCircle.views + 1)
        .execution_options(synchronize_session=False)
    )
    circle.views += 1
    if user.id == circle.author_id:
        return True

    # Apply XP and level progression in one SQL UPDATE. ORM read/modify/write
    # could lose one of two concurrent unique views by the same author.
    next_xp = User.xp + 1
    await session.execute(
        update(User)
        .where(User.id == circle.author_id)
        .values(
            xp=next_xp,
            level=case(
                (next_xp >= User.level * 100, User.level + 1),
                else_=User.level,
            ),
        )
        .execution_options(synchronize_session=False)
    )
    return True


def _public_feed_circle_filters() -> list:
    """Visibility rules shared by feed cards and their callback actions."""
    return [
        VideoCircle.status == "approved",
        VideoCircle.is_moderated.is_(True),
        ~exists().where(
            User.id == VideoCircle.author_id,
            User.is_blocked.is_(True),
        ),
    ]


async def _get_feed(
    session,
    mode: str,
    user_id: int | None,
    index: int = 0,
    *,
    exclude_ids: list[int] | None = None,
    circle_id: int | None = None,
    is_admin: bool = False,
) -> tuple[VideoCircle | None, int, int]:
    filters = _public_feed_circle_filters()
    if user_id is not None:
        if not is_admin:
            filters.append(VideoCircle.author_id != user_id)
        if circle_id is None:
            filters.append(
                ~exists().where(
                    ViewRecord.user_id == user_id,
                    ViewRecord.videocircle_id == VideoCircle.id,
                )
            )
            filters.append(
                ~exists().where(
                    Transaction.user_id == user_id,
                    Transaction.type == "feed_view",
                    Transaction.description
                    == func.concat("Просмотр кружка #", VideoCircle.id),
                )
            )
    if exclude_ids and circle_id is None:
        filters.append(VideoCircle.id.not_in(exclude_ids))

    if mode != "new":
        return None, 0, 0

    if circle_id is not None:
        circle = await session.scalar(select(VideoCircle).where(*filters, VideoCircle.id == circle_id))
        return circle, 1 if circle else 0, index
    circle = await _random_feed_candidate(session, filters)
    return circle, 1 if circle else 0, index


async def _random_feed_candidate(session, filters: list) -> VideoCircle | None:
    chance = random.random()
    if chance < POPULAR_BOOST_CHANCE:
        candidates = list((await session.scalars(
            select(VideoCircle)
            .where(*filters)
            .order_by(
                VideoCircle.views.desc(),
                VideoCircle.likes.desc(),
                VideoCircle.id.desc(),
            )
            .limit(POPULAR_POOL_SIZE)
        )).all())
        if candidates:
            weights = [
                min(3.0, 1.0 + circle.likes * 0.01 + circle.views * 0.001)
                for circle in candidates
            ]
            return random.choices(candidates, weights=weights, k=1)[0]
    elif chance < POPULAR_BOOST_CHANCE + FRESH_BOOST_CHANCE:
        candidates = list((await session.scalars(
            select(VideoCircle)
            .where(*filters)
            .order_by(VideoCircle.created_at.desc(), VideoCircle.id.desc())
            .limit(FRESH_POOL_SIZE)
        )).all())
        if candidates:
            return random.choice(candidates)

    pivot = random.random()
    candidate = await session.scalar(
        select(VideoCircle)
        .where(*filters, VideoCircle.random_key >= pivot)
        .order_by(VideoCircle.random_key, VideoCircle.id)
        .limit(1)
    )
    if candidate:
        return candidate
    return await session.scalar(
        select(VideoCircle)
        .where(*filters, VideoCircle.random_key < pivot)
        .order_by(VideoCircle.random_key, VideoCircle.id)
        .limit(1)
    )


@router.callback_query(F.data.startswith("feed:free:"))
async def dispatch_free_view_grant(callback: types.CallbackQuery, state: FSMContext):
    """Route notification grants before the generic paid-feed callback handler."""
    await open_free_view_grant(callback, state)


@router.callback_query(F.data.startswith("feed:"))
async def show_feed(callback: types.CallbackQuery, state: FSMContext):
    parts = (callback.data or "").split(":")
    if len(parts) < 2 or parts[0] != "feed":
        await callback.answer("Некорректное действие", show_alert=True)
        return
    action = parts[1]
    if action == "open":
        circle_id = (
            parse_bounded_int(parts[2], minimum=1)
            if len(parts) == 3
            else None
        )
        if circle_id is None:
            await callback.answer("Кружок не найден", show_alert=True)
            return
        await open_feed_circle(callback, state, circle_id)
        return
    navigation_action = None
    reset_session = True
    if action in {"next", "prev"}:
        index = (
            parse_bounded_int(parts[2], minimum=0)
            if len(parts) in {3, 4}
            else None
        )
        if index is None:
            await callback.answer("Некорректная позиция в ленте", show_alert=True)
            return
        requested_mode = parts[3] if len(parts) == 4 else "new"
        mode = requested_mode if _feed_mode_is_valid(requested_mode) else "new"
        navigation_action = action
        reset_session = False
    elif action == "refresh":
        if len(parts) not in {2, 3}:
            await callback.answer("Некорректное действие", show_alert=True)
            return
        requested_mode = parts[2] if len(parts) == 3 else "new"
        mode = requested_mode if _feed_mode_is_valid(requested_mode) else "new"
        index = 0
    elif action == "new" and len(parts) == 2:
        mode = "new"
        index = 0
    else:
        await callback.answer("Некорректное действие", show_alert=True)
        return

    shown = await _render_feed(
        callback.message,
        callback.from_user.id,
        mode,
        index,
        state=state,
        delete_current=True,
        navigation_action=navigation_action,
        reset_session=reset_session,
    )
    if not shown:
        state_after_attempt = await state.get_data()
        if navigation_action and (
            state_after_attempt.get("feed_mode") != mode
            or state_after_attempt.get("feed_cursor") != index
        ):
            text = "Лента обновилась. Нажмите следующий кружок ещё раз."
        elif navigation_action == "prev":
            text = "Вы уже на первом кружке этой ленты."
        elif navigation_action == "next":
            text = "Все доступные кружки в этой ленте просмотрены."
        else:
            text = "Пока нет доступных опубликованных кружков."
        await callback.message.answer(text, reply_markup=_feed_exhausted_keyboard(mode))
        await callback.answer()
        return
    await callback.answer()


@router.message(F.text.in_(FEED_BUTTON_LABELS))
async def show_feed_from_keyboard(message: types.Message, state: FSMContext):
    shown = await _render_feed(
        message,
        message.from_user.id,
        "new",
        0,
        state=state,
        reset_session=True,
    )
    if not shown:
        await message.answer(
            "Пока нет опубликованных кружков. Загляните позже.",
            reply_markup=_feed_exhausted_keyboard("new"),
        )


async def _render_feed(
    message: types.Message,
    telegram_id: int,
    mode: str,
    index: int,
    *,
    state: FSMContext,
    delete_current: bool = False,
    navigation_action: str | None = None,
    reset_session: bool = False,
    requested_circle_id: int | None = None,
) -> bool:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            await message.answer("Сначала откройте /start, чтобы создать профиль и баланс.")
            return True

        await session.execute(
            select(func.pg_advisory_xact_lock(184227, user.id))
        )
        state_data = await state.get_data()
        stored_mode = state_data.get("feed_mode")
        if reset_session or stored_mode != mode:
            sequence: list[int] = []
            cursor = -1
        else:
            raw_sequence = state_data.get("feed_sequence", [])
            sequence = (
                [item for item in raw_sequence if isinstance(item, int) and item > 0]
                if isinstance(raw_sequence, list)
                else []
            )
            stored_cursor = state_data.get("feed_cursor", -1)
            cursor = (
                stored_cursor
                if isinstance(stored_cursor, int) and -1 <= stored_cursor < len(sequence)
                else -1
            )

        reuse_circle_id = requested_circle_id
        is_revisiting = False
        if navigation_action:
            if (
                stored_mode != mode
                or cursor != index
                or navigation_action not in {"next", "prev"}
            ):
                return False
            target_cursor = cursor + (1 if navigation_action == "next" else -1)
            if target_cursor < 0:
                return False
            if target_cursor < len(sequence):
                reuse_circle_id = sequence[target_cursor]
                cursor = target_cursor
                is_revisiting = True
            elif navigation_action == "prev":
                return False

        circle, _, _ = await _get_feed(
            session,
            mode,
            user.id,
            index=cursor + 1,
            exclude_ids=sequence,
            circle_id=reuse_circle_id,
            is_admin=_is_admin_telegram_user(telegram_id),
        )
        if not circle:
            await state.update_data(
                feed_mode=mode,
                feed_sequence=sequence,
                feed_cursor=cursor,
                feed_index=cursor,
            )
            await session.commit()
            return False

        # Keep the scalar ID before rollback: rollback expires ORM instances,
        # and reading circle.id afterwards can trigger async IO outside greenlet_spawn.
        selected_circle_id = circle.id

        await lock_user_balances(session, (user.id, circle.author_id))
        premium_active = premium_is_active(user)
        has_access = await has_videocircle_access(session, user, circle.id)
        charge_label = "💎 Premium" if premium_active else ("✅ Доступ" if has_access else "🪙 Просмотр")
        charge_amount = 0
        rating = 0
        contact_author_id = None
        admin_author_contact = False
        public_author_id = None
        insufficient_balance: int | None = None
        if not has_access:
            try:
                charge_amount, _ = await charge_feed_view(session, user, circle.id)
            except ValueError as error:
                if "Недостаточно" not in str(error):
                    raise
                insufficient_balance = user.balance

        if insufficient_balance is not None:
            await session.rollback()
        else:
            await _record_unique_view(session, user, circle)
            rating = await session.scalar(
                select(Rating.value).where(
                    Rating.user_id == user.id,
                    Rating.videocircle_id == circle.id,
                )
            ) or 0
            from app.models.creator_profile import CreatorProfile

            author_profile = await session.scalar(
                select(CreatorProfile).where(
                    CreatorProfile.user_id == circle.author_id
                )
            )
            author = await session.scalar(
                select(User).where(User.id == circle.author_id)
            )
            public_author_id = _profile_link_author_id(
                circle,
                author,
                author_profile,
            )
            contact_author_id = (
                circle.author_id
                if (
                    not getattr(circle, "is_anonymous", False)
                    and can_purchase_author_contact(author, author_profile)
                )
                else None
            )
            admin_author_contact = await _admin_circle_author_is_configured(
                session, circle, author
            )

        if reuse_circle_id is None or navigation_action is None:
            sequence.append(selected_circle_id)
            cursor = len(sequence) - 1
        if insufficient_balance is None:
            await state.update_data(
                feed_mode=mode,
                feed_sequence=sequence,
                feed_cursor=cursor,
                feed_index=cursor,
                feed_pending_circle_id=None,
                feed_pending_has_access=False,
            )
            await session.commit()

    if insufficient_balance is not None:
        await clear_feed_messages(
            message,
            state,
            delete_current=delete_current,
            preserve_cards=navigation_action is not None,
        )
        await message.answer(
            "<b>😕 Недостаточно CC для просмотра.</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "🎁 <b>Как получить CC</b>\n"
            "Можно получить +6 CC: загрузи кружок и дождись одобрения модерацией.\n"
            "Также доступны ежедневные бонусы и задания.",
            reply_markup=_insufficient_balance_keyboard(),
        )
        return True

    # Keep every previously sent circle in the chat when navigating.
    # Only clean up feed messages when starting a fresh feed, never on next/previous.
    if navigation_action is None:
        await clear_feed_messages(
            message,
            state,
            delete_current=delete_current,
        )

    await _send_circle_card(
        message,
        circle,
        index=cursor,
        total=1,
        mode=mode,
        state=state,
        rating=rating,
        author_id=public_author_id,
        contact_author_id=contact_author_id,
        admin_author_contact=admin_author_contact,
        charge_amount=charge_amount,
        balance_after=user.balance,
        charge_label=charge_label,
        charge_note=(
            "Уже просмотрен в этой ленте."
            if is_revisiting
            else None
        ),
    )
    return True

async def _send_feed_preview(
    message: types.Message,
    circle: VideoCircle,
    *,
    index: int,
    mode: str,
    state: FSMContext,
    has_access: bool,
    balance: int,
    charge_note: str | None = None,
) -> None:
    title = escape(circle.title or f"Кружок #{circle.id}")
    description = escape(circle.description or "Описание не добавлено.")
    async with AsyncSessionLocal() as session:
        category_name, category_votes = await get_circle_category(
            session,
            circle.id,
            legacy_category_id=getattr(circle, "category_id", None),
        )
    category_label = (
        f"{escape(category_name)} · {category_votes} голос."
        if category_name and category_votes
        else escape(category_name or "Категория не выбрана")
    )
    access_message = (
        "Доступ уже открыт."
        if has_access
        else "Просмотр — 1 CC. Premium — безлимит."
    )
    preview_text = (
        f"<b>🎬 {title}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🏷 <b>Категория:</b> {category_label}\n\n"
        f"{description}\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🎟 {access_message}\n"
        f"💰 <b>Баланс:</b> {format_number(balance)} CC"
    )
    if charge_note:
        preview_text += f"\n<i>{escape(charge_note)}</i>"
    preview = await message.answer(
        preview_text,
        reply_markup=_feed_preview_keyboard(
            circle.id,
            index,
            mode,
            has_access=has_access,
        ),
    )
    await state.update_data(
        feed_video_message_id=None,
        feed_details_message_id=preview.message_id,
        feed_index=index,
        feed_mode=mode,
        feed_pending_circle_id=circle.id,
        feed_pending_has_access=has_access,
    )


async def open_feed_circle(
    callback: types.CallbackQuery,
    state: FSMContext,
    circle_id: int,
) -> None:
    data = await state.get_data()
    if data.get("feed_pending_circle_id") != circle_id:
        await callback.answer("Открытие недоступно из этого сообщения", show_alert=True)
        return

    mode = str(data.get("feed_mode", "new"))
    if not _feed_mode_is_valid(mode):
        mode = "new"
    index = data.get("feed_index", 0)
    if not isinstance(index, int):
        index = 0

    charge_amount = 0
    insufficient_balance: tuple[int, int] | None = None
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        circle = await session.scalar(
            select(VideoCircle).where(
                VideoCircle.id == circle_id,
                *_public_feed_circle_filters(),
            )
        )
        if not user or not circle:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return

        await session.execute(select(func.pg_advisory_xact_lock(184227, user.id)))
        await lock_user_balances(session, (user.id, circle.author_id))
        premium_active = premium_is_active(user)
        has_access = await has_videocircle_access(session, user, circle.id)
        charge_label = "💎 Premium" if premium_active else ("✅ Доступ" if has_access else "🪙 Просмотр")
        if not has_access:
            try:
                charge_amount, _ = await charge_feed_view(session, user, circle.id)
            except ValueError as error:
                if "Недостаточно" not in str(error):
                    raise
                insufficient_balance = (configured_feed_view_cost(), user.balance)

        if insufficient_balance is not None:
            await session.rollback()
        else:
            await _record_unique_view(session, user, circle)
            rating = await session.scalar(select(Rating.value).where(
                Rating.user_id == user.id,
                Rating.videocircle_id == circle.id,
            ))
            from app.models.creator_profile import CreatorProfile

            author_profile = await session.scalar(
                select(CreatorProfile).where(CreatorProfile.user_id == circle.author_id)
            )
            author = await session.scalar(select(User).where(User.id == circle.author_id))
            public_author_id = _profile_link_author_id(
                circle,
                author,
                author_profile,
            )
            contact_author_id = (
                circle.author_id
                if (
                    not getattr(circle, "is_anonymous", False)
                    and can_purchase_author_contact(author, author_profile)
                )
                else None
            )
            admin_author_contact = await _admin_circle_author_is_configured(
                session, circle, author
            )
            await session.commit()

    if insufficient_balance is not None:
        required, available = insufficient_balance
        await callback.answer(
            f"Нужно {format_number(required)} CC. Баланс: {format_number(available)} CC.",
            show_alert=True,
        )
        await callback.message.answer(
            "<b>😕 Недостаточно CC для просмотра.</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "🎁 <b>Как получить CC</b>\n"
            "Можно получить +6 CC: загрузи кружок и дождись одобрения модерацией.\n"
            "Также доступны ежедневные бонусы и задания.",
            reply_markup=_insufficient_balance_keyboard(),
        )
        return

    await clear_feed_messages(
        callback.message,
        state,
        delete_current=True,
    )
    await _send_circle_card(
        callback.message,
        circle,
        index=index,
        total=1,
        mode=mode,
        state=state,
        rating=rating or 0,
        author_id=public_author_id,
        contact_author_id=contact_author_id,
        admin_author_contact=admin_author_contact,
        charge_amount=charge_amount,
        balance_after=user.balance,
        charge_label=charge_label,
    )
    await callback.answer(
        "Premium: просмотры без списания CC"
        if premium_active
        else ("Доступ открыт" if charge_amount == 0 else "Кружок открыт")
    )


@router.callback_query(F.data.startswith("purchase:"))
async def reject_legacy_circle_purchase(callback: types.CallbackQuery) -> None:
    await callback.answer(
        "Просмотр — 1 CC. Premium — безлимит.",
        show_alert=True,
    )


async def _send_circle_card(
    message: types.Message,
    circle: VideoCircle,
    *,
    index: int,
    total: int,
    mode: str,
    state: FSMContext,
    rating: int = 0,
    author_id: int | None = None,
    contact_author_id: int | None = None,
    admin_author_contact: bool = False,
    charge_amount: int = 0,
    balance_after: int | None = None,
    charge_label: str = "🪙 Просмотр",
    charge_note: str | None = None,
) -> None:
    try:
        video_note = await message.answer_video_note(
            video_note=circle.file_id,
            protect_content=True,
            reply_markup=feed_keyboard(
                circle.id,
                index,
                mode,
                likes=circle.likes,
                dislikes=circle.dislikes,
                rating=rating,
                author_id=author_id,
                contact_author_id=contact_author_id,
                admin_author_contact=admin_author_contact,
            ),
        )
    except TelegramAPIError:
        # The debit and unique-view record are already committed. Keep that
        # access and offer a retry button instead of charging the viewer again.
        logger.exception(
            "Could not deliver feed circle after access was recorded circle=%s",
            circle.id,
        )
        await _send_feed_preview(
            message,
            circle,
            index=index,
            mode=mode,
            state=state,
            has_access=True,
            balance=balance_after if balance_after is not None else 0,
            charge_note="Доступ уже сохранён. Повторное открытие не спишет CC.",
        )
        return
    details_message_id = None
    if balance_after is not None:
        amount_text = f"−{format_number(charge_amount)} CC" if charge_amount else "без списания CC"
        details_text = (
            f"{charge_label}: <b>{amount_text}</b>\n"
            f"💰 Баланс: <b>{format_number(balance_after)} CC</b>"
        )
        if charge_note:
            details_text += f"\n<i>{escape(charge_note)}</i>"
        details = await message.answer(details_text)
        details_message_id = details.message_id
    await state.update_data(
        feed_video_message_id=video_note.message_id,
        feed_details_message_id=details_message_id,
        feed_index=index,
        feed_mode=mode,
        feed_pending_circle_id=None,
        feed_pending_has_access=False,
    )


async def clear_feed_messages(
    current_message: types.Message,
    state: FSMContext,
    *,
    delete_current: bool,
    preserve_cards: bool = False,
) -> None:
    data = await state.get_data()
    message_ids = {
        value
        for value in (
            None if preserve_cards else data.get("feed_video_message_id"),
            None if preserve_cards else data.get("feed_details_message_id"),
            data.get("feed_prompt_message_id"),
            current_message.message_id if delete_current and not preserve_cards else None,
        )
        if isinstance(value, int)
    }
    for message_id in message_ids:
        try:
            await current_message.bot.delete_message(current_message.chat.id, message_id)
        except TelegramBadRequest:
            pass
    await state.update_data(
        feed_video_message_id=None,
        feed_details_message_id=None,
        feed_prompt_message_id=None,
    )


async def open_free_view_grant(callback: types.CallbackQuery, state: FSMContext) -> None:
    parts = (callback.data or "").split(":")
    grant_id = (
        parse_bounded_int(parts[2], minimum=1)
        if len(parts) == 3 and parts[0] == "feed" and parts[1] == "free"
        else None
    )
    if grant_id is None:
        await callback.answer("Некорректный бесплатный просмотр", show_alert=True)
        return

    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        user_snapshot = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if user_snapshot is None:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return

        # Use the same per-viewer advisory lock and ordered user-row lock used
        # by the normal feed. This avoids reversing viewer/author row lock order.
        await session.execute(
            select(func.pg_advisory_xact_lock(184227, user_snapshot.id))
        )
        grant = await session.scalar(
            select(FreeViewGrant)
            .where(
                FreeViewGrant.id == grant_id,
                FreeViewGrant.user_id == user_snapshot.id,
                FreeViewGrant.sent_at.is_not(None),
                FreeViewGrant.delivery_failed.is_(False),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if grant is None:
            await callback.answer("Бесплатный просмотр не найден", show_alert=True)
            return

        # A previous attempt may have committed the grant before the process
        # crashed or Telegram failed twice. Reopen only the same bound circle.
        # This recovery branch must run before random candidate selection so
        # it also works when the user has no unseen circles left.
        if grant.redeemed_at is not None:
            redeemed_circle = None
            if grant.videocircle_id is not None:
                redeemed_circle = await session.scalar(
                    select(VideoCircle).where(
                        VideoCircle.id == grant.videocircle_id,
                        *_public_feed_circle_filters(),
                    )
                )
            if redeemed_circle is None:
                await callback.answer(
                    "Бесплатный просмотр уже использован, но этот кружок больше недоступен.",
                    show_alert=True,
                )
                return
            circle_preview = SimpleNamespace(
                id=redeemed_circle.id,
                title=redeemed_circle.title,
                description=redeemed_circle.description,
                category_id=redeemed_circle.category_id,
            )
            circle_id = redeemed_circle.id
            balance_after = int(user_snapshot.balance or 0)
            await session.rollback()
            try:
                await _send_feed_preview(
                    callback.message,
                    circle_preview,
                    index=0,
                    mode="new",
                    state=state,
                    has_access=True,
                    balance=balance_after,
                    charge_note="Бесплатный доступ уже закреплён. Повторное открытие не спишет CC.",
                )
                await state.update_data(
                    feed_sequence=[circle_id],
                    feed_cursor=0,
                    feed_index=0,
                    feed_mode="new",
                )
            except TelegramAPIError:
                logger.exception(
                    "Could not restore retry preview for redeemed free view grant=%s circle=%s",
                    grant_id,
                    circle_id,
                )
                await callback.answer(
                    "Бесплатный доступ сохранён. Нажмите эту кнопку ещё раз позже — повторного списания не будет.",
                    show_alert=True,
                )
                return
            await callback.answer("Ваш бесплатный доступ восстановлен. Откройте кружок бесплатно.")
            return

        candidate = (
            await session.execute(
                select(VideoCircle.id, VideoCircle.author_id)
                .where(
                    *_public_feed_circle_filters(),
                    VideoCircle.author_id != user_snapshot.id,
                    ~exists().where(
                        ViewRecord.user_id == user_snapshot.id,
                        ViewRecord.videocircle_id == VideoCircle.id,
                    ),
                    ~exists().where(
                        Transaction.user_id == user_snapshot.id,
                        Transaction.type == "feed_view",
                        Transaction.description
                        == func.concat("Просмотр кружка #", VideoCircle.id),
                    ),
                )
                .order_by(func.random())
                .limit(1)
            )
        ).first()
        if candidate is None:
            await callback.answer(
                "Сейчас нет новых кружков для бесплатного просмотра. Попробуйте позже.",
                show_alert=True,
            )
            return
        candidate_circle_id, candidate_author_id = candidate

        locked_users = await lock_user_balances(
            session,
            (user_snapshot.id, candidate_author_id),
        )
        users_by_id = {locked.id: locked for locked in locked_users}
        user = users_by_id.get(user_snapshot.id)
        author = users_by_id.get(candidate_author_id)
        if user is None or author is None or user.is_blocked:
            await callback.answer("Пользователь не найден", show_alert=True)
            return

        # Revalidate and lock only the circle's base row after ordered user locks.
        locked_circle_id = await session.scalar(
            select(VideoCircle.id)
            .where(
                VideoCircle.id == candidate_circle_id,
                VideoCircle.author_id == author.id,
                *_public_feed_circle_filters(),
                VideoCircle.author_id != user.id,
                ~exists().where(
                    ViewRecord.user_id == user.id,
                    ViewRecord.videocircle_id == VideoCircle.id,
                ),
                ~exists().where(
                    Transaction.user_id == user.id,
                    Transaction.type == "feed_view",
                    Transaction.description
                    == func.concat("Просмотр кружка #", VideoCircle.id),
                ),
            )
            .with_for_update()
        )
        if locked_circle_id is None:
            await callback.answer(
                "Кружок уже недоступен. Нажмите ещё раз, чтобы выбрать другой.",
                show_alert=True,
            )
            return
        circle = await session.get(VideoCircle, locked_circle_id)
        if circle is None:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return

        if not await _record_unique_view(session, user, circle):
            await session.rollback()
            await callback.answer(
                "Этот кружок уже был просмотрен. Нажмите ещё раз, чтобы выбрать другой.",
                show_alert=True,
            )
            return

        grant.videocircle_id = circle.id
        grant.redeemed_at = now
        rating = await session.scalar(
            select(Rating.value).where(
                Rating.user_id == user.id,
                Rating.videocircle_id == circle.id,
            )
        ) or 0
        from app.models.creator_profile import CreatorProfile

        author_profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == circle.author_id)
        )
        public_author_id = _profile_link_author_id(
            circle,
            author,
            author_profile,
        )
        contact_author_id = (
            circle.author_id
            if (
                not getattr(circle, "is_anonymous", False)
                and can_purchase_author_contact(author, author_profile)
            )
            else None
        )
        admin_author_contact = await _admin_circle_author_is_configured(
            session, circle, author
        )
        circle_id = circle.id
        circle_file_id = circle.file_id
        circle_preview = SimpleNamespace(
            id=circle.id,
            title=circle.title,
            description=circle.description,
            category_id=circle.category_id,
        )
        markup = feed_keyboard(
            circle_id,
            0,
            "new",
            likes=circle.likes,
            dislikes=circle.dislikes,
            rating=rating,
            author_id=public_author_id,
            contact_author_id=contact_author_id,
            admin_author_contact=admin_author_contact,
        )
        balance_after = user.balance
        # Consume this grant and record the unique feed view before Telegram send.
        # A retry cannot select a second random circle if the process is interrupted.
        await session.commit()

    try:
        video_message = await callback.message.answer_video_note(
            video_note=circle_file_id,
            protect_content=True,
            reply_markup=markup,
        )
    except TelegramAPIError:
        logger.exception(
            "Could not deliver redeemed free view grant=%s circle=%s",
            grant_id,
            circle_id,
        )
        # The free grant and unique view are already committed. The retry
        # preview reuses that access and never calls the paid charging path.
        try:
            await _send_feed_preview(
                callback.message,
                circle_preview,
                index=0,
                mode="new",
                state=state,
                has_access=True,
                balance=balance_after,
                charge_note="Бесплатный доступ уже закреплён. Повторное открытие не спишет CC.",
            )
            await state.update_data(
                feed_sequence=[circle_id],
                feed_cursor=0,
                feed_index=0,
                feed_mode="new",
            )
        except TelegramAPIError:
            logger.exception(
                "Could not send retry preview for redeemed free view grant=%s circle=%s",
                grant_id,
                circle_id,
            )
            await callback.answer(
                "Бесплатный доступ закреплён, но Telegram пока не доставляет сообщения. Повторите позже.",
                show_alert=True,
            )
            return
        await callback.answer(
            "Видео не доставлено. Откройте кружок с экрана повтора — бесплатно."
        )
        return

    details = await callback.message.answer(
        "🎁 <b>Бесплатный просмотр использован</b>\n"
        f"💰 Баланс: <b>{format_number(balance_after)} CC</b>"
    )
    await state.update_data(
        feed_video_message_id=video_message.message_id,
        feed_details_message_id=details.message_id,
        feed_prompt_message_id=None,
        feed_index=0,
        feed_mode="new",
        feed_sequence=[circle_id],
        feed_cursor=0,
        feed_pending_circle_id=None,
        feed_pending_has_access=False,
    )
    await callback.answer("Один кружок открыт бесплатно")


@router.callback_query(F.data.startswith("rate:"))
async def rate(callback: types.CallbackQuery, state: FSMContext):
    parts = (callback.data or "").split(":")
    if (
        len(parts) != 4
        or parts[1] not in {"like", "dislike"}
        or not parts[2].isascii()
        or not parts[2].isdecimal()
        or not parts[3].isascii()
        or not parts[3].isdecimal()
    ):
        await callback.answer("Некорректная оценка", show_alert=True)
        return
    circle_id = int(parts[2])
    if not 0 < circle_id <= 2_147_483_647:
        await callback.answer("Кружок не найден", show_alert=True)
        return
    new_value = 1 if parts[1] == "like" else -1

    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        # Serialize rating changes per circle so concurrent likes/dislikes
        # cannot overwrite counters or race the unique user/circle constraint.
        # Lock only the base row. Selecting the ORM entity directly can
        # eager-join nullable relationships and PostgreSQL rejects FOR UPDATE
        # against the nullable side of an outer join.
        locked_circle_id = await session.scalar(
            select(VideoCircle.id)
            .where(VideoCircle.id == circle_id, *_public_feed_circle_filters())
            .with_for_update()
        )
        circle = (
            await session.get(VideoCircle, locked_circle_id)
            if locked_circle_id is not None
            else None
        )
        if not user or not circle:
            await callback.answer("Не удалось сохранить оценку", show_alert=True)
            return

        rating = await session.scalar(
            select(Rating).where(
                Rating.user_id == user.id,
                Rating.videocircle_id == circle.id,
            )
        )
        if rating:
            if rating.value == new_value:
                await callback.answer("Вы уже поставили эту оценку")
                return
            old = rating.value
            rating.value = new_value
            circle.likes = max(
                0,
                circle.likes
                - (1 if old == 1 else 0)
                + (1 if new_value == 1 else 0),
            )
            circle.dislikes = max(
                0,
                circle.dislikes
                - (1 if old == -1 else 0)
                + (1 if new_value == -1 else 0),
            )
        else:
            session.add(
                Rating(
                    user_id=user.id,
                    videocircle_id=circle.id,
                    value=new_value,
                )
            )
            if new_value == 1:
                circle.likes += 1
            else:
                circle.dislikes += 1
        await session.commit()

    await _refresh_card_keyboard(callback, state, circle, rating=new_value)


async def _refresh_card_keyboard(
    callback: types.CallbackQuery,
    state: FSMContext,
    circle: VideoCircle,
    *,
    rating: int = 0,
) -> None:
    data = await state.get_data()
    async with AsyncSessionLocal() as session:
        author = await session.scalar(
            select(User).where(User.id == circle.author_id)
        )
        from app.models.creator_profile import CreatorProfile
        author_profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == circle.author_id)
        )
        admin_author_contact = await _admin_circle_author_is_configured(
            session, circle, author
        )
    public_author_id = _profile_link_author_id(
        circle,
        author,
        author_profile,
    )
    contact_author_id = (
        circle.author_id
        if (
            not getattr(circle, "is_anonymous", False)
            and can_purchase_author_contact(author, author_profile)
        )
        else None
    )
    await callback.message.edit_reply_markup(
        reply_markup=feed_keyboard(
            circle.id,
            int(data.get("feed_index", 0)),
            str(data.get("feed_mode", "new")),
            likes=circle.likes,
            dislikes=circle.dislikes,
            rating=rating,
            author_id=public_author_id,
            contact_author_id=contact_author_id,
            admin_author_contact=admin_author_contact,
        )
    )


@router.callback_query(F.data.startswith("circle_tags:"))
async def circle_tags(callback: types.CallbackQuery):
    parts = (callback.data or "").split(":")
    circle_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 2 and parts[0] == "circle_tags"
        else None
    )
    if circle_id is None:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            categories, current_category_id, _ = await category_vote_options(
                session,
                user_id=user.id,
                circle_id=circle_id,
            )
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        category_name, votes = await get_circle_category(
            session,
            circle_id,
            legacy_category_id=(
                await session.scalar(
                    select(VideoCircle.category_id).where(VideoCircle.id == circle_id)
                )
            ),
        )
    if not categories:
        await callback.answer("Активных категорий пока нет", show_alert=True)
        return

    rows = []
    for category in categories:
        selected = category.id == current_category_id
        label = f"{'✅ ' if selected else ''}{category.emoji} {category.name}".strip()
        rows.append([types.InlineKeyboardButton(
            text=label[:64],
            callback_data=f"circle_cat_vote:{circle_id}:{category.id}",
        )])
    rows.append([types.InlineKeyboardButton(
        text="✖️ Закрыть",
        callback_data="circle_category:close",
    )])
    current = (
        f"Сейчас чаще всего отмечают: <b>{escape(category_name)}</b> "
        f"({votes} голосов).\n\n"
        if category_name
        else "Категория пока не выбрана зрителями.\n\n"
    )
    await callback.message.answer(
        "🏷 <b>Отметить категорию кружка</b>\n"
        f"{current}"
        "Выберите наиболее подходящую категорию. Голос можно изменить после просмотра.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("circle_cat_vote:"))
async def submit_circle_category_vote(callback: types.CallbackQuery):
    parts = (callback.data or "").split(":")
    circle_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 3 and parts[0] == "circle_cat_vote"
        else None
    )
    category_id = (
        parse_bounded_int(parts[2], minimum=1)
        if len(parts) == 3 and parts[0] == "circle_cat_vote"
        else None
    )
    if circle_id is None or category_id is None:
        await callback.answer("Некорректная категория", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            await vote_circle_category(
                session,
                user_id=user.id,
                circle_id=circle_id,
                category_id=category_id,
            )
            category = await session.scalar(
                select(ContentCategory).where(ContentCategory.id == category_id)
            )
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    label = f"{category.emoji} {category.name}".strip()
    await callback.answer(f"Спасибо! Вы отметили: {label}")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass


@router.callback_query(F.data == "circle_category:close")
async def close_circle_category_vote(callback: types.CallbackQuery):
    await callback.message.delete()
    await callback.answer()


@router.callback_query(F.data.startswith("complain:"))
async def complain(callback: types.CallbackQuery):
    parts = (callback.data or "").split(":")
    circle_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 3 and parts[0] == "complain"
        and parse_bounded_int(parts[2], minimum=0) is not None
        else None
    )
    if circle_id is None:
        await callback.answer("Кружок не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        visible_circle_id = await session.scalar(
            select(VideoCircle.id).where(
                VideoCircle.id == circle_id,
                *_public_feed_circle_filters(),
            )
        )
    if visible_circle_id is None:
        await callback.answer("Кружок больше недоступен", show_alert=True)
        return
    await callback.message.answer(
        "Почему вы хотите пожаловаться на этот кружок?",
        reply_markup=_complaint_reason_keyboard(circle_id),
        reply_parameters=types.ReplyParameters(message_id=callback.message.message_id),
    )
    await callback.answer()


def _complaint_reason_keyboard(circle_id: int) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(text="Спам", callback_data=f"complain_reason:{circle_id}:spam"),
            types.InlineKeyboardButton(text="Неприемлемый контент", callback_data=f"complain_reason:{circle_id}:content"),
        ],
        [
            types.InlineKeyboardButton(text="Нарушение прав", callback_data=f"complain_reason:{circle_id}:rights"),
            types.InlineKeyboardButton(text="Другое", callback_data=f"complain_reason:{circle_id}:other"),
        ],
        [types.InlineKeyboardButton(text="Отмена", callback_data="complain_cancel")],
    ])


@router.callback_query(F.data == "complain_cancel")
async def cancel_complaint(callback: types.CallbackQuery):
    await callback.message.delete()
    await callback.answer("Жалоба отменена")


@router.callback_query(F.data.startswith("complain_reason:"))
async def submit_complaint(callback: types.CallbackQuery):
    from sqlalchemy import func

    from app.models.complaint import Complaint
    parts = (callback.data or "").split(":")
    reasons = {
        "spam": "Спам",
        "content": "Неприемлемый контент",
        "rights": "Нарушение прав",
        "other": "Другое",
    }
    circle_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 3 and parts[0] == "complain_reason"
        else None
    )
    reason = parts[2] if len(parts) == 3 else ""
    if circle_id is None or reason not in reasons:
        await callback.answer("Некорректная жалоба", show_alert=True)
        return

    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        circle = await session.scalar(
            select(VideoCircle).where(
                VideoCircle.id == circle_id,
                *_public_feed_circle_filters(),
            )
        )
        if not user or not circle:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return
        if circle.author_id == user.id:
            await callback.answer("Нельзя пожаловаться на свой кружок", show_alert=True)
            return

        # Insert/reopen a complaint atomically. Concurrent repeated clicks must
        # not race the unique (user_id, videocircle_id) constraint.
        complaint_result = await session.execute(
            pg_insert(Complaint)
            .values(
                user_id=user.id,
                videocircle_id=circle.id,
                reason=reasons[reason],
                status="open",
                created_at=func.now(),
            )
            .on_conflict_do_update(
                constraint="uq_complaints_user_circle",
                set_={
                    "reason": reasons[reason],
                    "status": "open",
                    "created_at": func.now(),
                },
                where=Complaint.status != "open",
            )
            .returning(Complaint.id)
        )
        complaint_id = complaint_result.scalar_one_or_none()
        if complaint_id is None:
            await callback.answer("Ваша жалоба уже отправлена", show_alert=True)
            return
        circle_title = circle.title or f"Кружок #{circle.id}"
        reporter_name = user.full_name or f"User {user.id}"
        await session.commit()

    await notify_admins(
        callback.bot,
        "<b>⚠️ Новая жалоба на кружок</b>\n"
        f"Жалоба #{complaint_id} · кружок #{circle_id}\n"
        f"Название: <b>{escape(circle_title)}</b>\n"
        f"Отправитель: {escape(reporter_name)}\n"
        f"Причина: {escape(reasons[reason])}",
        button_text="⚠️ Открыть жалобы на кружки",
        callback_data="admin:complaints",
    )
    await callback.message.edit_text("✅ Жалоба отправлена администраторам на рассмотрение.")
    await callback.answer("Жалоба отправлена", show_alert=True)
