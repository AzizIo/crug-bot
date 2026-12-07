from html import escape

from aiogram import F, Router, types
from aiogram.enums import ButtonStyle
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


def feed_keyboard(circle_id: int, index: int, favorite: bool = False) -> types.InlineKeyboardMarkup:
    heart = "💛 В избранном" if favorite else "🤍 Избранное"
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(
                text="❤️  Нравится",
                callback_data=f"rate:like:{circle_id}:{index}",
                style=ButtonStyle.SUCCESS,
            ),
            types.InlineKeyboardButton(
                text="Не моё",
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
            types.InlineKeyboardButton(text="◀️", callback_data=f"feed:prev:{index}", style=ButtonStyle.PRIMARY),
            types.InlineKeyboardButton(text="Следующий  ▶️", callback_data=f"feed:next:{index}", style=ButtonStyle.PRIMARY),
        ],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


async def _get_feed(session, mode: str):
    query = select(VideoCircle).options(selectinload(VideoCircle.author)).where(VideoCircle.status == "approved", VideoCircle.is_moderated.is_(True))
    if mode == "popular":
        query = query.order_by(VideoCircle.views.desc(), VideoCircle.likes.desc())
    else:
        query = query.order_by(VideoCircle.created_at.desc())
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
async def category_feed(callback: types.CallbackQuery):
    category = callback.data.split(":", 1)[1]
    async with AsyncSessionLocal() as session:
        circles = list((await session.scalars(
            select(VideoCircle)
            .options(selectinload(VideoCircle.author))
            .where(VideoCircle.status == "approved", VideoCircle.is_moderated.is_(True), VideoCircle.category == category)
            .order_by(VideoCircle.created_at.desc())
        )).all())
    if not circles:
        await callback.answer("В этой категории пока нет кружков", show_alert=True)
        return
    circle = circles[0]
    try:
        await callback.message.delete()
    except Exception:
        pass
    author_text = f"@{escape(circle.author.username)}" if circle.author and circle.author.username else "Автор Circle Nova"
    icon = CATEGORY_ICONS.get(circle.category, "🎲")
    await callback.message.answer_video_note(
        video_note=circle.file_id,
        caption=(
            f"<b>{icon}  КРУЖОК · {circle.category.upper()}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"{escape(circle.description or 'Новый момент от автора')}\n\n"
            f"👤 {author_text}\n"
            f"👁 {format_number(circle.views)}  ·  ❤️ {format_number(circle.likes)}"
        ),
        reply_markup=feed_keyboard(circle.id, 0),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("feed:"))
async def show_feed(callback: types.CallbackQuery):
    parts = callback.data.split(":")
    mode = parts[1] if len(parts) > 1 else "new"
    index = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0

    if mode == "prev":
        index = max(0, index - 1)
        mode = "new"
    elif mode == "next":
        index += 1
        mode = "new"

    shown = await _render_feed(callback.message, callback.from_user.id, mode, index, delete_current=True)
    if not shown:
        await callback.answer("Пока нет опубликованных кружков", show_alert=True)
        return
    await callback.answer()


@router.message(F.text == "👀 Смотреть кружки")
async def show_feed_from_keyboard(message: types.Message):
    shown = await _render_feed(message, message.from_user.id, "new", 0)
    if not shown:
        await message.answer("Пока нет опубликованных кружков. Загляните позже.")


async def _render_feed(
    message: types.Message,
    telegram_id: int,
    mode: str,
    index: int,
    delete_current: bool = False,
) -> bool:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        circles = await _get_feed(session, mode)
        if not circles:
            return False
        if index >= len(circles):
            index = 0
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
        else:
            favorite = None
        await session.commit()

    if delete_current:
        try:
            await message.delete()
        except Exception:
            pass

    author_text = f"@{escape(circle.author.username)}" if circle.author and circle.author.username else "Автор Circle Nova"
    icon = CATEGORY_ICONS.get(circle.category, "🎲")
    mode_label = "ПОПУЛЯРНОЕ" if mode == "popular" else "НОВИНКИ"
    caption = (
        f"<b>{icon}  {mode_label}</b>\n"
        f"{progress_bar(index + 1, len(circles))}  {index + 1}/{len(circles)}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"{escape(circle.description or 'Новый момент от автора')}\n\n"
        f"👤 {author_text}\n"
        f"🏷 {circle.category}  ·  👁 {format_number(circle.views)}  ·  ❤️ {format_number(circle.likes)}"
    )
    await message.answer_video_note(
        video_note=circle.file_id,
        caption=caption,
        reply_markup=feed_keyboard(circle.id, index, bool(favorite)),
    )
    return True


@router.callback_query(F.data.startswith("rate:"))
async def rate(callback: types.CallbackQuery):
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

    await callback.answer("Оценка сохранена")


@router.callback_query(F.data.startswith("favorite:"))
async def favorite(callback: types.CallbackQuery):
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
    await callback.answer(text)


@router.callback_query(F.data == "favorites")
async def favorites(callback: types.CallbackQuery):
    keyboard = await _favorites_keyboard(callback.from_user.id)
    if keyboard is None:
        await callback.answer("Избранное пока пусто", show_alert=True)
        return
    await callback.message.edit_text("⭐ <b>Избранное</b>", reply_markup=keyboard)
    await callback.answer()


@router.message(F.text == "⭐ Избранное")
async def favorites_from_keyboard(message: types.Message):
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
            .order_by(Favorite.created_at.desc())
        )).all())

    if not circles:
        return

    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text=f"{CATEGORY_ICONS.get(c.category, '🎲')}  {c.category}  ·  ❤️ {format_number(c.likes)}", callback_data=f"favorite_open:{c.id}")]
        for c in circles[:20]
    ] + [[types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")]])


@router.callback_query(F.data.startswith("favorite_open:"))
async def favorite_open(callback: types.CallbackQuery):
    circle_id = int(callback.data.split(":", 1)[1])
    async with AsyncSessionLocal() as session:
        circle = await session.scalar(select(VideoCircle).options(selectinload(VideoCircle.author)).where(VideoCircle.id == circle_id))
    if not circle:
        await callback.answer("Кружок не найден", show_alert=True)
        return
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.message.answer_video_note(
        video_note=circle.file_id,
        caption=escape(circle.description or "Избранный кружок"),
        reply_markup=feed_keyboard(circle.id, 0),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("complain:"))
async def complain(callback: types.CallbackQuery):
    circle_id = int(callback.data.split(":")[1])
    from app.models.complaint import Complaint
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if user:
            existing = await session.scalar(select(Complaint).where(Complaint.user_id == user.id, Complaint.videocircle_id == circle_id))
            if not existing:
                session.add(Complaint(user_id=user.id, videocircle_id=circle_id, reason="Отправлена из ленты"))
                await session.commit()
    await callback.answer("Жалоба отправлена на модерацию", show_alert=True)
