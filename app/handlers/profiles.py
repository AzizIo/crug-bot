from datetime import datetime, timezone
import os
from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import AsyncSessionLocal
from app.handlers.states import CreatorProfileEdit
from app.models.author_bundle import AuthorBundle
from app.models.creator_profile import CreatorProfile
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.admin_notifications import notify_admins
from app.services.marketplace import (
    author_earnings,
    claim_next_creator_profile,
    get_or_create_profile,
    purchase_contact,
    profile_is_public,
    submit_profile_for_moderation,
    validate_description,
    validate_nickname,
)
router = Router(name="profiles")


def _is_admin_user(telegram_id: int) -> bool:
    raw = os.getenv("ADMIN_IDS", "")
    return telegram_id in {
        int(item.strip()) for item in raw.split(",") if item.strip().isdigit()
    }


async def _notify_profile_submission(
    bot,
    *,
    profile_id: int,
    author_name: str,
    changed_field: str,
) -> None:
    await notify_admins(
        bot,
        "<b>🆕 Анкета отправлена на модерацию</b>\n"
        f"Анкета #{profile_id}\n"
        f"Автор: {escape(author_name)}\n"
        f"Изменение: {escape(changed_field)}",
        button_text="👤 Открыть очередь анкет",
        callback_data="admin:profile_queue",
    )


OWN_PROFILE_BUTTON_LABELS = {
    "👤 Мой профиль",
    "Мой профиль",
    "👤 Профиль",
    "Профиль",
}


def profile_keyboard(profile: CreatorProfile, own: bool = False) -> types.InlineKeyboardMarkup:
    rows = []
    if own:
        rows.extend([
            [types.InlineKeyboardButton(text="✏️ Никнейм", callback_data="profile_edit:nickname")],
            [types.InlineKeyboardButton(text="📝 Описание", callback_data="profile_edit:description")],
            [types.InlineKeyboardButton(text="📷 Фотография", callback_data="profile_edit:photo")],
            [types.InlineKeyboardButton(text="🎁 Мои наборы", callback_data="author_bundle:list")],
            [types.InlineKeyboardButton(text="🔐 Приватность", callback_data="profile_privacy")],
            [types.InlineKeyboardButton(text="🎬 Мои кружки", callback_data="profile_mycircles")],
            [types.InlineKeyboardButton(text="➕ Загрузить кружок", callback_data="publish:start")],
        ])
    rows.append([types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


async def public_profile_text(profile: CreatorProfile, user: User, own: bool = False) -> str:
    async with AsyncSessionLocal() as session:
        count = await session.scalar(select(func.count()).select_from(VideoCircle).where(VideoCircle.author_id == user.id, VideoCircle.status == "approved", VideoCircle.is_moderated.is_(True)))
        bundle_count = await session.scalar(
            select(func.count()).select_from(AuthorBundle).where(
                AuthorBundle.author_id == user.id,
                AuthorBundle.is_full_collection.is_(True),
                AuthorBundle.is_active.is_(True),
            )
        )
        stats = await author_earnings(session, user.id) if own else None
    parts = [
        "<b>👤 ПРОФИЛЬ АВТОРА</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"<b>{escape(profile.nickname)}</b>",
    ]
    if profile.description:
        parts.append(escape(profile.description[:300]))
    parts.append(f"🎬 Опубликовано: <b>{count or 0}</b>")
    parts.append(f"🎁 Доступных наборов: <b>{bundle_count or 0}</b>")
    if own:
        parts.append(f"💰 Заработано: <b>{stats['earned']}</b> CC")
        parts.append(f"📦 Авторских наборов куплено: <b>{stats['bundle_sales']}</b>")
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
    await callback.message.answer(text, reply_markup=profile_keyboard(profile, own=True))
    await callback.answer()


@router.message(F.text.in_(OWN_PROFILE_BUTTON_LABELS))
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
        if (
            getattr(user, "is_anonymous", False)
            or _is_admin_user(user.telegram_id)
            or not profile_is_public(profile)
            or profile.is_hidden
            or user.is_blocked
        ):
            await callback.answer("Профиль ещё не одобрен", show_alert=True)
            return
        bundle_count = await session.scalar(
            select(func.count()).select_from(AuthorBundle).where(
                AuthorBundle.author_id == author_id,
                AuthorBundle.is_full_collection.is_(True),
                AuthorBundle.is_active.is_(True),
            )
        )
        await session.commit()
        text = await public_profile_text(profile, user)
    rows = []
    if bundle_count:
        rows.append([types.InlineKeyboardButton(
            text=f"🎁 Авторские наборы · {bundle_count}",
            callback_data=f"author_bundle:public:{author_id}:0",
        )])
    if profile.allow_contact_purchase and user.username and not getattr(user, "is_anonymous", False) and not _is_admin_user(user.telegram_id):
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
        if not user:
            await message.answer("Сначала откройте /start")
            return
        profile = await get_or_create_profile(session, user)
        await submit_profile_for_moderation(session, profile, nickname=value)
        profile_id = profile.id
        author_name = user.full_name or f"User {user.id}"
        await session.commit()
    await _notify_profile_submission(
        message.bot,
        profile_id=profile_id,
        author_name=author_name,
        changed_field="Никнейм",
    )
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
        profile_id = profile.id
        author_name = user.full_name or f"User {user.id}"
        await session.commit()
    await _notify_profile_submission(
        message.bot,
        profile_id=profile_id,
        author_name=author_name,
        changed_field="Описание",
    )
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
        profile_id = profile.id
        author_name = user.full_name or f"User {user.id}"
        await session.commit()
    await _notify_profile_submission(
        message.bot,
        profile_id=profile_id,
        author_name=author_name,
        changed_field="Фотография",
    )
    await state.clear()
    await message.answer("Фотография отправлена на модерацию.")


@router.callback_query(F.data == "profile_privacy")
async def privacy(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await get_or_create_profile(session, user)
        await session.commit()
    text, keyboard = _privacy_content(profile, user)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


def _privacy_content(profile: CreatorProfile, user: User) -> tuple[str, types.InlineKeyboardMarkup]:
    text = (
        "<b>Настройки приватности</b>\n\n"
        "Анонимность в ленте: "
        + ("<b>включена</b>" if getattr(user, "is_anonymous", False) else "<b>выключена</b>")
        + "\nTelegram-имя и @username не показываются другим пользователям, "
        "если анонимность включена.\n\n"
        "Платное открытие username: "
        + ("<b>включено</b>" if profile.allow_contact_purchase else "<b>выключено</b>")
    )
    rows = [[types.InlineKeyboardButton(
        text="🙈 Выключить анонимность" if getattr(user, "is_anonymous", False) else "🕶 Включить анонимность",
        callback_data="privacy_anonymous_toggle",
    )], [types.InlineKeyboardButton(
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
        if getattr(user, "is_anonymous", False) and not profile.allow_contact_purchase:
            await callback.answer(
                "Сначала выключите анонимность, чтобы разрешить открытие контакта.",
                show_alert=True,
            )
            return
        profile.allow_contact_purchase = not profile.allow_contact_purchase
        enabled = profile.allow_contact_purchase
        await session.commit()
    text, keyboard = _privacy_content(profile, user)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer(
        "Согласие сохранено" if enabled else "Платное раскрытие отключено"
    )


@router.callback_query(F.data == "privacy_anonymous_toggle")
async def privacy_anonymous_toggle(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await get_or_create_profile(session, user)
        getattr(user, "is_anonymous", False) = not getattr(user, "is_anonymous", False)
        if getattr(user, "is_anonymous", False):
            profile.allow_contact_purchase = False
        enabled = getattr(user, "is_anonymous", False)
        await session.commit()
    text, keyboard = _privacy_content(profile, user)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer("Анонимность включена" if enabled else "Анонимность выключена")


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
    status_labels = {
        "approved": "опубликован",
        "pending": "ожидает модерации",
        "rejected": "отклонён",
    }
    category_name = (
        f"{circle.category_record.emoji} {circle.category_record.name}".strip()
        if circle.category_record
        else "Без категории"
    )
    await callback.message.answer(
        f"<b>{escape(circle.title or f'Кружок #{circle.id}')}</b>\n"
        f"Категория: {escape(category_name)}\n"
        f"Стоимость просмотра: <b>1 Circle Coin</b>\n"
        f"Статус: <b>{status_labels.get(circle.status, escape(circle.status))}</b>\n"
        f"Просмотры: <b>{circle.views}</b>"
    )


async def _next_profile_card(
    message: types.Message,
    viewer_telegram_id: int,
) -> bool:
    async with AsyncSessionLocal() as session:
        profile, circle_count, bundle_count = await claim_next_creator_profile(
            session,
            viewer_telegram_id,
        )
        await session.commit()
    if not profile:
        return False

    text = (
        f"<b>👥 АНКЕТА АВТОРА</b>\n"
        f"<b>{escape(profile.nickname)}</b>\n"
        f"{escape(profile.description[:300]) if profile.description else 'Описание не указано'}\n"
        f"🎬 Кружков: <b>{circle_count}</b>"
    )
    text += f"\n🎁 Доступных наборов: <b>{bundle_count or 0}</b>"

    rows = [[
        types.InlineKeyboardButton(text="👤 Профиль", callback_data=f"profile_author:{profile.user_id}"),
        types.InlineKeyboardButton(text="🎁 Наборы", callback_data=f"author_bundle:public:{profile.user_id}"),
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
async def show_profile_feed(message: types.Message):
    shown = await _next_profile_card(message, message.from_user.id)
    if not shown:
        await message.answer("Пока нет новых доступных одобренных анкет.")


@router.callback_query(F.data == "profile_feed:next")
async def next_profile_feed(callback: types.CallbackQuery):
    if not isinstance(callback.message, types.Message):
        await callback.answer("Сообщение анкеты больше недоступно.", show_alert=True)
        return
    shown = await _next_profile_card(callback.message, callback.from_user.id)
    if not shown:
        await callback.answer("Анкеты закончились", show_alert=True)
    else:
        await callback.answer()


@router.callback_query(F.data.startswith(("collection_confirm:", "collection_buy:")))
async def reject_legacy_collection_callbacks(callback: types.CallbackQuery) -> None:
    await callback.answer(
        "Покупка старой общей коллекции отключена. Откройте авторские наборы.",
        show_alert=True,
    )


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
            .returning(ProfileComplaint.id)
        )
        complaint_id = result.scalar_one_or_none()
        if complaint_id is None:
            await callback.answer("Вы уже отправили жалобу на эту анкету", show_alert=True)
            return
        profile_nickname = profile.nickname
        reporter_name = complainer.full_name or f"User {complainer.id}"
        await session.commit()
    await notify_admins(
        callback.bot,
        "<b>⚠️ Новая жалоба на анкету</b>\n"
        f"Жалоба #{complaint_id} · анкета #{profile_id}\n"
        f"Анкета: <b>{escape(profile_nickname)}</b>\n"
        f"Отправитель: {escape(reporter_name)}",
        button_text="⚠️ Открыть жалобы на анкеты",
        callback_data="admin:profile_complaints",
    )
    await callback.answer("Жалоба отправлена", show_alert=True)


@router.callback_query(F.data.startswith("contact_buy:"))
async def buy_contact(callback: types.CallbackQuery):
    author_id = int(callback.data.rsplit(":", 1)[1])
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        target = await session.scalar(select(User).where(User.id == author_id))
        if not target or getattr(target, "is_anonymous", False) or _is_admin_user(target.telegram_id):
            await callback.answer("Автор скрыл Telegram-контакт", show_alert=True)
            return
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
