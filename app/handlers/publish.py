from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.handlers.states import PublishCircle, PublishCustomPrice
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.utils.ui import back_menu
from app.services.marketplace import get_or_create_profile

router = Router(name="publish")

CONTENT_CATEGORIES = {
    "humor": "Юмор",
    "animals": "Животные",
    "sport": "Спорт",
    "travel": "Путешествия",
    "music": "Музыка",
    "other": "Разное",
}
DEFAULT_CATEGORY = "Разное"
PUBLISH_PRICE_OPTIONS = (100, 500, 1_000)
MAX_CIRCLE_PRICE = 1_000_000_000


PUBLISH_PROMPT = (
    "<b>🎬 СОЗДАТЬ КРУЖОК</b>\n"
    "━━━━━━━━━━━━━━━━━━\n\n"
    "Выберите категорию и отправьте видеокружок (до 60 секунд).\n"
    "Перед видео можно отправить описание обычным текстом. Чтобы добавить заголовок, "
    "начните текст с <code>Заголовок: ...</code>, затем укажите <code>Описание: ...</code>."
)


def _publish_keyboard(
    selected_category: str = DEFAULT_CATEGORY,
    price: int = 0,
) -> types.InlineKeyboardMarkup:
    rows = []
    category_items = list(CONTENT_CATEGORIES.items())
    for offset in range(0, len(category_items), 2):
        row = []
        for slug, label in category_items[offset : offset + 2]:
            marker = "✅ " if label == selected_category else ""
            row.append(types.InlineKeyboardButton(
                text=f"{marker}{label}",
                callback_data=f"publish:category:{slug}",
            ))
        rows.append(row)
    price_buttons = [
        types.InlineKeyboardButton(
            text=f"{'✅ ' if price == 0 else ''}Бесплатно",
            callback_data="publish:price:free",
        )
    ]
    price_buttons.extend(
        types.InlineKeyboardButton(
            text=f"{'✅ ' if price == option else ''}{option} 🪙",
            callback_data=f"publish:price:{option}",
        )
        for option in PUBLISH_PRICE_OPTIONS
    )
    rows.append(price_buttons[:2])
    rows.append(price_buttons[2:])
    rows.append([
        types.InlineKeyboardButton(
            text="✏️ Своя цена",
            callback_data="publish:price:custom",
        )
    ])
    rows.extend([
        [types.InlineKeyboardButton(text="◀️ Назад в ленту", callback_data="feed:new")],
        [types.InlineKeyboardButton(text="⌂ Главное меню", callback_data="menu")],
    ])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def _publish_prompt(category: str, price: int) -> str:
    price_label = f"{price} Circles Coin" if price > 0 else "Бесплатно"
    commission_note = (
        "\n<i>Автор получит 80% цены; комиссия платформы — 20%.</i>"
        if price > 0
        else ""
    )
    return (
        f"{PUBLISH_PROMPT}\n\n"
        f"Категория: <b>{category}</b>\n"
        f"Цена: <b>{price_label}</b>"
        f"{commission_note}"
    )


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


@router.callback_query(F.data == "publish:start")
async def publish_start(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await state.update_data(
        publish_category=DEFAULT_CATEGORY,
        publish_is_paid=False,
        publish_price=0,
    )
    await state.set_state(PublishCircle.waiting_for_video)
    await callback.message.edit_text(
        _publish_prompt(DEFAULT_CATEGORY, 0),
        reply_markup=_publish_keyboard(),
    )
    await callback.answer()


@router.message(F.text.in_({"➕ Загрузить кружок", "Публикация", "📹 Публикация"}))
async def publish_from_keyboard(message: types.Message, state: FSMContext):
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    await state.clear()
    await state.update_data(
        publish_category=DEFAULT_CATEGORY,
        publish_is_paid=False,
        publish_price=0,
    )
    await state.set_state(PublishCircle.waiting_for_video)
    await message.answer(
        _publish_prompt(DEFAULT_CATEGORY, 0),
        reply_markup=_publish_keyboard(),
    )


@router.callback_query(F.data.startswith("publish:category:"))
async def select_category(callback: types.CallbackQuery, state: FSMContext):
    slug = callback.data.rsplit(":", 1)[-1]
    category = CONTENT_CATEGORIES.get(slug)
    if not category or await state.get_state() != PublishCircle.waiting_for_video.state:
        await callback.answer("Сначала начните публикацию заново", show_alert=True)
        return

    await state.update_data(publish_category=category)
    data = await state.get_data()
    await callback.message.edit_text(
        _publish_prompt(category, int(data.get("publish_price", 0))),
        reply_markup=_publish_keyboard(category, int(data.get("publish_price", 0))),
    )
    await callback.answer("Категория выбрана")


@router.callback_query(F.data.startswith("publish:price:"))
async def select_price(callback: types.CallbackQuery, state: FSMContext):
    option = callback.data.rsplit(":", 1)[-1]
    if await state.get_state() != PublishCircle.waiting_for_video.state:
        await callback.answer("Сначала начните публикацию заново", show_alert=True)
        return
    if option == "custom":
        await state.set_state(PublishCustomPrice.waiting_for_price)
        await callback.message.answer(
            f"Отправьте цену в Circles Coin целым числом от 1 до {MAX_CIRCLE_PRICE}."
        )
        await callback.answer()
        return
    if option == "free":
        price = 0
    elif option.isdigit() and int(option) in PUBLISH_PRICE_OPTIONS:
        price = int(option)
    else:
        await callback.answer("Некорректная цена", show_alert=True)
        return

    await state.update_data(publish_is_paid=price > 0, publish_price=price)
    data = await state.get_data()
    category = data.get("publish_category", DEFAULT_CATEGORY)
    await callback.message.edit_text(
        _publish_prompt(category, price),
        reply_markup=_publish_keyboard(category, price),
    )
    await callback.answer("Цена выбрана")


@router.message(PublishCustomPrice.waiting_for_price, F.text)
async def receive_custom_price(message: types.Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value.isascii() or not value.isdecimal():
        await message.answer("Цена должна быть целым числом.")
        return
    price = int(value)
    if not 1 <= price <= MAX_CIRCLE_PRICE:
        await message.answer(
            f"Цена должна быть от 1 до {MAX_CIRCLE_PRICE} Circles Coin."
        )
        return

    data = await state.get_data()
    category = data.get("publish_category", DEFAULT_CATEGORY)
    await state.update_data(publish_is_paid=True, publish_price=price)
    await state.set_state(PublishCircle.waiting_for_video)
    await message.answer(
        f"✅ Цена установлена: <b>{price} Circles Coin</b>. Теперь отправьте видеокружок.",
        reply_markup=_publish_keyboard(category, price),
    )


@router.message(PublishCircle.waiting_for_video, F.text)
async def receive_metadata(message: types.Message, state: FSMContext):
    metadata = _parse_metadata(message.text or "")
    if metadata is None:
        await message.answer(
            "Текст слишком длинный: заголовок — до 128 символов, описание — до 512."
        )
        return
    title, description = metadata
    await state.update_data(publish_title=title, publish_description=description)
    await message.answer("✅ Данные сохранены. Теперь отправьте видеокружок.")


@router.message(PublishCircle.waiting_for_video, F.video_note)
async def receive_video(message: types.Message, state: FSMContext):
    data = await state.get_data()
    category = data.get("publish_category", DEFAULT_CATEGORY)
    if category not in CONTENT_CATEGORIES.values():
        category = DEFAULT_CATEGORY
    price = data.get("publish_price", 0)
    if not isinstance(price, int) or isinstance(price, bool) or not 0 <= price <= MAX_CIRCLE_PRICE:
        price = 0
    is_paid = price > 0 and data.get("publish_is_paid") is True
    if not is_paid:
        price = 0
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await state.clear()
            await message.answer("Сначала откройте /start")
            return
        await get_or_create_profile(session, user)
        circle = VideoCircle(
            author_id=user.id,
            file_id=message.video_note.file_id,
            title=data.get("publish_title"),
            description=data.get("publish_description"),
            category=category,
            is_paid=is_paid,
            price=price,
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
