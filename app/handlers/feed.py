from html import escape
import os
import random
from uuid import uuid4

from aiogram import F, Router, types
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import AsyncSessionLocal
from app.handlers.publish import CONTENT_CATEGORIES
from app.models.favorite import Favorite
from app.models.rating import Rating
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.models.viewrecord import ViewRecord
from app.services.economy import charge_feed_view, configured_feed_view_cost
from app.utils.ui import format_number

router = Router(name="feed")

POPULAR_BOOST_CHANCE = 0.10
FRESH_BOOST_CHANCE = 0.15
POPULAR_POOL_SIZE = 32
FRESH_POOL_SIZE = 24


def _is_admin_telegram_user(telegram_id: int) -> bool:
    raw = os.getenv("ADMIN_IDS", "")
    admin_ids = {
        int(item.strip())
        for item in raw.split(",")
        if item.strip().isdigit()
    }
    return telegram_id in admin_ids


class FeedSearch(StatesGroup):
    waiting_for_query = State()


def feed_keyboard(
    circle_id: int,
    index: int,
    favorite: bool = False,
    mode: str = "new",
    likes: int = 0,
    dislikes: int = 0,
    rating: int = 0,
) -> types.InlineKeyboardMarkup:
    heart = "❤️ В избранном" if favorite else "❤️ Избранное"
    like_text = f"❤️ {format_number(likes)}" if rating != 1 else f"❤️ {format_number(likes)} · Вы"
    dislike_text = f"👎 {format_number(dislikes)}" if rating != -1 else f"👎 {format_number(dislikes)} · Вы"
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(
                text=like_text,
                callback_data=f"rate:like:{circle_id}:{index}",
                style=ButtonStyle.SUCCESS,
            ),
            types.InlineKeyboardButton(
                text=dislike_text,
                callback_data=f"rate:dislike:{circle_id}:{index}",
                style=ButtonStyle.DANGER,
            ),
        ],
        [
            types.InlineKeyboardButton(text=heart, callback_data=f"favorite:{circle_id}:{index}"),
            types.InlineKeyboardButton(
                text="⚠️  Жалоба",
                callback_data=f"complain:{circle_id}:{index}",
                style=ButtonStyle.DANGER,
            ),
        ],
        [
            types.InlineKeyboardButton(text="🆕 Новые", callback_data="feed:new"),
            types.InlineKeyboardButton(text="🔥 Популярные", callback_data="feed:popular"),
        ],
        [
            types.InlineKeyboardButton(
                text="◀️",
                callback_data=f"feed:prev:{index}:{mode}",
                style=ButtonStyle.PRIMARY,
            ),
            types.InlineKeyboardButton(
                text="Следующий  ▶️",
                callback_data=f"feed:next:{index}:{mode}",
                style=ButtonStyle.PRIMARY,
            ),
        ],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _feed_exhausted_keyboard(mode: str) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="🔄 Обновить ленту",
            callback_data=f"feed:refresh:{mode}",
            style=ButtonStyle.PRIMARY,
        )],
        [
            types.InlineKeyboardButton(text="🆕 Новые", callback_data="feed:new"),
            types.InlineKeyboardButton(text="🔥 Популярные", callback_data="feed:popular"),
        ],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _feed_mode_is_valid(mode: str) -> bool:
    if mode in {"new", "popular", "favorites", "search"}:
        return True
    prefix = "category_"
    return mode.startswith(prefix) and mode[len(prefix) :] in CONTENT_CATEGORIES


def _insufficient_balance_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="💰 Купить Circles Coin", callback_data="coins")],
        [types.InlineKeyboardButton(text="🎁 Ежедневный бонус", callback_data="daily")],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _feed_browse_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(text="🆕 Новые", callback_data="feed:new"),
            types.InlineKeyboardButton(text="🔥 Популярные", callback_data="feed:popular"),
        ],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


def _paid_preview_keyboard(circle_id: int, index: int, mode: str) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="🪙 Купить за Circles Coin",
            callback_data=f"purchase:{circle_id}",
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


def _feed_category_keyboard() -> types.InlineKeyboardMarkup:
    items = list(CONTENT_CATEGORIES.items())
    rows = [
        [
            types.InlineKeyboardButton(
                text=items[index][1],
                callback_data=f"feed:category:{items[index][0]}",
            )
            for index in range(offset, min(offset + 2, len(items)))
        ]
        for offset in range(0, len(items), 2)
    ]
    rows.append([types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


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
    if result.scalar_one_or_none() is None:
        return False

    await session.execute(
        update(VideoCircle)
        .where(VideoCircle.id == circle.id)
        .values(
            views=VideoCircle.views + 1,
            earnings=VideoCircle.earnings + (0 if user.id == circle.author_id else 1),
        )
        .execution_options(synchronize_session=False)
    )
    circle.views += 1
    if user.id == circle.author_id:
        return True

    author = await session.scalar(select(User).where(User.id == circle.author_id))
    if author:
        from app.services.economy import change_balance

        await change_balance(
            session,
            author,
            1,
            "view_reward",
            f"Награда за уникальный просмотр кружка #{circle.id}",
            idempotency_key=f"view:{circle.id}:{user.id}",
        )
        author.xp += 1
        if author.xp >= author.level * 100:
            author.level += 1
    return True


async def _get_feed(
    session,
    mode: str,
    user_id: int | None = None,
    index: int = 0,
    search_query: str | None = None,
    *,
    exclude_ids: list[int] | None = None,
    allow_seen: bool = False,
    circle_id: int | None = None,
    is_admin: bool = False,
) -> tuple[VideoCircle | None, int, int]:
    filters = [
        VideoCircle.status == "approved",
        VideoCircle.is_moderated.is_(True),
        ~exists().where(
            User.id == VideoCircle.author_id,
            User.is_blocked.is_(True),
        ),
    ]
    if user_id is not None:
        if not is_admin:
            filters.append(VideoCircle.author_id != user_id)
        if not allow_seen and circle_id is None:
            filters.append(
                ~exists().where(
                    ViewRecord.user_id == user_id,
                    ViewRecord.videocircle_id == VideoCircle.id,
                )
            )
    if exclude_ids and circle_id is None:
        filters.append(VideoCircle.id.not_in(exclude_ids))

    if mode.startswith("category_"):
        slug = mode.removeprefix("category_")
        category = CONTENT_CATEGORIES.get(slug)
        if category is None:
            return None, 0, 0
        filters.append(VideoCircle.category == category)
    if mode == "search":
        term = _escape_like_term((search_query or "").strip())
        if not term:
            return None, 0, 0
        pattern = f"%{term}%"
        filters.append(or_(
            VideoCircle.title.ilike(pattern, escape="\\"),
            VideoCircle.description.ilike(pattern, escape="\\"),
        ))

    if mode == "favorites":
        if user_id is None:
            return None, 0, 0
        query = (
            select(VideoCircle)
            .join(Favorite, Favorite.videocircle_id == VideoCircle.id)
            .where(*filters, Favorite.user_id == user_id)
            .order_by(Favorite.created_at.desc(), Favorite.id.desc())
        )
        if circle_id is not None:
            query = query.where(VideoCircle.id == circle_id)
    else:
        if circle_id is not None:
            query = select(VideoCircle).where(*filters, VideoCircle.id == circle_id)
        elif mode == "popular":
            ordering = (
                VideoCircle.views.desc(),
                VideoCircle.likes.desc(),
                VideoCircle.id.desc(),
            )
        elif mode == "new":
            circle = await _random_feed_candidate(session, filters)
            return circle, 1 if circle else 0, index
        else:
            ordering = (VideoCircle.created_at.desc(), VideoCircle.id.desc())
        if circle_id is None:
            query = select(VideoCircle).where(*filters).order_by(*ordering)

    circle = await session.scalar(query.limit(1))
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


@router.callback_query(F.data.startswith("feed:"))
async def show_feed(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    action = parts[1] if len(parts) > 1 else "new"
    navigation_action = None
    reset_session = True
    allow_seen = action in {"new", "popular", "refresh"}
    if action in {"next", "prev"}:
        index = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        requested_mode = parts[3] if len(parts) > 3 else "new"
        mode = requested_mode if _feed_mode_is_valid(requested_mode) else "new"
        navigation_action = action
        reset_session = False
    elif action == "categories":
        picker = await callback.message.answer(
            "📂 <b>Выберите категорию</b>",
            reply_markup=_feed_category_keyboard(),
        )
        await state.update_data(feed_prompt_message_id=picker.message_id)
        await callback.answer()
        return
    elif action == "category" and len(parts) > 2 and parts[2] in CONTENT_CATEGORIES:
        mode = f"category_{parts[2]}"
        index = 0
    elif action == "refresh":
        requested_mode = parts[2] if len(parts) > 2 else "new"
        mode = requested_mode if _feed_mode_is_valid(requested_mode) else "new"
        index = 0
        allow_seen = True
    elif action == "search":
        await state.set_state(FeedSearch.waiting_for_query)
        await state.update_data(search_query=None)
        prompt = await callback.message.answer(
            "🔎 Отправьте название или описание для поиска.",
            reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
                [types.InlineKeyboardButton(text="Отмена", callback_data="feed:new")]
            ]),
        )
        await state.update_data(feed_prompt_message_id=prompt.message_id)
        await callback.answer()
        return
    else:
        mode = action if action in {"new", "popular"} else "new"
        index = 0
    if (
        mode != "search"
        and await state.get_state() == FeedSearch.waiting_for_query.state
    ):
        await state.set_state(None)
        await state.update_data(search_query=None)

    shown = await _render_feed(
        callback.message,
        callback.from_user.id,
        mode,
        index,
        state=state,
        delete_current=True,
        navigation_action=navigation_action,
        reset_session=reset_session,
        allow_seen=allow_seen,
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


@router.message(FeedSearch.waiting_for_query, F.text)
async def search_feed(message: types.Message, state: FSMContext):
    query = (message.text or "").strip()
    if not query:
        await message.answer("Введите название или описание для поиска.")
        return
    if len(query) > 128:
        await message.answer("Поисковый запрос должен быть не длиннее 128 символов.")
        return

    await state.update_data(search_query=query)
    await state.set_state(None)
    shown = await _render_feed(
        message,
        message.from_user.id,
        "search",
        0,
        state=state,
        delete_current=True,
        reset_session=True,
    )
    if not shown:
        await clear_feed_messages(message, state, delete_current=True)
        await message.answer(
            "По этому запросу опубликованных кружков не найдено.",
            reply_markup=_feed_browse_keyboard(),
        )


@router.message(F.text.in_({"👀 Смотреть кружки", "Смотреть кружки"}))
async def show_feed_from_keyboard(message: types.Message, state: FSMContext):
    if await state.get_state() == FeedSearch.waiting_for_query.state:
        await state.set_state(None)
        await state.update_data(search_query=None)
    shown = await _render_feed(
        message,
        message.from_user.id,
        "new",
        0,
        state=state,
        reset_session=True,
        allow_seen=True,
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
    allow_seen: bool = False,
    requested_circle_id: int | None = None,
) -> bool:
    paywalled = False
    insufficient_balance: tuple[int, int] | None = None
    charge_amount = 0
    balance_after: int | None = None
    charge_note: str | None = None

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
            session_allows_seen = allow_seen
            feed_session_id = uuid4().hex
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
            session_allows_seen = bool(state_data.get("feed_allow_seen"))
            feed_session_id = state_data.get("feed_session_id")
            if not isinstance(feed_session_id, str) or not feed_session_id:
                feed_session_id = uuid4().hex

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

        circle, total, index = await _get_feed(
            session,
            mode,
            user.id,
            index=cursor + 1,
            search_query=state_data.get("search_query"),
            exclude_ids=sequence,
            allow_seen=False,
            circle_id=reuse_circle_id,
            is_admin=_is_admin_telegram_user(telegram_id),
        )
        if not circle and session_allows_seen and reuse_circle_id is None:
            circle, total, index = await _get_feed(
                session,
                mode,
                user.id,
                index=cursor + 1,
                search_query=state_data.get("search_query"),
                exclude_ids=sequence,
                allow_seen=True,
                circle_id=reuse_circle_id,
                is_admin=_is_admin_telegram_user(telegram_id),
            )
            if circle:
                session_allows_seen = True
        if not circle:
            await state.update_data(
                feed_mode=mode,
                feed_sequence=sequence,
                feed_cursor=cursor,
                feed_index=cursor,
                feed_allow_seen=session_allows_seen,
                feed_session_id=feed_session_id,
            )
            await session.commit()
            return False

        if circle.is_paid:
            from app.services.economy import has_videocircle_access

            paywalled = not await has_videocircle_access(session, user, circle.id)

        if not is_revisiting:
            try:
                charge_amount, balance_after = await charge_feed_view(
                    session,
                    user,
                    circle.id,
                    feed_session_id,
                )
            except ValueError as error:
                if "Недостаточно" not in str(error):
                    raise
                insufficient_balance = (configured_feed_view_cost(), user.balance)
                await session.commit()

        if insufficient_balance is None:
            favorite = await session.scalar(select(Favorite).where(
                Favorite.user_id == user.id,
                Favorite.videocircle_id == circle.id,
            ))
            user_rating = await session.scalar(
                select(Rating.value).where(
                    Rating.user_id == user.id,
                    Rating.videocircle_id == circle.id,
                )
            )
            if is_revisiting:
                balance_after = user.balance
                charge_note = "Этот кружок уже был открыт в текущей ленте — повторного списания нет."
            if not paywalled:
                await _record_unique_view(session, user, circle)

            if reuse_circle_id is None or navigation_action is None:
                sequence.append(circle.id)
                cursor = len(sequence) - 1
            await state.update_data(
                feed_mode=mode,
                feed_sequence=sequence,
                feed_cursor=cursor,
                feed_index=cursor,
                feed_allow_seen=session_allows_seen,
                feed_session_id=feed_session_id,
            )
            await session.commit()

    if insufficient_balance is not None:
        required, available = insufficient_balance
        await message.answer(
            "🪙 <b>Недостаточно Circles Coin</b>\n\n"
            f"Для просмотра нужно: <b>{format_number(required)} CC</b>\n"
            f"На балансе: <b>{format_number(available)} CC</b>\n\n"
            "Пополните баланс или заберите ежедневный бонус — видео пока не открыто.",
            reply_markup=_insufficient_balance_keyboard(),
        )
        return True

    await clear_feed_messages(
        message,
        state,
        delete_current=delete_current,
        preserve_cards=navigation_action is not None,
    )

    if paywalled:
        await _send_paid_preview(
            message,
            circle,
            index=cursor,
            mode=mode,
            state=state,
            balance=balance_after if balance_after is not None else user.balance,
            charge_amount=charge_amount,
            charge_note=charge_note,
        )
    else:
        await _send_circle_card(
            message,
            circle,
            index=cursor,
            total=total,
            favorite=bool(favorite),
            mode=mode,
            state=state,
            rating=user_rating or 0,
            charge_amount=charge_amount,
            balance_after=balance_after if balance_after is not None else user.balance,
            charge_note=charge_note,
        )
    return True

async def _send_paid_preview(
    message: types.Message,
    circle: VideoCircle,
    *,
    index: int,
    mode: str,
    state: FSMContext,
    balance: int = 0,
    charge_amount: int = 0,
    charge_note: str | None = None,
) -> None:
    title = escape(circle.title or f"Кружок #{circle.id}")
    description = escape(circle.description or "Описание не добавлено.")
    if circle.price > 0:
        price_text = f"<b>{format_number(circle.price)} Circles Coin</b>"
        keyboard = _paid_preview_keyboard(circle.id, index, mode)
    else:
        price_text = "<b>Цена сейчас недоступна</b>"
        keyboard = types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(
                text="⚠️ Жалоба",
                callback_data=f"complain:{circle.id}:{index}",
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
    remaining_line = (
        f"💰 Осталось после просмотра: <b>{format_number(balance)} CC</b>"
    )
    charge_line = f"🪙 Списано за просмотр: <b>−{format_number(charge_amount)} CC</b>"
    preview_text = (
        f"🔒 <b>{title}</b>\n\n{description}\n\nЦена покупки: {price_text}\n"
        f"{charge_line}\n{remaining_line}"
    )
    if charge_note:
        preview_text += f"\n<i>{escape(charge_note)}</i>"
    preview = await message.answer(preview_text, reply_markup=keyboard)
    await state.update_data(
        feed_video_message_id=None,
        feed_details_message_id=preview.message_id,
        feed_index=index,
        feed_mode=mode,
        feed_paywall_circle_id=circle.id,
    )


@router.callback_query(F.data.startswith("purchase:"))
async def purchase_circle(callback: types.CallbackQuery, state: FSMContext):
    circle_text = callback.data.split(":", 1)[1]
    if not circle_text.isdigit() or int(circle_text) <= 0:
        await callback.answer("Некорректный кружок", show_alert=True)
        return
    circle_id = int(circle_text)
    data = await state.get_data()
    if data.get("feed_paywall_circle_id") != circle_id:
        await callback.answer("Покупка недоступна из этого сообщения", show_alert=True)
        return

    mode = str(data.get("feed_mode", "new"))
    if not _feed_mode_is_valid(mode):
        mode = "new"
    index = data.get("feed_index", 0)
    if not isinstance(index, int):
        index = 0

    from app.services.economy import has_videocircle_access, purchase_videocircle

    purchase_amount = 0

    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        circle = await session.scalar(select(VideoCircle).where(
            VideoCircle.id == circle_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        ))
        if not user or not circle:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return

        has_access = await has_videocircle_access(session, user, circle.id)
        if not has_access:
            if not circle.is_paid or circle.price <= 0:
                await callback.answer("Покупка этого кружка недоступна", show_alert=True)
                return
            try:
                _purchase, created = await purchase_videocircle(session, user, circle.id)
                has_access = True
                if created:
                    purchase_amount = circle.price
            except ValueError as error:
                # Another request may have completed the purchase after this
                # callback's initial access check.
                has_access = await has_videocircle_access(session, user, circle.id)
                if not has_access:
                    await session.rollback()
                    await callback.answer(str(error), show_alert=True)
                    return

        favorite = await session.scalar(select(Favorite).where(
            Favorite.user_id == user.id,
            Favorite.videocircle_id == circle.id,
        ))
        rating = await session.scalar(select(Rating.value).where(
            Rating.user_id == user.id,
            Rating.videocircle_id == circle.id,
        ))
        await session.commit()

    await clear_feed_messages(
        callback.message,
        state,
        delete_current=True,
        preserve_cards=True,
    )
    await _send_circle_card(
        callback.message,
        circle,
        index=index,
        total=1,
        favorite=bool(favorite),
        mode=mode,
        state=state,
        rating=rating or 0,
        charge_amount=purchase_amount,
        balance_after=user.balance,
        charge_label="Списано за покупку",
    )
    await callback.answer("Доступ открыт")


async def _send_circle_card(
    message: types.Message,
    circle: VideoCircle,
    *,
    index: int,
    total: int,
    favorite: bool,
    mode: str,
    state: FSMContext,
    rating: int = 0,
    charge_amount: int = 0,
    balance_after: int | None = None,
    charge_label: str = "Списано за просмотр",
    charge_note: str | None = None,
) -> None:
    video_note = await message.answer_video_note(
        video_note=circle.file_id,
        reply_markup=feed_keyboard(
            circle.id,
            index,
            favorite,
            mode,
            likes=circle.likes,
            dislikes=circle.dislikes,
            rating=rating,
        ),
    )
    details_message_id = None
    if balance_after is not None:
        amount_text = f"−{format_number(charge_amount)}" if charge_amount else "0"
        details_text = (
            f"🪙 {charge_label}: <b>{amount_text} CC</b>\n"
            f"💰 Осталось: <b>{format_number(balance_after)} CC</b>"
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
        feed_paywall_circle_id=None,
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


@router.callback_query(F.data.startswith("rate:"))
async def rate(callback: types.CallbackQuery, state: FSMContext):
    _, value, circle_id, index_text = callback.data.split(":")
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        circle = await session.scalar(select(VideoCircle).where(
            VideoCircle.id == int(circle_id),
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        ))
        if not user or not circle:
            await callback.answer("Не удалось сохранить оценку", show_alert=True)
            return

        rating = await session.scalar(select(Rating).where(Rating.user_id == user.id, Rating.videocircle_id == circle.id))
        new_value = 1 if value == "like" else -1
        if rating:
            if rating.value == new_value:
                await callback.answer("Вы уже поставили эту оценку")
                return
            old = rating.value
            rating.value = new_value
            circle.likes = max(0, circle.likes - (1 if old == 1 else 0) + (1 if new_value == 1 else 0))
            circle.dislikes = max(0, circle.dislikes - (1 if old == -1 else 0) + (1 if new_value == -1 else 0))
        else:
            session.add(Rating(user_id=user.id, videocircle_id=circle.id, value=new_value))
            if new_value == 1:
                circle.likes += 1
            else:
                circle.dislikes += 1
        await session.commit()

    await _refresh_card_keyboard(
        callback,
        state,
        circle,
        rating=new_value,
        index=int(index_text),
    )
    await callback.answer("Оценка сохранена")


@router.callback_query(F.data.startswith("favorite:"))
async def favorite(callback: types.CallbackQuery, state: FSMContext):
    _, circle_id, index_text = callback.data.split(":")
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        circle = await session.scalar(select(VideoCircle).where(
            VideoCircle.id == int(circle_id),
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        ))
        if not circle:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return
        item = await session.scalar(select(Favorite).where(Favorite.user_id == user.id, Favorite.videocircle_id == int(circle_id)))
        if item:
            await session.delete(item)
            text = "Удалено из избранного"
        else:
            session.add(Favorite(user_id=user.id, videocircle_id=int(circle_id)))
            text = "Добавлено в избранное"
        await session.commit()
        is_favorite = item is None
        current_rating = await session.scalar(
            select(Rating.value).where(
                Rating.user_id == user.id,
                Rating.videocircle_id == int(circle_id),
            )
        )
    if circle:
        await _refresh_card_keyboard(
            callback,
            state,
            circle,
            favorite=is_favorite,
            rating=current_rating or 0,
            index=int(index_text),
        )
    await callback.answer(text)


async def _refresh_card_keyboard(
    callback: types.CallbackQuery,
    state: FSMContext,
    circle: VideoCircle,
    *,
    favorite: bool | None = None,
    rating: int | None = None,
    index: int | None = None,
) -> None:
    data = await state.get_data()
    if favorite is None:
        async with AsyncSessionLocal() as session:
            user = await session.scalar(
                select(User).where(User.telegram_id == callback.from_user.id)
            )
            favorite = bool(
                user
                and await session.scalar(
                    select(Favorite).where(
                        Favorite.user_id == user.id,
                        Favorite.videocircle_id == circle.id,
                    )
                )
            )
    if rating is None:
        async with AsyncSessionLocal() as session:
            user = await session.scalar(
                select(User).where(User.telegram_id == callback.from_user.id)
            )
            rating = await session.scalar(
                select(Rating.value).where(
                    Rating.user_id == user.id,
                    Rating.videocircle_id == circle.id,
                )
            ) if user else None

    await callback.message.edit_reply_markup(
        reply_markup=feed_keyboard(
            circle.id,
            index if index is not None else int(data.get("feed_index", 0)),
            favorite,
            str(data.get("feed_mode", "new")),
            likes=circle.likes,
            dislikes=circle.dislikes,
            rating=rating or 0,
        )
    )


@router.callback_query(F.data == "favorites")
async def favorites(callback: types.CallbackQuery):
    keyboard = await _favorites_keyboard(callback.from_user.id)
    if keyboard is None:
        await callback.answer("Избранное пока пусто", show_alert=True)
        return
    await callback.message.edit_text("⭐ <b>Избранное</b>", reply_markup=keyboard)
    await callback.answer()


@router.message(F.text.in_({"⭐ Избранное", "Избранное"}))
async def favorites_from_keyboard(message: types.Message, state: FSMContext):
    await clear_feed_messages(message, state, delete_current=False)
    keyboard = await _favorites_keyboard(message.from_user.id)
    if keyboard is None:
        await message.answer("⭐ Избранное пока пусто")
        return
    await message.answer("⭐ <b>Избранное</b>", reply_markup=keyboard)


async def _favorites_keyboard(telegram_id: int) -> types.InlineKeyboardMarkup | None:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            return
        circles = list((await session.scalars(
            select(VideoCircle)
            .join(Favorite, Favorite.videocircle_id == VideoCircle.id)
            .where(
                Favorite.user_id == user.id,
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
            .order_by(Favorite.created_at.desc(), Favorite.id.desc())
            .limit(20)
        )).all())

    if not circles:
        return

    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=f"🎬 Кружок #{c.id}  ·  ❤️ {format_number(c.likes)}", callback_data=f"favorite_open:{c.id}")]
        for c in circles
    ] + [[types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")]])


@router.callback_query(F.data.startswith("favorite_open:"))
async def favorite_open(callback: types.CallbackQuery, state: FSMContext):
    circle_id = int(callback.data.split(":", 1)[1])
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        favorite_ids = list((await session.scalars(
            select(Favorite.videocircle_id)
            .join(VideoCircle, Favorite.videocircle_id == VideoCircle.id)
            .where(
                Favorite.user_id == user.id,
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
            .order_by(Favorite.created_at.desc(), Favorite.id.desc())
            .limit(20)
        )).all()) if user else []
    if circle_id not in favorite_ids:
        await callback.answer("Кружок уже удалён из избранного", show_alert=True)
        return
    index = favorite_ids.index(circle_id)
    await clear_feed_messages(callback.message, state, delete_current=True)
    shown = await _render_feed(
        callback.message,
        callback.from_user.id,
        "favorites",
        0,
        state=state,
        delete_current=False,
        reset_session=True,
        requested_circle_id=circle_id,
    )
    if not shown:
        await callback.answer("Избранное пока пусто", show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("complain:"))
async def complain(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    if len(parts) < 2 or not parts[1].isdigit():
        await callback.answer("Кружок не найден", show_alert=True)
        return
    circle_id = int(parts[1])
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
    _, circle_id_text, reason = callback.data.split(":", 2)
    reasons = {
        "spam": "Спам",
        "content": "Неприемлемый контент",
        "rights": "Нарушение прав",
        "other": "Другое",
    }
    if not circle_id_text.isdigit() or reason not in reasons:
        await callback.answer("Некорректная жалоба", show_alert=True)
        return

    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        circle = await session.scalar(
            select(VideoCircle).where(
                VideoCircle.id == int(circle_id_text),
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
        if not user or not circle:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return
        if circle.author_id == user.id:
            await callback.answer("Нельзя пожаловаться на свой кружок", show_alert=True)
            return

        complaint = await session.scalar(
            select(Complaint).where(
                Complaint.user_id == user.id,
                Complaint.videocircle_id == circle.id,
            )
        )
        if complaint and complaint.status == "open":
            await callback.answer("Ваша жалоба уже отправлена", show_alert=True)
            return
        if complaint:
            complaint.reason = reasons[reason]
            complaint.status = "open"
            complaint.created_at = func.now()
        else:
            session.add(Complaint(
                user_id=user.id,
                videocircle_id=circle.id,
                reason=reasons[reason],
            ))
        await session.commit()

    await callback.message.edit_text("✅ Жалоба отправлена администраторам на рассмотрение.")
    await callback.answer("Жалоба отправлена", show_alert=True)
