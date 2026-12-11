from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.handlers.states import PublishCircle
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.admin_notifications import notify_admins
from app.services.marketplace import get_or_create_profile
from app.utils.callbacks import parse_bounded_int
from app.utils.ui import back_menu

router = Router(name="publish")
FIXED_CIRCLE_VIEW_PRICE_CC = 1
CREATOR_APPROVAL_REWARD_CC = 6


def _confirm_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="✅ Отправить на модерацию",
            callback_data="publish:confirm",
        )],
        [types.InlineKeyboardButton(text="❌ Отмена", callback_data="publish:cancel")],
    ])


def _metadata_skip_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[[
        types.InlineKeyboardButton(
            text="Пропустить описание",
            callback_data="publish:metadata:skip",
        )
    ]])


def _parse_metadata(text: str) -> tuple[str | None, str | None] | None:
    value = text.strip()
    if not value:
        return None

    title: str | None = None
    description = value
    first_line, separator, remainder = value.partition("\n")
    title_prefix = "заголовок:"
    if first_line.casefold().startswith(title_prefix):
        title = first_line[len(title_prefix) :].strip() or None
        description = remainder.strip() if separator else ""
        if description.casefold().startswith("описание:"):
            description = description[len("описание:") :].strip()
    elif description.casefold().startswith("описание:"):
        description = description[len("описание:") :].strip()

    if title is not None and len(title) > 128:
        return None
    if len(description) > 512:
        return None
    return title, description or None


def _onboarding_text() -> str:
    return (
        "<b>🎬 Загрузка кружка · 1/2</b>\n\n"
        "За каждый кружок, который пройдёт модерацию, ты получишь "
        f"<b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>. "
        "Награда начисляется один раз после одобрения.\n\n"
        "Сначала отправь заголовок и описание (это необязательно), "
        "затем — видеокружок. Категорию выберут зрители после просмотра."
    )


async def _start_publication(state: FSMContext, telegram_id: int) -> None:
    await state.clear()
    await state.update_data(publish_owner_id=telegram_id)
    await state.set_state(PublishCircle.waiting_for_metadata)


@router.callback_query(F.data == "publish:start")
async def publish_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _start_publication(state, callback.from_user.id)
    await callback.message.edit_text(
        _onboarding_text(),
        reply_markup=_metadata_skip_keyboard(),
    )
    await callback.answer()


@router.message(F.text.in_({"➕ Загрузить кружок", "Публикация", "📹 Публикация"}))
async def publish_from_keyboard(message: types.Message, state: FSMContext) -> None:
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    await _start_publication(state, message.from_user.id)
    await message.answer(
        _onboarding_text(),
        reply_markup=_metadata_skip_keyboard(),
    )


@router.callback_query(F.data == "publish:metadata:skip")
async def skip_metadata(callback: types.CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != PublishCircle.waiting_for_metadata.state:
        await callback.answer("Сначала начните загрузку заново", show_alert=True)
        return
    await state.update_data(publish_title=None, publish_description=None)
    await state.set_state(PublishCircle.waiting_for_video)
    await callback.message.edit_text(
        "<b>🎬 Загрузка кружка · 2/2</b>\n"
        "Отправь круглое видеосообщение Telegram.\n\n"
        f"После одобрения модерацией начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>."
    )
    await callback.answer()


@router.message(PublishCircle.waiting_for_metadata, F.text)
async def receive_metadata(message: types.Message, state: FSMContext) -> None:
    metadata = _parse_metadata(message.text or "")
    if metadata is None:
        await message.answer(
            "Текст слишком длинный: заголовок — до 128 символов, описание — до 512."
        )
        return
    title, description = metadata
    await state.update_data(publish_title=title, publish_description=description)
    await state.set_state(PublishCircle.waiting_for_video)
    await message.answer(
        "✅ Описание сохранено.\n"
        "<b>🎬 Загрузка кружка · 2/2</b>\n"
        "Отправь круглое видеосообщение Telegram.\n\n"
        f"После одобрения модерацией начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>."
    )


@router.message(PublishCircle.waiting_for_video, F.video_note)
async def receive_video(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("publish_owner_id") != message.from_user.id:
        await state.clear()
        await message.answer("Сценарий загрузки устарел. Начни заново.")
        return
    await state.update_data(publish_file_id=message.video_note.file_id)
    await state.set_state(PublishCircle.confirming)
    title = escape(str(data.get("publish_title") or "Без заголовка"))
    description = escape(str(data.get("publish_description") or "Описание не добавлено"))
    await message.answer(
        "<b>🔎 Проверь кружок</b>\n"
        f"<b>{title}</b>\n{description}\n\n"
        f"👀 Просмотр — <b>{FIXED_CIRCLE_VIEW_PRICE_CC} CC</b> · Premium — безлимит.\n"
        f"🎁 Твоя награда — <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b> после одобрения.\n"
        "Категорию отметят зрители после просмотра.\n\n"
        "Отправить на модерацию?",
        reply_markup=_confirm_keyboard(),
    )
    await message.answer_video_note(message.video_note.file_id)


@router.callback_query(F.data == "publish:confirm")
async def confirm_publication(callback: types.CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != PublishCircle.confirming.state:
        await callback.answer("Предпросмотр публикации устарел", show_alert=True)
        return
    data = await state.get_data()
    if data.get("publish_owner_id") != callback.from_user.id:
        await state.clear()
        await callback.answer("Публикация устарела. Начните заново.", show_alert=True)
        return
    file_id = data.get("publish_file_id")
    if not isinstance(file_id, str) or not file_id:
        await state.clear()
        await callback.answer("Не найден файл кружка. Начните загрузку заново.", show_alert=True)
        return

    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await state.clear()
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        await get_or_create_profile(session, user)
        circle = VideoCircle(
            author_id=user.id,
            file_id=file_id,
            title=data.get("publish_title"),
            description=data.get("publish_description"),
            category_id=None,
            status="pending",
            is_moderated=False,
        )
        session.add(circle)
        await session.flush()
        circle_id = circle.id
        author_name = user.full_name or f"User {user.id}"
        circle_title = data.get("publish_title")
        await session.commit()

    details = (
        f"\nНазвание: <b>{escape(circle_title)}</b>"
        if isinstance(circle_title, str) and circle_title.strip()
        else ""
    )
    await notify_admins(
        callback.bot,
        "<b>🆕 Новый кружок на модерации</b>\n"
        f"Кружок #{circle_id}\n"
        f"Автор: {escape(author_name)}{details}",
        button_text="🎬 Открыть очередь кружков",
        callback_data="admin:moderation",
    )
    await state.clear()
    await callback.message.edit_text(
        "✅ Отправлено на модерацию. После одобрения появится в ленте.\n"
        f"🎁 За одобрение начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>.",
        reply_markup=back_menu(),
    )
    await callback.answer("Отправлено на модерацию")


@router.callback_query(F.data == "publish:cancel")
async def cancel_publication(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text(
        "Загрузка отменена.",
        reply_markup=back_menu(),
    )
    await callback.answer()


@router.message(PublishCircle.waiting_for_metadata)
async def require_metadata(message: types.Message) -> None:
    await message.answer(
        "Отправь описание текстом или нажми «Пропустить описание»."
    )


@router.message(PublishCircle.waiting_for_video)
async def require_video(message: types.Message) -> None:
    await message.answer(
        f"Отправь видеокружок Telegram. После одобрения получишь +{CREATOR_APPROVAL_REWARD_CC} CC."
    )


@router.message(PublishCircle.confirming)
async def require_publication_confirmation(message: types.Message) -> None:
    await message.answer("Проверь предпросмотр и подтверди отправку кнопкой.")
