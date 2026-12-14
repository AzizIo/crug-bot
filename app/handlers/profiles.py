import logging
import os
import re
from datetime import datetime, timezone
from html import escape

from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db import AsyncSessionLocal
from app.handlers.states import CreatorOnboarding, CreatorProfileEdit
from app.models.author_bundle import AuthorBundle
from app.models.creator_profile import CreatorProfile
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.admin_author import get_admin_circle_author_username
from app.services.admin_notifications import notify_admins
from app.utils.callbacks import parse_bounded_int
from app.utils.telegram_ids import parse_telegram_id_list
from app.services.marketplace import (
    author_activity_stats,
    claim_next_creator_profile,
    get_or_create_profile,
    is_public_author,
    purchase_admin_circle_author_contact,
    purchase_contact,
    profile_is_public,
    submit_profile_for_moderation,
    validate_description,
    validate_nickname,
)
router = Router(name="profiles")
logger = logging.getLogger(__name__)
MAX_TELEGRAM_USER_ID = 9_223_372_036_854_775_807


def _is_admin_user(telegram_id: int) -> bool:
    return telegram_id in parse_telegram_id_list(os.getenv("ADMIN_IDS", ""))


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


def _profile_setup_complete(profile: CreatorProfile | None) -> bool:
    """A creator profile becomes manageable only after the full onboarding is submitted."""
    return bool(
        profile
        and (
            getattr(profile, "moderation_status", None) in {"pending", "approved"}
            or getattr(profile, "has_approved_version", False)
        )
    )


async def _find_creator_profile(session, user: User) -> CreatorProfile | None:
    # Lock the stable parent row before reading the optional profile row. This
    # preserves serialization for concurrent privacy updates without creating
    # a draft profile as a side effect of opening settings.
    locked_user = await session.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_user is None:
        return None
    return await session.scalar(
        select(CreatorProfile)
        .where(CreatorProfile.user_id == locked_user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def profile_keyboard(
    profile: CreatorProfile,
    own: bool = False,
    *,
    is_admin: bool = False,
    has_withdrawable_balance: bool = False,
) -> types.InlineKeyboardMarkup:
    rows = []
    if own and is_admin:
        rows.append([
            types.InlineKeyboardButton(
                text="🛡 Админ-панель",
                callback_data="admin:main",
            )
        ])
    elif own:
        rows.append([
            types.InlineKeyboardButton(
                text="📝 Анкета автора",
                callback_data="profile_manage",
            ),
            types.InlineKeyboardButton(
                text="🔐 Приватность",
                callback_data="profile_privacy",
            ),
        ])
        if getattr(profile, "moderation_status", None) == "approved" and bool(getattr(profile, "has_approved_version", False)):
            rows.extend([
                [types.InlineKeyboardButton(text="🎁 Мои наборы", callback_data="author_bundle:list")],
                [types.InlineKeyboardButton(text="💰 Финансы автора", callback_data="creator:finance:open")],
                [
                    types.InlineKeyboardButton(text="🎬 Мои кружки", callback_data="profile_mycircles"),
                    types.InlineKeyboardButton(text="➕ Загрузить", callback_data="publish:start"),
                ],
            ])
    rows.append([types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def own_profile_keyboard(
    user: User,
    profile: CreatorProfile | None = None,
) -> types.InlineKeyboardMarkup:
    """Inline author entry shown inside My Profile, never in the persistent menu."""
    if _is_admin_user(user.telegram_id):
        rows = [[
            types.InlineKeyboardButton(
                text="🛡 Админ-панель",
                callback_data="admin:main",
            )
        ]]
    elif _profile_setup_complete(profile):
        return profile_keyboard(
            profile,
            own=True,
            is_admin=False,
            has_withdrawable_balance=getattr(user, "withdrawable_balance", 0) > 0,
        )
    else:
        rows = [[
            types.InlineKeyboardButton(
                text="🌟 Стать автором",
                callback_data="creator:onboarding",
            )
        ]]
        rows.append([
            types.InlineKeyboardButton(
                text="🔐 Приватность",
                callback_data="profile_privacy",
            )
        ])
    rows.append([types.InlineKeyboardButton(
        text="🏠 Главное меню",
        callback_data="menu",
    )])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def profile_manage_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(text="✏️ Никнейм", callback_data="profile_edit:nickname"),
            types.InlineKeyboardButton(text="📝 Описание", callback_data="profile_edit:description"),
        ],
        [
            types.InlineKeyboardButton(text="📷 Фотография", callback_data="profile_edit:photo"),
            types.InlineKeyboardButton(text="🔐 Приватность", callback_data="profile_privacy"),
        ],
        [types.InlineKeyboardButton(text="◀️ Назад в профиль", callback_data="profile_manage:back")],
    ])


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
        stats = await author_activity_stats(session, user.id) if own else None
    parts = [
        "<b>👤 ПРОФИЛЬ АВТОРА</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"✨ <b>{escape(profile.nickname)}</b>",
    ]
    if profile.description:
        parts.append(escape(profile.description[:300]))
    parts.extend([
        "━━━━━━━━━━━━━━━━━━",
        "📊 <b>СТАТИСТИКА</b>",
        f"🎬 Опубликовано: <b>{count or 0}</b>",
        f"🎁 Доступных наборов: <b>{bundle_count or 0}</b>",
    ])
    if own:
        parts.extend([
            "━━━━━━━━━━━━━━━━━━",
            "💼 <b>АКТИВНОСТЬ АВТОРА</b>",
            f"📦 Покупок наборов: <b>{stats['bundle_sales']}</b>",
            f"🔓 Открытий контакта: <b>{stats['contact_sales']}</b>",
            "🎁 За каждый одобренный кружок начисляется разовый бонус 6 CC.",
        ])
        from app.services.creator_revenue import creator_share_percent
        from app.services.payouts import creator_earnings_enabled
        if creator_earnings_enabled():
            parts.append(
                f"💡 Ваша доля — {creator_share_percent()}% с оплаченной части просмотров, наборов и открытий контакта. Бонусные CC не формируют выводимый доход. Подробности и вывод Stars — в разделе «Финансы автора»."
            )
        else:
            parts.append(
                "💡 Учёт доли автора подготовлен, но начисления в этом окружении пока выключены. Подробности — в разделе «Финансы автора»."
            )
        if getattr(user, "withdrawable_balance", 0) > 0:
            parts.append(
                f"💼 Старый баланс VC сохранён: <b>{user.withdrawable_balance} VC</b>. "
                "Старый баланс VC хранится отдельно и не конвертируется в Stars."
            )
        if profile.moderation_status == "pending":
            parts.append("⏳ Изменения профиля отправлены на модерацию.")
        elif profile.moderation_status in {"draft", "rejected"}:
            parts.append("📝 Профиль не опубликован. Отправьте изменения на модерацию.")
    return "\n".join(parts)


@router.callback_query(F.data == "profile_manage")
async def open_profile_manage(callback: types.CallbackQuery):
    if _is_admin_user(callback.from_user.id):
        await callback.answer(
            "Анкета администратора всегда анонимна. Используйте админ-панель.",
            show_alert=True,
        )
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        profile = await _find_creator_profile(session, user) if user else None
    if not user or not _profile_setup_complete(profile):
        await callback.answer("Сначала завершите создание анкеты", show_alert=True)
        if user:
            await _send_creator_intro(callback.message, callback.from_user.id)
        return
    await callback.message.edit_reply_markup(reply_markup=profile_manage_keyboard())
    await callback.answer()


@router.callback_query(F.data == "profile_manage:back")
async def close_profile_manage(callback: types.CallbackQuery):
    if _is_admin_user(callback.from_user.id):
        await callback.answer(
            "Анкета администратора всегда анонимна. Используйте админ-панель.",
            show_alert=True,
        )
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Профиль не найден", show_alert=True)
            return
        profile = await _find_creator_profile(session, user)
    if not _profile_setup_complete(profile):
        await callback.answer("Сначала завершите создание анкеты", show_alert=True)
        await _send_creator_intro(callback.message, callback.from_user.id)
        return
    await callback.message.edit_reply_markup(reply_markup=profile_keyboard(
        profile,
        own=True,
        is_admin=_is_admin_user(user.telegram_id),
        has_withdrawable_balance=getattr(user, "withdrawable_balance", 0) > 0,
    ))
    await callback.answer()


@router.callback_query(F.data == "profile")
async def show_own_profile(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await _find_creator_profile(session, user)
        text, keyboard = await _own_profile_presentation(session, user, profile)
    await callback.message.answer(text, reply_markup=keyboard)
    await callback.answer()


@router.message(F.text.in_(OWN_PROFILE_BUTTON_LABELS))
async def show_own_profile_message(message: types.Message):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("Сначала откройте /start")
            return
        profile = await _find_creator_profile(session, user)
        text, keyboard = await _own_profile_presentation(session, user, profile)
    await message.answer(text, reply_markup=keyboard)


async def _send_public_profile_card(
    message: types.Message,
    profile: CreatorProfile,
    text: str,
    keyboard: types.InlineKeyboardMarkup,
) -> None:
    """Show the approved author photo when available, with a text-only fallback."""
    photo_file_id = (getattr(profile, "photo_file_id", None) or "").strip()
    if photo_file_id:
        try:
            await message.answer_photo(
                photo=photo_file_id,
                caption=text,
                reply_markup=keyboard,
            )
            return
        except TelegramBadRequest:
            # Old/bot-migrated Telegram file IDs must not make the public profile
            # inaccessible. The stored profile data and purchase buttons remain.
            logger.warning(
                "Could not render public creator profile photo profile_id=%s",
                getattr(profile, "id", None),
                exc_info=True,
            )
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("profile_author:"))
async def show_public_profile(callback: types.CallbackQuery):
    parts = (callback.data or "").split(":")
    author_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 2 and parts[0] == "profile_author"
        else None
    )
    if author_id is None:
        await callback.answer("Автор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.id == author_id))
        if not user:
            await callback.answer("Автор не найден", show_alert=True)
            return
        if _is_admin_user(getattr(user, "telegram_id", 0)):
            await callback.answer("Пользователь анонимен", show_alert=True)
            return
        if getattr(user, "is_anonymous", False):
            await callback.answer("Пользователь анонимен", show_alert=True)
            return
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == user.id)
        )
        if not profile:
            await callback.answer("Профиль ещё не одобрен", show_alert=True)
            return
        if profile.is_hidden:
            await callback.answer("Пользователь анонимен", show_alert=True)
            return
        if not profile_is_public(profile) or user.is_blocked:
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
    await _send_public_profile_card(
        callback.message,
        profile,
        text,
        types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("profile_edit:"))
async def begin_profile_edit(callback: types.CallbackQuery, state: FSMContext):
    if _is_admin_user(callback.from_user.id):
        await callback.answer(
            "Публичная анкета администратора недоступна.",
            show_alert=True,
        )
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        profile = await _find_creator_profile(session, user) if user else None
    if not user or not _profile_setup_complete(profile):
        await callback.answer("Сначала завершите создание анкеты", show_alert=True)
        return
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
        profile = await _find_creator_profile(session, user)
        if not _profile_setup_complete(profile):
            await state.clear()
            await message.answer("Сначала завершите создание анкеты.")
            return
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
        profile = await _find_creator_profile(session, user)
        if not _profile_setup_complete(profile):
            await state.clear()
            await message.answer("Сначала завершите создание анкеты.")
            return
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
        profile = await _find_creator_profile(session, user)
        if not _profile_setup_complete(profile):
            await state.clear()
            await message.answer("Сначала завершите создание анкеты.")
            return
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
        profile = await _find_creator_profile(session, user)
    text, keyboard = _privacy_content(profile, user)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


def _privacy_content(
    profile: CreatorProfile | None,
    user: User,
) -> tuple[str, types.InlineKeyboardMarkup]:
    is_admin = _is_admin_user(getattr(user, "telegram_id", 0))
    profile_ready = _profile_setup_complete(profile)
    is_anonymous = is_admin or bool(getattr(user, "is_anonymous", False))
    is_hidden = is_admin or bool(getattr(profile, "is_hidden", False))
    contact_enabled = is_admin or bool(getattr(profile, "allow_contact_purchase", False))
    username = (getattr(user, "username", None) or "").strip().lstrip("@")
    username_available = bool(re.fullmatch(r"[A-Za-z0-9_]{5,32}", username))
    contact_status = (
        "<b>включена</b>"
        if contact_enabled and (is_admin or username_available)
        else (
            "<b>включена, но нет действующего @username</b>"
            if contact_enabled
            else "<b>выключена</b>"
        )
    )
    if is_admin:
        profile_status = "<b>скрыта (для других вы анонимны)</b>"
    elif profile is None:
        profile_status = "<b>не создана</b>"
    elif not profile_ready:
        profile_status = "<b>ещё не опубликована</b>"
    else:
        profile_status = (
            "<b>скрыта (для других вы анонимны)</b>"
            if is_hidden
            else "<b>видна</b>"
        )

    text = (
        "<b>🔐 НАСТРОЙКИ ПРИВАТНОСТИ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "👤 <b>АККАУНТ</b>\n"
        + ("Анонимность в ленте: <b>включена</b>" if is_anonymous else "Анонимность в ленте: <b>выключена</b>")
        + "\nTelegram-имя и @username скрыты в ленте, когда анонимность включена.\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📝 <b>АНКЕТА АВТОРА</b>\n"
        + f"Анкета автора: {profile_status}\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🔓 <b>ПРОДАЖА КОНТАКТА</b>\n"
        + (
            f"Продажа контакта: {contact_status}"
            if profile_ready or is_admin
            else "Продажа контакта: <b>недоступна без анкеты автора</b>"
        )
        + "\n\n💡 Анонимность аккаунта, видимость анкеты и согласие на открытие "
        "контакта — три независимые настройки."
    )

    rows = []
    if not is_admin:
        if profile_ready:
            rows.append([types.InlineKeyboardButton(
                text="👁️ Включить анкету" if is_hidden else "🙈 Отключить анкету",
                callback_data=f"privacy_profile_set:{0 if is_hidden else 1}",
            )])
        rows.append([types.InlineKeyboardButton(
            text="🙈 Выключить анонимность аккаунта" if is_anonymous else "🕶 Включить анонимность аккаунта",
            callback_data=f"privacy_anonymous_set:{0 if is_anonymous else 1}",
        )])
        if profile_ready:
            rows.append([types.InlineKeyboardButton(
                text="Отключить продажу контакта" if contact_enabled else "💰 Включить продажу контакта",
                callback_data=f"privacy_contact_set:{0 if contact_enabled else 1}",
            )])
    else:
        text += "\n\nАнкета администратора всегда анонимна. Контакт админских кружков доступен только через отдельное платное раскрытие."
    rows.append([types.InlineKeyboardButton(text="◀️ Назад", callback_data="profile")])
    return text, types.InlineKeyboardMarkup(inline_keyboard=rows)


async def _save_privacy_settings(
    callback: types.CallbackQuery,
    *,
    is_anonymous: bool | None = None,
    contact_enabled: bool | None = None,
) -> None:
    if is_anonymous is None and contact_enabled is None:
        await callback.answer("Настройка не выбрана", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await _find_creator_profile(session, user)
        if contact_enabled is not None and not _profile_setup_complete(profile):
            await callback.answer("Сначала завершите создание анкеты автора", show_alert=True)
            return
        if _is_admin_user(user.telegram_id):
            user.is_anonymous = True
            if profile is not None:
                profile.is_hidden = True
                profile.allow_contact_purchase = True
            await session.commit()
            await callback.answer("Настройки анкеты администратора фиксированы", show_alert=True)
            text, keyboard = _privacy_content(profile, user)
            await callback.message.edit_text(text, reply_markup=keyboard)
            return
        if contact_enabled is not None:
            if contact_enabled and not re.fullmatch(
                r"[A-Za-z0-9_]{5,32}",
                (user.username or "").strip().lstrip("@"),
            ):
                await callback.answer(
                    "Чтобы продавать контакт, добавьте действующий Telegram @username в настройки Telegram.",
                    show_alert=True,
                )
                return
            profile.allow_contact_purchase = contact_enabled
        if is_anonymous is not None:
            user.is_anonymous = is_anonymous
        await session.commit()
    text, keyboard = _privacy_content(profile, user)
    await callback.message.edit_text(text, reply_markup=keyboard)
    if is_anonymous is not None:
        await callback.answer(
            "Анонимность включена" if is_anonymous else "Анонимность выключена"
        )
    else:
        await callback.answer(
            "Согласие сохранено" if contact_enabled else "Платное раскрытие отключено"
        )


@router.callback_query(F.data.startswith("privacy_profile_set:"))
async def set_privacy_profile_visibility(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or parts[1] not in {"0", "1"}:
        await callback.answer("Некорректная настройка анкеты", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Пользователь не найден", show_alert=True)
            return
        profile = await _find_creator_profile(session, user)
        if not _profile_setup_complete(profile):
            await callback.answer("Сначала завершите создание анкеты", show_alert=True)
            return
        if _is_admin_user(user.telegram_id):
            user.is_anonymous = True
            profile.is_hidden = True
            profile.allow_contact_purchase = True
            await session.commit()
            await callback.answer("Анкета администратора всегда анонимна", show_alert=True)
            text, keyboard = _privacy_content(profile, user)
            await callback.message.edit_text(text, reply_markup=keyboard)
            return
        profile.is_hidden = parts[1] == "1"
        await session.commit()
    text, keyboard = _privacy_content(profile, user)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer("Анкета отключена — для других вы анонимны" if profile.is_hidden else "Анкета снова видна")


@router.callback_query(F.data.startswith("privacy_contact_set:"))
async def set_privacy_contact(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or parts[1] not in {"0", "1"}:
        await callback.answer("Некорректная настройка приватности", show_alert=True)
        return
    await _save_privacy_settings(callback, contact_enabled=parts[1] == "1")


@router.callback_query(F.data.startswith("privacy_anonymous_set:"))
async def set_privacy_anonymous(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 2 or parts[1] not in {"0", "1"}:
        await callback.answer("Некорректная настройка приватности", show_alert=True)
        return
    await _save_privacy_settings(callback, is_anonymous=parts[1] == "1")


@router.callback_query(F.data == "privacy_contact_toggle")
async def privacy_toggle(callback: types.CallbackQuery) -> None:
    # Old keyboards only requested a toggle; replaying them must not reverse consent.
    await privacy(callback)


@router.callback_query(F.data == "privacy_anonymous_toggle")
async def privacy_anonymous_toggle_legacy(callback: types.CallbackQuery) -> None:
    # Old keyboards only requested a toggle; replaying them must not reverse privacy.
    await privacy(callback)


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
        "<b>🎬 МОИ КРУЖКИ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        + (
            f"📊 Показано публикаций: {len(circles)}."
            if circles
            else "🎬 Вы ещё не загружали кружки. Начните с кнопки «Загрузить» в профиле автора."
        ),
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("profile_my_circle:"))
async def show_my_circle(callback: types.CallbackQuery):
    parts = (callback.data or "").split(":")
    circle_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 2 and parts[0] == "profile_my_circle"
        else None
    )
    if circle_id is None:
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
                VideoCircle.id == circle_id,
                VideoCircle.author_id == user.id,
            )
        )
        if not circle:
            await callback.answer("Кружок не найден", show_alert=True)
            return
    await callback.answer()
    await callback.message.answer_video_note(
        circle.file_id,
        protect_content=True,
    )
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
        f"<b>🎬 {escape(circle.title or f'КРУЖОК #{circle.id}')}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🏷 <b>Категория:</b> {escape(category_name)}\n"
        f"💰 <b>Просмотр:</b> 1 CC\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Статус:</b> {status_labels.get(circle.status, escape(circle.status))}\n"
        f"👁 <b>Просмотры:</b> {circle.views}"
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
        "<b>👥 АНКЕТА АВТОРА</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"✨ <b>{escape(profile.nickname)}</b>\n"
        f"{escape(profile.description[:300]) if profile.description else 'Описание не указано'}\n"
        "━━━━━━━━━━━━━━━━━━\n"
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
    parts = (callback.data or "").split(":")
    profile_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 2 and parts[0] == "profile_complain"
        else None
    )
    if profile_id is None:
        await callback.answer("Анкета не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        complainer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not complainer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.id == profile_id)
        )
        profile_author = (
            await session.scalar(select(User).where(User.id == profile.user_id))
            if profile
            else None
        )
        if (
            not profile
            or not is_public_author(profile_author)
            or profile.user_id == complainer.id
            or not profile_is_public(profile)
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



@router.callback_query(F.data.startswith("admin_contact_buy:"))
async def buy_admin_circle_author_contact(callback: types.CallbackQuery) -> None:
    """Show an explicit confirmation before charging for an admin-circle reveal."""
    try:
        await _show_admin_circle_author_confirmation(callback)
    except Exception:
        logger.exception(
            "Unexpected admin circle author confirmation failure",
            extra={"telegram_user_id": callback.from_user.id, "callback_data": callback.data},
        )
        await callback.answer(
            "Не удалось подготовить покупку. Попробуйте ещё раз.",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("admin_contact_confirm:"))
async def confirm_admin_circle_author_contact(callback: types.CallbackQuery) -> None:
    try:
        await _buy_admin_circle_author_contact(callback)
    except Exception:
        logger.exception(
            "Unexpected admin circle author reveal failure",
            extra={"telegram_user_id": callback.from_user.id, "callback_data": callback.data},
        )
        try:
            await callback.answer(
                "Не удалось открыть автора из-за технической ошибки. Попробуйте ещё раз.",
                show_alert=True,
            )
        except Exception:
            logger.exception("Could not acknowledge admin author reveal failure")


@router.callback_query(F.data.startswith("admin_contact_cancel:"))
async def cancel_admin_circle_author_contact(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    requester_id = (
        parse_bounded_int(parts[2], minimum=1, maximum=MAX_TELEGRAM_USER_ID)
        if len(parts) == 3 and parts[0] == "admin_contact_cancel"
        else None
    )
    if requester_id != callback.from_user.id:
        await callback.answer("Эта кнопка предназначена другому пользователю", show_alert=True)
        return
    await callback.answer("Покупка отменена")
    if isinstance(callback.message, types.Message):
        await callback.message.edit_reply_markup(reply_markup=None)


async def _show_admin_circle_author_confirmation(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    circle_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 2 and parts[0] == "admin_contact_buy"
        else None
    )
    if circle_id is None:
        await callback.answer("Кружок не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not buyer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        circle = await session.scalar(select(VideoCircle).where(
            VideoCircle.id == circle_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        ))
        if not circle:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return
        uploader = await session.scalar(select(User).where(User.id == circle.author_id))
        is_admin_circle = bool(
            getattr(circle, "is_anonymous", False)
            or (uploader and _is_admin_user(uploader.telegram_id))
        )
        if not is_admin_circle or not uploader:
            await callback.answer(
                "Раскрытие доступно только для кружков, загруженных администратором",
                show_alert=True,
            )
            return
        username = await get_admin_circle_author_username(session)
        if not username:
            await callback.answer("Автор админских кружков пока не указан", show_alert=True)
            return
    keyboard = types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="✅ Подтвердить · 30 CC", callback_data=f"admin_contact_confirm:{circle_id}:{callback.from_user.id}")],
        [types.InlineKeyboardButton(text="✖️ Отмена", callback_data=f"admin_contact_cancel:{circle_id}:{callback.from_user.id}")],
    ])
    await callback.answer()
    await callback.message.answer(
        "<b>🔓 Подтвердите раскрытие автора</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "💰 Стоимость: <b>30 CC</b>\n"
        "Средства спишутся только после подтверждения.\n\n"
        "✅ Если вы уже открывали автора этого кружка, повторно платить не придётся.",
        reply_markup=keyboard,
    )


async def _buy_admin_circle_author_contact(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    requester_id = (
        parse_bounded_int(parts[2], minimum=1, maximum=MAX_TELEGRAM_USER_ID)
        if len(parts) == 3 and parts[0] == "admin_contact_confirm"
        else None
    )
    circle_id = (
        parse_bounded_int(parts[1], minimum=1)
        if requester_id == callback.from_user.id
        else None
    )
    if circle_id is None:
        await callback.answer("Эта кнопка предназначена другому пользователю или устарела", show_alert=True)
        return

    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not buyer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        circle = await session.scalar(select(VideoCircle).where(
            VideoCircle.id == circle_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        ))
        if not circle:
            await callback.answer("Кружок больше недоступен", show_alert=True)
            return
        uploader = await session.scalar(select(User).where(User.id == circle.author_id))
        is_admin_circle = bool(
            getattr(circle, "is_anonymous", False)
            or (uploader and _is_admin_user(uploader.telegram_id))
        )
        if not is_admin_circle or not uploader:
            await callback.answer(
                "Раскрытие доступно только для кружков, загруженных администратором",
                show_alert=True,
            )
            return
        username = await get_admin_circle_author_username(session)
        if not username:
            await callback.answer("Автор админских кружков пока не указан", show_alert=True)
            return
        try:
            purchase, username, created = await purchase_admin_circle_author_contact(
                session, buyer, uploader.id, circle.id, username
            )
            await session.commit()
        except (ValueError, AttributeError) as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return

    payment_note = (
        f"💰 Списано: <b>{purchase.amount}</b> CC\n"
        f"👛 Новый баланс: <b>{buyer.balance}</b> CC"
        if created
        else "✅ Вы уже открывали автора этого кружка. Повторного списания не было."
    )
    await callback.answer("Автор открыт")
    await callback.message.answer(
        "<b>🔓 АВТОР ОТКРЫТ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 <b>@{escape(username)}</b>\n"
        f"https://t.me/{escape(username)}\n\n"
        f"{payment_note}"
    )


@router.callback_query(F.data.startswith("contact_buy:"))
async def buy_contact(callback: types.CallbackQuery):
    parts = (callback.data or "").split(":")
    author_id = (
        parse_bounded_int(parts[1], minimum=1)
        if len(parts) == 2 and parts[0] == "contact_buy"
        else None
    )
    if author_id is None:
        await callback.answer("Автор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not buyer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            purchase, username, created = await purchase_contact(session, buyer, author_id)
            await session.commit()
        except (ValueError, AttributeError) as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    payment_note = (
        f"💰 Списано: <b>{purchase.amount}</b> CC\n"
        f"👛 Новый баланс: <b>{buyer.balance}</b> CC"
        if created
        else "✅ Вы уже открывали этот контакт. Повторное списание не требуется."
    )
    await callback.message.answer(
        "<b>🔓 КОНТАКТ ОТКРЫТ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 <b>@{escape(username)}</b>\n"
        f"https://t.me/{escape(username)}\n\n"
        f"{payment_note}"
    )
    await callback.answer("Контакт открыт")


LEGACY_CREATOR_PAYOUT_COPY = (
    "Доля автора — <b>40% по умолчанию</b> от Stars-себестоимости оплаченных просмотров, "
    "наборов и открытий контакта. Бонусные и промо-CC не создают выводимый доход.\n"
    "Старый баланс VC сохраняется отдельно. Доступность автоматического вывода "
    "зависит от платёжного партнёра."
)
CREATOR_PAYOUT_COPY = (
    "Автору начисляется <b>40%</b> с платных просмотров, наборов и открытий контакта. "
    "Бонусные и промо-CC не учитываются. Вывод доступен от <b>200 Stars</b>; "
    "сейчас Stars переводятся вручную после заявки."
)


CREATOR_INTRO_TEXT = (
    "<b>🌟 Стань автором KRUGIO</b>\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "🎬 <b>Создавай и публикуй</b>\n"
    "Загружай кружки, проходи модерацию и собирай свою полную коллекцию. "
    "После одобрения видео появится в общей ленте. Цена набора — на твой выбор.\n\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "🎁 <b>Награда за публикации</b>\n"
    "За каждый одобренный кружок начисляется разовый бонус 6 CC "
    "(<b>+6 CC к балансу</b>).\n\n"
    "💸 <b>Доля с покупок</b>\n"
    f"{CREATOR_PAYOUT_COPY}\n\n"
    "━━━━━━━━━━━━━━━━━━\n"
    "🛡 <b>Правила публикации</b>\n"
    "Все публикации проходят модерацию. Запрещены незаконный контент, насилие "
    "и материалы с несовершеннолетними."
)


def creator_intro_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="🚀 Начать создание анкеты",
            callback_data="creator:onboarding:agree",
        )],
        [types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")],
    ])


async def _basic_profile_stats_text(session, user: User) -> str:
    """Compact private stats shown before creator onboarding as well as after it."""
    approved_filter = (
        VideoCircle.author_id == user.id,
        VideoCircle.status == "approved",
        VideoCircle.is_moderated.is_(True),
    )
    circle_count = await session.scalar(
        select(func.count()).select_from(VideoCircle).where(*approved_filter)
    )
    views = await session.scalar(
        select(func.coalesce(func.sum(VideoCircle.views), 0)).where(*approved_filter)
    )
    likes = await session.scalar(
        select(func.coalesce(func.sum(VideoCircle.likes), 0)).where(*approved_filter)
    )
    dislikes = await session.scalar(
        select(func.coalesce(func.sum(VideoCircle.dislikes), 0)).where(*approved_filter)
    )
    return (
        "<b>👤 МОЙ ПРОФИЛЬ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "<b>📊 Ваша статистика</b>\n"
        f"🎬 Одобрено кружков: <b>{circle_count or 0}</b>\n"
        f"👁 Просмотров: <b>{views or 0}</b>\n"
        f"❤️ Лайки: <b>{likes or 0}</b> / 👎 <b>{dislikes or 0}</b>\n"
        f"💰 Баланс: <b>{user.balance} CC</b>\n"
        f"⭐ Premium: <b>{'активен' if user.premium_until and user.premium_until > datetime.now(timezone.utc) else 'нет'}</b>"
    )


async def _send_creator_intro(message: types.Message, telegram_id: int) -> None:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            await message.answer("Сначала откройте /start.")
            return
        profile = await _find_creator_profile(session, user)
        status = profile.moderation_status if profile else None
    if _is_admin_user(telegram_id):
        await message.answer(
            "🕶 Анкета администратора всегда анонимна. Для публикации используйте доверенный импорт в админ-панели.",
            reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
                types.InlineKeyboardButton(
                    text="🛡 Админ-панель",
                    callback_data="admin:main",
                )
            ]]),
        )
        return
    if status == "pending":
        await message.answer("⏳ Ваша анкета уже отправлена на модерацию. Дождитесь решения.")
        return
    if status == "approved":
        await message.answer(
            "✅ Вы уже стали автором. Откройте «Мой профиль», чтобы управлять анкетой и кружками."
        )
        return
    await message.answer(
        CREATOR_INTRO_TEXT,
        reply_markup=creator_intro_keyboard(),
    )


async def _own_profile_presentation(
    session,
    user: User,
    profile: CreatorProfile | None,
) -> tuple[str, types.InlineKeyboardMarkup]:
    if _profile_setup_complete(profile):
        return (
            await public_profile_text(profile, user, own=True),
            own_profile_keyboard(user, profile),
        )

    text = await _basic_profile_stats_text(session, user)
    if profile and profile.moderation_status == "rejected":
        text += "\n\nАнкета была отклонена. Нажмите кнопку ниже, чтобы начать заполнение заново."
    return text, own_profile_keyboard(user, profile)


@router.message(F.text.func(lambda value: isinstance(value, str) and value.strip() in {"💸 Стать автором", "🌟 Анкета автора"}))
async def creator_onboarding_entry(message: types.Message, state: FSMContext) -> None:
    await state.clear()
    await _send_creator_intro(message, message.from_user.id)


@router.callback_query(F.data == "creator:onboarding")
async def creator_onboarding_entry_callback(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await _send_creator_intro(callback.message, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data == "creator:onboarding:agree")
async def creator_onboarding_agree(callback: types.CallbackQuery, state: FSMContext) -> None:
    if _is_admin_user(callback.from_user.id):
        await state.clear()
        await callback.answer(
            "Анкета администратора всегда анонимна. Используйте доверенный импорт.",
            show_alert=True,
        )
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        profile = await _find_creator_profile(session, user)
        if profile and profile.moderation_status == "pending":
            await callback.answer("Анкета уже находится на модерации.", show_alert=True)
            return
        if profile and profile.moderation_status == "approved":
            await callback.answer("Вы уже стали автором.", show_alert=True)
            return
    await state.clear()
    await state.set_state(CreatorOnboarding.photo)
    await callback.message.answer(
        "<b>📷 Шаг 1 из 4 · Фотография</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Отправьте фотографию, которая будет отображаться в вашей анкете."
    )
    await callback.answer()


@router.message(CreatorOnboarding.photo, F.photo)
async def creator_onboarding_photo(message: types.Message, state: FSMContext) -> None:
    await state.update_data(creator_photo_file_id=message.photo[-1].file_id)
    await state.set_state(CreatorOnboarding.description)
    await message.answer(
        "<b>📝 Шаг 2 из 4 · Описание</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Расскажите о себе и своих кружках.\n"
        "До 300 символов. Ссылки запрещены."
    )


@router.message(CreatorOnboarding.photo)
async def creator_onboarding_require_photo(message: types.Message) -> None:
    await message.answer("Пожалуйста, отправьте именно фотографию профиля.")


@router.message(CreatorOnboarding.description, F.text)
async def creator_onboarding_description(message: types.Message, state: FSMContext) -> None:
    try:
        value = validate_description(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    if not value:
        await message.answer("Описание не должно быть пустым. Напишите пару предложений о себе.")
        return
    await state.update_data(creator_description=value)
    await state.set_state(CreatorOnboarding.nickname)
    await message.answer(
        "<b>👤 Шаг 3 из 4 · Имя автора</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Придумайте имя, которое увидят другие пользователи.\n"
        "От 2 до 32 символов."
    )


@router.message(CreatorOnboarding.description)
async def creator_onboarding_require_description(message: types.Message) -> None:
    await message.answer("Отправьте описание обычным текстовым сообщением.")


@router.message(CreatorOnboarding.nickname, F.text)
async def creator_onboarding_nickname(message: types.Message, state: FSMContext) -> None:
    try:
        nickname = validate_nickname(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(creator_nickname=nickname)
    await state.set_state(CreatorOnboarding.price)
    await message.answer(
        "<b>💰 Шаг 4 из 4 · Цена коллекции</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Укажите стоимость всех одобренных кружков в CC.\n"
        "📊 Введите целое число от 0 до 2 147 483 647.\n"
        "🎁 Ноль означает, что коллекция будет бесплатной."
    )


@router.message(CreatorOnboarding.price, F.text)
async def creator_onboarding_price(message: types.Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    price = parse_bounded_int(raw, minimum=0)
    if price is None:
        if raw and raw.isascii() and raw.isdecimal():
            await message.answer("Максимальная цена — 2147483647 CC.")
        else:
            await message.answer("Цена должна быть целым неотрицательным числом.")
        return
    data = await state.get_data()
    photo_file_id = data.get("creator_photo_file_id")
    description = data.get("creator_description")
    nickname = data.get("creator_nickname")
    if (
        not isinstance(photo_file_id, str)
        or not photo_file_id
        or not isinstance(description, str)
        or not isinstance(nickname, str)
    ):
        await state.clear()
        await message.answer("Анкета устарела. Начните настройку заново: «💸 Стать автором».")
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await state.clear()
            await message.answer("Сначала откройте /start.")
            return
        if _is_admin_user(user.telegram_id):
            await state.clear()
            await message.answer(
                "Анкета администратора всегда анонимна. Используйте доверенный импорт."
            )
            return
        profile = await get_or_create_profile(session, user)
        if profile.moderation_status in {"pending", "approved"}:
            await state.clear()
            await message.answer("Анкета уже отправлена или профиль уже одобрен.")
            return
        await submit_profile_for_moderation(
            session,
            profile,
            nickname=nickname,
            description=description,
            photo_file_id=photo_file_id,
            collection_price=price,
        )
        profile_id = profile.id
        author_name = user.full_name or f"User {user.id}"
        await session.commit()
    await _notify_profile_submission(
        message.bot,
        profile_id=profile_id,
        author_name=author_name,
        changed_field="Полная анкета автора: фото, описание, никнейм и цена набора",
    )
    await state.clear()
    await message.answer(
        "<b>🎉 АНКЕТА ОТПРАВЛЕНА НА МОДЕРАЦИЮ!</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "📷 Фото, описание, имя автора и цена коллекции отправлены вместе.\n"
        "⏳ После проверки вы получите уведомление."
    )


@router.message(CreatorOnboarding.price)
async def creator_onboarding_require_price(message: types.Message) -> None:
    await message.answer("Отправьте цену обычным текстом — целым числом CC.")


@router.message(CreatorOnboarding.nickname)
async def creator_onboarding_require_nickname(message: types.Message) -> None:
    await message.answer("Отправьте никнейм обычным текстовым сообщением.")
