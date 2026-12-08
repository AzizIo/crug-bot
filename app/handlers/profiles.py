from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import func, select

from app.db import AsyncSessionLocal
from app.handlers.states import CreatorProfileEdit
from app.models.creator_profile import CreatorProfile
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.marketplace import (
    author_earnings,
    collection_quote,
    contact_quote,
    get_or_create_profile,
    purchase_collection,
    purchase_contact,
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
    if own:
        parts.append(f"💰 Заработано: <b>{stats['earned']}</b> CC")
        parts.append(f"📦 Коллекций куплено: <b>{stats['collection_sales']}</b>")
        parts.append(f"🔓 Контактов открыто: <b>{stats['contact_sales']}</b>")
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
        await session.commit()
        text = await public_profile_text(profile, user)
    rows = [[types.InlineKeyboardButton(text="🎁 Купить коллекцию", callback_data=f"collection_buy:{author_id}")]]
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
        profile = await get_or_create_profile(session, user)
        profile.nickname = value
        await session.commit()
    await state.clear()
    await message.answer("Никнейм обновлён.")


@router.message(CreatorProfileEdit.description, F.text)
async def edit_description(message: types.Message, state: FSMContext):
    try:
        value = validate_description(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        profile = await get_or_create_profile(session, user)
        profile.description = value
        await session.commit()
    await state.clear()
    await message.answer("Описание обновлено.")


@router.message(CreatorProfileEdit.photo, F.photo)
async def edit_photo(message: types.Message, state: FSMContext):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        profile = await get_or_create_profile(session, user)
        profile.photo_file_id = message.photo[-1].file_id
        await session.commit()
    await state.clear()
    await message.answer("Фотография профиля обновлена.")


@router.callback_query(F.data == "profile_privacy")
async def privacy(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        profile = await get_or_create_profile(session, user)
        await session.commit()
    text = (
        "<b>Настройки приватности</b>\n\n"
        "Переключатель платного открытия username: "
        + ("<b>Включён</b>" if profile.allow_contact_purchase else "<b>Выключен</b>")
    )
    rows = [[types.InlineKeyboardButton(
        text="Отключить" if profile.allow_contact_purchase else "Включить",
        callback_data="privacy_contact_toggle",
    )], [types.InlineKeyboardButton(text="◀️ Назад", callback_data="profile")]]
    await callback.message.edit_text(text, reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@router.callback_query(F.data == "privacy_contact_toggle")
async def privacy_toggle(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        profile = await get_or_create_profile(session, user)
        if not profile.allow_contact_purchase:
            profile.allow_contact_purchase = True
            await session.commit()
            await callback.answer("Согласие сохранено")
        else:
            profile.allow_contact_purchase = False
            await session.commit()
            await callback.answer("Платное раскрытие отключено")
    await privacy(callback)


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
            if quote["price"] <= 0:
                await callback.answer("Коллекция недоступна или уже приобретена", show_alert=True)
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
