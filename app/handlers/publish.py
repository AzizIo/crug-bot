from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.handlers.states import PublishCircle
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.admin_notifications import notify_admins
from app.utils.ui import back_menu

router = Router(name="publish")
CREATOR_APPROVAL_REWARD_CC = 6


def _upload_prompt() -> str:
    return (
        "<b>🎬 Загрузка кружка</b>\n\n"
        "Просто отправь сюда видеокружок Telegram — без названия и описания.\n"
        "Категорию выберут зрители после просмотра.\n"
        f"После одобрения модерацией начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>."
    )


def _confirm_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="✅ Отправить на модерацию",
            callback_data="publish:confirm",
        )],
        [types.InlineKeyboardButton(text="❌ Отмена", callback_data="publish:cancel")],
    ])


async def _start_publication(state: FSMContext, telegram_id: int) -> None:
    await state.clear()
    await state.update_data(publish_owner_id=telegram_id)
    await state.set_state(PublishCircle.waiting_for_video)


@router.callback_query(F.data == "publish:start")
async def publish_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _start_publication(state, callback.from_user.id)
    await callback.message.edit_text(_upload_prompt())
    await callback.answer()


@router.message(F.text.in_({"➕ Загрузить кружок", "📹 Загрузить кружок", "Загрузить кружок", "Публикация", "📹 Публикация"}))
async def publish_from_keyboard(message: types.Message, state: FSMContext) -> None:
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    await _start_publication(state, message.from_user.id)
    await message.answer(_upload_prompt())


@router.message(PublishCircle.waiting_for_video, F.video_note)
async def receive_video(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("publish_owner_id") != message.from_user.id:
        await state.clear()
        await message.answer("Сценарий загрузки устарел. Нажми «Загрузить кружок» и отправь видео ещё раз.")
        return

    await state.update_data(publish_file_id=message.video_note.file_id)
    await state.set_state(PublishCircle.confirming)
    await message.answer(
        "🔎 <b>Предпросмотр кружка</b>\n\n"
        "Проверь видео ниже. Если всё верно — отправь его на модерацию.\n"
        f"🎁 После одобрения начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>.",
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
        circle = VideoCircle(
            author_id=user.id,
            file_id=file_id,
            title=None,
            description=None,
            category_id=None,
            status="pending",
            is_moderated=False,
        )
        session.add(circle)
        await session.flush()
        circle_id = circle.id
        author_name = user.full_name or f"User {user.id}"
        await session.commit()

    await state.clear()
    await notify_admins(
        callback.bot,
        "<b>🆕 Новый кружок на модерации</b>\n"
        f"Кружок #{circle_id}\n"
        f"Автор: {escape(author_name)}",
        button_text="🎬 Открыть очередь кружков",
        callback_data="admin:moderation",
    )
    await callback.message.edit_text(
        "✅ Кружок отправлен на модерацию.\n"
        f"🎁 После одобрения начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>.",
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


@router.message(PublishCircle.waiting_for_video)
async def require_video(message: types.Message) -> None:
    await message.answer("Отправь именно круглое видеосообщение Telegram — без текста и описания.")


@router.message(PublishCircle.confirming)
async def require_publication_confirmation(message: types.Message) -> None:
    await message.answer("Проверь предпросмотр и подтверди отправку кнопкой. Если хочешь заменить видео — нажми «Отмена» и начни загрузку заново.")


