from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext

from app.db import AsyncSessionLocal
from app.handlers.states import PublishCircle
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.utils.ui import back_menu
from sqlalchemy import select

router = Router(name="publish")

PUBLISH_PROMPT = (
    "<b>🎬 СОЗДАТЬ КРУЖОК</b>\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "Отправьте видеокружок прямо в этот чат. Длительность Telegram-кружка не должна превышать 60 секунд."
)


@router.callback_query(F.data == "publish:start")
async def publish_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(PublishCircle.waiting_for_video)
    await callback.message.edit_text(PUBLISH_PROMPT, reply_markup=back_menu())
    await callback.answer()


@router.message(F.text.in_({"➕ Публикация", "📹 Публикация", "Публикация"}))
async def publish_from_keyboard(message: types.Message, state: FSMContext):
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    await state.set_state(PublishCircle.waiting_for_video)
    await message.answer(PUBLISH_PROMPT)


@router.message(PublishCircle.waiting_for_video, F.video_note)
async def receive_video(message: types.Message, state: FSMContext):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await state.clear()
            await message.answer("Сначала откройте /start")
            return
        circle = VideoCircle(
            author_id=user.id,
            file_id=message.video_note.file_id,
            status="pending",
            is_moderated=False,
        )
        session.add(circle)
        await session.commit()

    await state.clear()
    await message.answer(
        "<b>✅ КРУЖОК ОТПРАВЛЕН</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Мы проверим публикацию перед размещением в общей ленте.",
        reply_markup=back_menu(),
    )

@router.message(PublishCircle.waiting_for_video)
async def require_video(message: types.Message):
    await message.answer("Пожалуйста, отправьте именно <b>видеокружок</b>, а не обычное видео.")
