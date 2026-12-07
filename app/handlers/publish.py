from aiogram import F, Router, types
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext

from app.db import AsyncSessionLocal
from app.handlers.states import PublishCircle
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.utils.ui import CATEGORIES, CATEGORY_ICONS, back_menu
from sqlalchemy import select

router = Router(name="publish")

PUBLISH_PROMPT = (
    "<b>➕ СОЗДАТЬ КРУЖОК</b>\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "Отправьте видеокружок прямо в этот чат. Длительность Telegram-кружка не должна превышать 60 секунд."
)


@router.callback_query(F.data == "publish:start")
async def publish_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(PublishCircle.waiting_for_video)
    await callback.message.edit_text(PUBLISH_PROMPT, reply_markup=back_menu())
    await callback.answer()


@router.message(F.text == "➕ Публикация")
async def publish_from_keyboard(message: types.Message, state: FSMContext):
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    await state.set_state(PublishCircle.waiting_for_video)
    await message.answer(PUBLISH_PROMPT)


@router.message(PublishCircle.waiting_for_video, F.video_note)
async def receive_video(message: types.Message, state: FSMContext):
    await state.update_data(file_id=message.video_note.file_id)
    await state.set_state(PublishCircle.waiting_for_description)
    await message.answer(
        "<b>ШАГ 2 / 3</b>  ✍️\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Добавьте описание до 512 символов.\n"
        "Отправьте <b>-</b>, чтобы пропустить."
    )


@router.message(PublishCircle.waiting_for_video)
async def require_video(message: types.Message):
    await message.answer("Пожалуйста, отправьте именно <b>видеокружок</b>, а не обычное видео.")


@router.message(PublishCircle.waiting_for_description, F.text)
async def receive_description(message: types.Message, state: FSMContext):
    description = None if message.text.strip() == "-" else message.text.strip()[:512]
    await state.update_data(description=description)
    await state.set_state(PublishCircle.waiting_for_category)

    keyboard = types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(
                text=f"{CATEGORY_ICONS[name]}  {name}",
                callback_data=f"publish_cat:{name}",
                style=ButtonStyle.PRIMARY,
            )
        ]
        for name in CATEGORIES
    ])
    await message.answer(
        "<b>ШАГ 3 / 3</b>  🏷\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите категорию публикации:",
        reply_markup=keyboard,
    )


@router.message(PublishCircle.waiting_for_description)
async def require_description_text(message: types.Message):
    await message.answer("Отправьте описание текстом или знак <b>-</b>.")


@router.callback_query(PublishCircle.waiting_for_category, F.data.startswith("publish_cat:"))
async def receive_category(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    category = callback.data.split(":", 1)[1]

    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        circle = VideoCircle(
            author_id=user.id,
            file_id=data["file_id"],
            description=data.get("description"),
            category=category,
            status="pending",
            is_moderated=False,
        )
        session.add(circle)
        await session.commit()

    await state.clear()
    await callback.message.edit_text(
        "<b>✅ КРУЖОК ОТПРАВЛЕН</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Мы проверим публикацию перед размещением в общей ленте. Статус появится в профиле автора.",
        reply_markup=back_menu(),
    )
    await callback.answer("Отправлено")
