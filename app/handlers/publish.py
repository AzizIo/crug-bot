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
        f"После одобрения модерацией начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>."
    )


async def _start_publication(state: FSMContext, telegram_id: int) -> None:
    await state.clear()
    await state.update_data(publish_owner_id=telegram_id)
    await state.set_state(PublishCircle.waiting_for_video)


@router.callback_query(F.data == "publish:start")
async def publish_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _start_publication(state, callback.from_user.id)
    await callback.message.edit_text(_upload_prompt())
    await callback.answer()


@router.message(F.text.in_({"➕ Загрузить кружок", "Публикация", "📹 Публикация"}))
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

    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == message.from_user.id)
        )
        if not user:
            await state.clear()
            await message.answer("Сначала открой /start.")
            return

        circle = VideoCircle(
            author_id=user.id,
            file_id=message.video_note.file_id,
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
        message.bot,
        "<b>🆕 Новый кружок на модерации</b>\n"
        f"Кружок #{circle_id}\n"
        f"Автор: {escape(author_name)}",
        button_text="🎬 Открыть очередь кружков",
        callback_data="admin:moderation",
    )
    await message.answer(
        "✅ Кружок отправлен на модерацию. Больше ничего заполнять не нужно.\n"
        f"🎁 После одобрения начислим <b>+{CREATOR_APPROVAL_REWARD_CC} CC</b>.",
        reply_markup=back_menu(),
    )


@router.message(PublishCircle.waiting_for_video)
async def require_video(message: types.Message) -> None:
    await message.answer("Отправь именно круглое видеосообщение Telegram — без текста и описания.")


