from html import escape

from aiogram import F, Router, types
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.db import AsyncSessionLocal
from app.models.favorite import Favorite
from app.models.rating import Rating
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.models.viewrecord import ViewRecord
from app.utils.ui import CATEGORIES, CATEGORY_ICONS, format_number, progress_bar

router = Router(name="feed")


def feed_keyboard(
    circle_id: int,
    index: int,
    favorite: bool = False,
    mode: str = "new",
    category: str | None = None,
    likes: int = 0,
    dislikes: int = 0,
    rating: int = 0,
) -> types.InlineKeyboardMarkup:
    heart = "💛 В избранном" if favorite else "🤍 Избранное"
    like_text = f"❤️ {format_number(likes)}" if rating != 1 else f"❤️ {format_number(likes)} · Вы"
    dislike_text = f"👎 {format_number(dislikes)}" if rating != -1 else f"👎 {format_number(dislikes)} · Вы"
    context = f":{mode}:{category}" if mode == "category" and category else f":{mode}"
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
            types.InlineKeyboardButton(
                text="◀️",
                callback_data=f"feed:prev:{index}{context}",
                style=ButtonStyle.PRIMARY,
            ),
            types.InlineKeyboardButton(
                text="Следующий  ▶️",
                callback_data=f"feed:next:{index}{context}",
                style=ButtonStyle.PRIMARY,
            ),
        ],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


async def _get_feed(
    session,
    mode: str,
    category: str | None = None,
    user_id: int | None = None,
):
    query = (
        select(VideoCircle)
        .options(selectinload(VideoCircle.author))
        .where(VideoCircle.status == "approved", VideoCircle.is_moderated.is_(True))
    )
    if mode == "popular":
        query = query.order_by(VideoCircle.views.desc(), VideoCircle.likes.desc())
    elif mode == "category":
        query = query.where(VideoCircle.category == category)
        query = query.order_by(VideoCircle.created_at.desc(), VideoCircle.id.desc())
    elif mode == "favorites" and user_id is not None:
        query = (
            query.join(Favorite, Favorite.videocircle_id == VideoCircle.id)
            .where(Favorite.user_id == user_id)
            .order_by(Favorite.created_at.desc(), Favorite.id.desc())
        )
    else:
        query = query.order_by(VideoCircle.created_at.desc(), VideoCircle.id.desc())
    query = query.limit(100)
    return list((await session.scalars(query)).all())


@router.callback_query(F.data == "categories")
async def categories(callback: types.CallbackQuery):
    keyboard = types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(
                text=f"{CATEGORY_ICONS[name]}  {name}",
                callback_data=f"category:{name}",
                style=ButtonStyle.PRIMARY,
            )
        ]
        for name in CATEGORIES
    ] + [[types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")]])
    await callback.message.edit_text("🏷 <b>Категории</b>", reply_markup=keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("category:"))
async def category_feed(callback: types.CallbackQuery, state: FSMContext):
    category = callback.data.split(":", 1)[1]
    if category not in CATEGORIES:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    shown = await _render_feed(
        callback.message,
        callback.from_user.id,
        "category",
        0,
        category=category,
        state=state,
        delete_current=True,
    )
    if not shown:
        await callback.answer("В этой категории пока нет кружков", show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("feed:"))
async def show_feed(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    action = parts[1] if len(parts) > 1 else "new"
    if action in {"next", "prev"}:
        index = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        mode = parts[3] if len(parts) > 3 else "new"
        category = parts[4] if len(parts) > 4 else None
        index += 1 if action == "next" else -1
    else:
        mode = action if action in {"new", "popular"} else "new"
        category = None
        index = 0

    shown = await _render_feed(
        callback.message,
        callback.from_user.id,
        mode,
        index,
        state=state,
        category=category,
        delete_current=True,
    )
    if not shown:
        await callback.answer("Пока нет опубликованных кружков", show_alert=True)
        return
    await callback.answer()


@router.message(F.text == "👀 Смотреть кружки")
async def show_feed_from_keyboard(message: types.Message, state: FSMContext):
    shown = await _render_feed(message, message.from_user.id, "new", 0, state=state)
    if not shown:
        await message.answer("Пока нет опубликованных кружков. Загляните позже.")


async def _render_feed(
    message: types.Message,
    telegram_id: int,
    mode: str,
    index: int,
    *,
    state: FSMContext,
    category: str | None = None,
    delete_current: bool = False,
) -> bool:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        circles = await _get_feed(
            session,
            mode,
            category,
            user.id if user else None,
        )
        if not circles:
            return False
        index %= len(circles)
        circle = circles[index]

        if user:
            existing_view = await session.scalar(
                select(ViewRecord).where(ViewRecord.user_id == user.id, ViewRecord.videocircle_id == circle.id)
            )
            if not existing_view:
                session.add(ViewRecord(user_id=user.id, videocircle_id=circle.id, source="feed"))
                await session.execute(update(VideoCircle).where(VideoCircle.id == circle.id).values(
                    views=VideoCircle.views + 1,
                    earnings=VideoCircle.earnings + (0 if user.id == circle.author_id else 1),
                ))
                if user.id != circle.author_id:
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
                circle.views += 1

            favorite = await session.scalar(select(Favorite).where(Favorite.user_id == user.id, Favorite.videocircle_id == circle.id))
            user_rating = await session.scalar(
                select(Rating.value).where(
                    Rating.user_id == user.id,
                    Rating.videocircle_id == circle.id,
                )
            )
        else:
            favorite = None
            user_rating = None
        await session.commit()

    await clear_feed_messages(message, state, delete_current=delete_current)

    await _send_circle_card(
        message,
        circle,
        index=index,
        total=len(circles),
        favorite=bool(favorite),
        mode=mode,
        category=category,
        state=state,
        rating=user_rating or 0,
    )
    return True


async def _send_circle_card(
    message: types.Message,
    circle: VideoCircle,
    *,
    index: int,
    total: int,
    favorite: bool,
    mode: str,
    category: str | None,
    state: FSMContext,
    rating: int = 0,
) -> None:
    icon = CATEGORY_ICONS.get(circle.category, "🎲")
    author_text = (
        f"@{escape(circle.author.username)}"
        if circle.author and circle.author.username
        else "Автор Circle Nova"
    )
    mode_label = {
        "popular": "ПОПУЛЯРНОЕ",
        "category": f"КАТЕГОРИЯ · {escape(category or circle.category).upper()}",
        "favorites": "ИЗБРАННОЕ",
    }.get(mode, "НОВИНКИ")
    details = (
        f"<b>{icon}  {mode_label}</b>\n"
        f"{progress_bar(index + 1, total)}  <b>{index + 1}/{total}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{escape(circle.description or 'Новый момент от автора')}\n\n"
        f"👤 {author_text}\n"
        f"🏷 {escape(circle.category)}  ·  👁 {format_number(circle.views)}"
        f"  ·  ❤️ {format_number(circle.likes)}"
    )
    video_note = await message.answer_video_note(
        video_note=circle.file_id,
        reply_markup=feed_keyboard(
            circle.id,
            index,
            favorite,
            mode,
            category,
            likes=circle.likes,
            dislikes=circle.dislikes,
            rating=rating,
        ),
    )
    details_message = await message.answer(
        details,
        reply_parameters=types.ReplyParameters(message_id=video_note.message_id),
        disable_notification=True,
    )
    await state.update_data(
        feed_video_message_id=video_note.message_id,
        feed_details_message_id=details_message.message_id,
        feed_index=index,
        feed_mode=mode,
        feed_category=category,
    )


async def clear_feed_messages(
    current_message: types.Message,
    state: FSMContext,
    *,
    delete_current: bool,
) -> None:
    data = await state.get_data()
    message_ids = {
        value
        for value in (
            data.get("feed_video_message_id"),
            data.get("feed_details_message_id"),
            current_message.message_id if delete_current else None,
        )
        if isinstance(value, int)
    }
    for message_id in message_ids:
        try:
            await current_message.bot.delete_message(current_message.chat.id, message_id)
        except TelegramBadRequest:
            pass
    await state.update_data(feed_video_message_id=None, feed_details_message_id=None)


@router.callback_query(F.data.startswith("rate:"))
async def rate(callback: types.CallbackQuery, state: FSMContext):
    _, value, circle_id, index = callback.data.split(":")
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        circle = await session.scalar(select(VideoCircle).where(VideoCircle.id == int(circle_id)))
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

    await _refresh_card_keyboard(callback, state, circle, rating=new_value)
    await callback.answer("Оценка сохранена")


@router.callback_query(F.data.startswith("favorite:"))
async def favorite(callback: types.CallbackQuery, state: FSMContext):
    _, circle_id, index = callback.data.split(":")
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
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
        circle = await session.scalar(
            select(VideoCircle).where(VideoCircle.id == int(circle_id))
        )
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
        )
    await callback.answer(text)


async def _refresh_card_keyboard(
    callback: types.CallbackQuery,
    state: FSMContext,
    circle: VideoCircle,
    *,
    favorite: bool | None = None,
    rating: int | None = None,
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
            int(data.get("feed_index", 0)),
            favorite,
            str(data.get("feed_mode", "new")),
            data.get("feed_category"),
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


@router.message(F.text == "⭐ Избранное")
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
            .where(Favorite.user_id == user.id)
            .order_by(Favorite.created_at.desc(), Favorite.id.desc())
        )).all())

    if not circles:
        return

    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=f"{CATEGORY_ICONS.get(c.category, '🎲')}  {c.category}  ·  ❤️ {format_number(c.likes)}", callback_data=f"favorite_open:{c.id}")]
        for c in circles[:20]
    ] + [[types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")]])


@router.callback_query(F.data.startswith("favorite_open:"))
async def favorite_open(callback: types.CallbackQuery, state: FSMContext):
    circle_id = int(callback.data.split(":", 1)[1])
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        favorite_ids = list((await session.scalars(
            select(Favorite.videocircle_id)
            .where(Favorite.user_id == user.id)
            .order_by(Favorite.created_at.desc(), Favorite.id.desc())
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
        index,
        state=state,
        delete_current=False,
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
