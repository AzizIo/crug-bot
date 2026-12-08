from datetime import datetime, timezone
from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import AsyncSessionLocal
from app.handlers.states import CreatorProfileEdit
from app.models.creator_profile import CreatorProfile
from app.models.profile_support import ProfileView
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.marketplace import (
    author_earnings,
    collection_quote,
    contact_quote,
    get_or_create_profile,
    purchase_collection,
    purchase_contact,
    profile_is_public,
    submit_profile_for_moderation,
    validate_collection_price,
    validate_description,
    validate_nickname,
)

router = Router(name="profiles")


def profile_keyboard(profile: CreatorProfile, own: bool = False) -> types.InlineKeyboardMarkup:
    rows = []
    if own:
        rows.extend([
            [types.InlineKeyboardButton(text="✏️ Никнейм", callback_data="profile_edit:nickname")],
            [types.InlineKeyboardButton(text="📝 Описание", callback_data="profile_edit:description")],
            [types.InlineKeyboardButton(text="📷 Фотография", callback_data="profile_edit:photo")],
            [types.InlineKeyboardButton(text="💰 Цена коллекции", callback_data="profile_edit:collection_price")],
            [types.InlineKeyboardButton(text="🔐 Приватность", callback_data="profile_privacy")],
            [types.InlineKeyboardButton(text="🎬 Мои кружки", callback_data="profile_mycircles")],
            [types.InlineKeyboardButton(text="➕ Загрузить кружок", callback_data="publish:start")],
        ])
    rows.append([types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


async def public_profile_text(profile: CreatorProfile, user: User, own: bool = False) -> str:
    async with AsyncSessionLocal() as session:
        count = await session.scalar(select(func.count()).select_from(VideoCircle).where(VideoCircle.author_id == user.id, VideoCircle.status == "approved", VideoCircle.is_moderated.is_(True)))
        stats = await author_earnings(session, user.id) if own else None
    parts = [
        "<b>👤 ПРОФИЛЬ АВТОРА</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"<b>{escape(profile.nickname)}</b>",
    ]
    if profile.description:
        parts.append(escape(profile.description[:300]))
    parts.append(f"🎬 Опубликовано: <b>{count or 0}</b>")
    if getattr(profile, "collection_price", None) is None:
        parts.append("💰 Коллекция: <b>не установлена</b>")
    elif profile.collection_price == 0:
        parts.append("💰 Коллекция: <b>бесплатно</b>")
    else:
        parts.append(f"💰 Коллекция: <b>{profile.collection_price} CC</b>")
    if own:
        parts.append(f"💰 Заработано: <b>{stats['earned']}</b> CC")
        parts.append(f"📦 Коллекций куплено: <b>{stats['collection_sales']}</b>")
        parts.append(f"🔓 Контактов открыто: <b>{stats['contact_sales']}</b>")
        if profile.moderation_status == "pending":
            parts.append("⏳ Изменения профиля отправлены на модерацию.")
        elif profile.moderation_status in {"draft", "rejected"}:
            parts.append("📝 Профиль не опубликован. Отправьте изменения на модерацию.")
    return "\n".join(parts)


@router.callback_query(F.data == "profile")
async def show_own_profile(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await get_or_create_profile(session, user)
        await session.commit()
        text = await public_profile_text(profile, user, own=True)
    await callback.message.edit_text(text, reply_markup=profile_keyboard(profile, own=True))
    await callback.answer()


@router.message(F.text.in_({"👤 Мой профиль", "👤 Профиль", "Профиль"}))
async def show_own_profile_message(message: types.Message):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("Сначала откройте /start")
            return
        profile = await get_or_create_profile(session, user)
        await session.commit()
        text = await public_profile_text(profile, user, own=True)
    await message.answer(text, reply_markup=profile_keyboard(profile, own=True))


@router.callback_query(F.data.startswith("profile_author:"))
async def show_public_profile(callback: types.CallbackQuery):
    author_id = int(callback.data.rsplit(":", 1)[1])
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.id == author_id))
        if not user:
            await callback.answer("Автор не найден", show_alert=True)
            return
        profile = await get_or_create_profile(session, user)
        if not profile_is_public(profile) or profile.is_hidden or user.is_blocked:
            await callback.answer("Профиль ещё не одобрен", show_alert=True)
            return
        await session.commit()
        text = await public_profile_text(profile, user)
    rows = []
    if profile.moderation_status == "approved" and profile.collection_price is not None:
        price_label = "бесплатно" if profile.collection_price == 0 else f"{profile.collection_price} CC"
        rows.append([types.InlineKeyboardButton(text=f"🎁 Купить коллекцию · {price_label}", callback_data=f"collection_confirm:{author_id}")])
    if profile.allow_contact_purchase and user.username:
        rows.append([types.InlineKeyboardButton(text="🔓 Открыть контакт", callback_data=f"contact_buy:{author_id}")])
    rows.append([types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")])
    await callback.message.answer(text, reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@router.callback_query(F.data.startswith("profile_edit:"))
async def begin_profile_edit(callback: types.CallbackQuery, state: FSMContext):
    field = callback.data.rsplit(":", 1)[1]
    if field == "nickname":
        await state.set_state(CreatorProfileEdit.nickname)
        await callback.message.answer("Введите новый никнейм (2–32 символа):")
    elif field == "description":
        await state.set_state(CreatorProfileEdit.description)
        await callback.message.answer("Введите описание профиля (до 300 символов):")
    elif field == "photo":
        await state.set_state(CreatorProfileEdit.photo)
        await callback.message.answer("Отправьте фотографию для профиля.")
    elif field == "collection_price":
        await state.set_state(CreatorProfileEdit.collection_price)
        await callback.message.answer("Введите цену всей коллекции в CC. 0 — бесплатно.")
    await callback.answer()


@router.message(CreatorProfileEdit.nickname, F.text)
async def edit_nickname(message: types.Message, state: FSMContext):
    try:
        value = validate_nickname(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("Сначала откройте /start")
            return
        profile = await get_or_create_profile(session, user)
        await submit_profile_for_moderation(session, profile, nickname=value)
        await session.commit()
    await state.clear()
    await message.answer("Никнейм отправлен на модерацию.")


@router.message(CreatorProfileEdit.description, F.text)
async def edit_description(message: types.Message, state: FSMContext):
    try:
        value = validate_description(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("Сначала откройте /start")
            return
        profile = await get_or_create_profile(session, user)
        await submit_profile_for_moderation(session, profile, description=value)
        await session.commit()
    await state.clear()
    await message.answer("Описание отправлено на модерацию.")


@router.message(CreatorProfileEdit.photo, F.photo)
async def edit_photo(message: types.Message, state: FSMContext):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("Сначала откройте /start")
            return
        profile = await get_or_create_profile(session, user)
        await submit_profile_for_moderation(
            session,
            profile,
            photo_file_id=message.photo[-1].file_id,
        )
        await session.commit()
    await state.clear()
    await message.answer("Фотография отправлена на модерацию.")


@router.message(CreatorProfileEdit.collection_price, F.text)
async def edit_collection_price(message: types.Message, state: FSMContext):
    try:
        raw_value = (message.text or "").strip()
        if not raw_value.isascii() or not raw_value.isdecimal():
            raise ValueError("Введите целое неотрицательное число")
        value = validate_collection_price(int(raw_value))
    except (TypeError, ValueError) as exc:
        await message.answer(str(exc) if str(exc) else "Некорректная цена коллекции")
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("Сначала откройте /start")
            return
        profile = await get_or_create_profile(session, user)
        profile.collection_price = value
        await session.commit()
    await state.clear()
    await message.answer("Цена коллекции обновлена: 0 — бесплатно." if value == 0 else f"Цена коллекции обновлена: {value} CC.")


@router.callback_query(F.data == "profile_privacy")
async def privacy(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await get_or_create_profile(session, user)
        await session.commit()
    text, keyboard = _privacy_content(profile)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


def _privacy_content(profile: CreatorProfile) -> tuple[str, types.InlineKeyboardMarkup]:
    text = (
        "<b>Настройки приватности</b>\n\n"
        "Переключатель платного открытия username: "
        + ("<b>Включён</b>" if profile.allow_contact_purchase else "<b>Выключен</b>")
    )
    rows = [[types.InlineKeyboardButton(
        text="Отключить" if profile.allow_contact_purchase else "Включить",
        callback_data="privacy_contact_toggle",
    )], [types.InlineKeyboardButton(text="◀️ Назад", callback_data="profile")]]
    return text, types.InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "privacy_contact_toggle")
async def privacy_toggle(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await get_or_create_profile(session, user)
        profile.allow_contact_purchase = not profile.allow_contact_purchase
        enabled = profile.allow_contact_purchase
        await session.commit()
    text, keyboard = _privacy_content(profile)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer(
        "Согласие сохранено" if enabled else "Платное раскрытие отключено"
    )


@router.callback_query(F.data == "profile_mycircles")
async def show_my_circles(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        circles = list(
            (
                await session.scalars(
                    select(VideoCircle)
                    .where(VideoCircle.author_id == user.id)
                    .order_by(VideoCircle.created_at.desc(), VideoCircle.id.desc())
                    .limit(20)
                )
            ).all()
        )
    status_labels = {
        "approved": "опубликован",
        "pending": "на модерации",
        "rejected": "отклонён",
    }
    rows = [[types.InlineKeyboardButton(
        text=(
            f"🎬 {(circle.title or f'Кружок #{circle.id}')[:35]} · "
            f"{status_labels.get(circle.status, circle.status)}"
        ),
        callback_data=f"profile_my_circle:{circle.id}",
    )] for circle in circles]
    rows.append([types.InlineKeyboardButton(text="◀️ Профиль", callback_data="profile")])
    await callback.message.answer(
        "<b>🎬 Мои кружки</b>\n"
        + (f"Показаны последние {len(circles)}." if circles else "Вы ещё не загрузили кружки."),
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("profile_my_circle:"))
async def show_my_circle(callback: types.CallbackQuery):
    circle_id_text = callback.data.rsplit(":", 1)[1]
    if not circle_id_text.isdigit():
        await callback.answer("Кружок не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Кружок не найден", show_alert=True)
            return
        circle = await session.scalar(
            select(VideoCircle).where(
                VideoCircle.id == int(circle_id_text),
                VideoCircle.author_id == user.id,
            )
        )
        if not circle:
            await callback.answer("Кружок не найден", show_alert=True)
            return
    await callback.answer()
    await callback.message.answer_video_note(circle.file_id)
    await callback.message.answer(
        f"<b>{escape(circle.title or f'Кружок #{circle.id}')}</b>\n"
        f"Статус: <b>{escape(circle.status)}</b>\n"
        f"Просмотры: <b>{circle.views}</b>"
    )


async def _next_profile_card(message: types.Message, viewer_telegram_id: int, state: FSMContext, *, new_message: bool) -> bool:
    data = await state.get_data()
    viewed_ids = set(data.get("profile_feed_viewed_ids", []))
    async with AsyncSessionLocal() as session:
        viewer = await session.scalar(select(User).where(User.telegram_id == viewer_telegram_id))
        if not viewer:
            return False
        candidates = list((await session.scalars(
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
                ~CreatorProfile.id.in_(viewed_ids) if viewed_ids else True,
            )
            .order_by(CreatorProfile.updated_at.desc(), CreatorProfile.id.asc())
            .limit(20)
        )).all())
        if not candidates:
            await state.update_data(profile_feed_viewed_ids=list(viewed_ids))
            await session.commit()
            return False
        profile = candidates[0]
        count = await session.scalar(select(func.count()).select_from(VideoCircle).where(
            VideoCircle.author_id == profile.user_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        ))
        existing_view = await session.scalar(select(ProfileView).where(
            ProfileView.viewer_id == viewer.id,
            ProfileView.profile_id == profile.id,
        ))
        if not existing_view:
            session.add(ProfileView(viewer_id=viewer.id, profile_id=profile.id))
        await session.commit()
        author = await session.scalar(select(User).where(User.id == profile.user_id))
    viewed_ids.add(profile.id)
    await state.update_data(profile_feed_viewed_ids=list(viewed_ids))

    text = (
        f"<b>👥 АНКЕТА АВТОРА</b>\n"
        f"<b>{escape(profile.nickname)}</b>\n"
        f"{escape(profile.description[:300]) if profile.description else 'Описание не указано'}\n"
        f"🎬 Кружков: <b>{count or 0}</b>"
    )
    if getattr(profile, "collection_price", None) is None:
        text += "\n💰 Коллекция: <b>недоступна</b>"
    elif profile.collection_price == 0:
        text += "\n💰 Коллекция: <b>бесплатно</b>"
    else:
        text += f"\n💰 Коллекция: <b>{profile.collection_price} CC</b>"

    rows = [[
        types.InlineKeyboardButton(text="👤 Профиль", callback_data=f"profile_author:{profile.user_id}"),
        types.InlineKeyboardButton(text="🎁 Коллекция", callback_data=f"collection_confirm:{profile.user_id}"),
    ], [
        types.InlineKeyboardButton(text="Следующая анкета ▶️", callback_data="profile_feed:next"),
        types.InlineKeyboardButton(text="🚫 Жалоба", callback_data=f"profile_complain:{profile.id}"),
    ], [types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")]]
    keyboard = types.InlineKeyboardMarkup(inline_keyboard=rows)
    if profile.photo_file_id:
        await message.answer_photo(profile.photo_file_id, caption=text, reply_markup=keyboard)
    else:
        await message.answer(text, reply_markup=keyboard)
    return True


@router.message(F.text.in_({"👥 Смотреть анкеты", "Смотреть анкеты"}))
async def show_profile_feed(message: types.Message, state: FSMContext):
    await state.update_data(profile_feed_viewed_ids=[])
    shown = await _next_profile_card(message, message.from_user.id, state, new_message=True)
    if not shown:
        await message.answer("Пока нет доступных одобренных анкет.")


@router.callback_query(F.data == "profile_feed:next")
async def next_profile_feed(callback: types.CallbackQuery, state: FSMContext):
    shown = await _next_profile_card(callback.message, callback.from_user.id, state, new_message=True)
    if not shown:
        await callback.answer("Анкеты закончились", show_alert=True)
    else:
        await callback.answer()


@router.callback_query(F.data.startswith("collection_confirm:"))
async def confirm_collection(callback: types.CallbackQuery):
    author_id = int(callback.data.rsplit(":", 1)[1])
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        try:
            quote = await collection_quote(session, buyer, author_id)
        except (ValueError, AttributeError) as exc:
            await callback.answer(str(exc), show_alert=True)
            return
    if not quote["available"]:
        await callback.answer("Коллекция ещё недоступна", show_alert=True)
        return
    if quote["repeat"]:
        await callback.answer("Коллекция уже приобретена", show_alert=True)
        return
    price = quote["price"]
    price_text = "бесплатно" if price == 0 else f"<b>{price} CC</b>"
    keyboard = types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="✅ Подтвердить покупку", callback_data=f"collection_buy:{author_id}")],
        [types.InlineKeyboardButton(text="Отмена", callback_data=f"profile_author:{author_id}")],
    ])
    await callback.message.answer(
        f"<b>Подтверждение покупки коллекции</b>\nКружков: <b>{len(quote['items'])}</b>\nЦена: {price_text}",
        reply_markup=keyboard,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("collection_buy:"))
async def buy_collection(callback: types.CallbackQuery):
    author_id = int(callback.data.rsplit(":", 1)[1])
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not buyer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            quote = await collection_quote(session, buyer, author_id)
            if not quote["available"]:
                await callback.answer("Коллекция недоступна", show_alert=True)
                return
            if quote["repeat"]:
                await callback.answer("Коллекция уже приобретена", show_alert=True)
                return
            purchase, ids, created = await purchase_collection(session, buyer, author_id)
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    await callback.message.answer(
        f"<b>Коллекция куплена</b>\nОткрыто кружков: <b>{len(ids)}</b>\n"
        f"Потрачено: <b>{purchase.amount}</b> CC\nНовый баланс: <b>{buyer.balance}</b> CC"
    )
    await callback.answer("Покупка завершена")


@router.callback_query(F.data.startswith("profile_complain:"))
async def complain_profile(callback: types.CallbackQuery):
    profile_id = int(callback.data.rsplit(":", 1)[1])
    async with AsyncSessionLocal() as session:
        complainer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not complainer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await session.scalar(select(CreatorProfile).where(CreatorProfile.id == profile_id))
        if (
            not profile
            or profile.user_id == complainer.id
            or profile.moderation_status != "approved"
            or profile.is_hidden
        ):
            await callback.answer("Анкета не найдена", show_alert=True)
            return
        from app.models.profile_support import ProfileComplaint
        result = await session.execute(
            pg_insert(ProfileComplaint)
            .values(
                complainer_id=complainer.id,
                profile_id=profile.id,
                reason="other",
            )
            .on_conflict_do_nothing(constraint="uq_profile_complaint_by_user")
        )
        if not result.rowcount:
            await callback.answer("Вы уже отправили жалобу на эту анкету", show_alert=True)
            return
        await session.commit()
    await callback.answer("Жалоба отправлена", show_alert=True)


@router.callback_query(F.data.startswith("contact_buy:"))
async def buy_contact(callback: types.CallbackQuery):
    author_id = int(callback.data.rsplit(":", 1)[1])
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        try:
            purchase, username, created = await purchase_contact(session, buyer, author_id)
            await session.commit()
        except (ValueError, AttributeError) as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    await callback.message.answer(
        f"<b>Контакт открыт</b>\n@{escape(username)}\nhttps://t.me/{escape(username)}\n"
        f"Потрачено: <b>{purchase.amount}</b> CC\nНовый баланс: <b>{buyer.balance}</b> CC"
    )
    await callback.answer("Контакт открыт")
