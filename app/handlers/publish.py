from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.handlers.states import PublishCircle
from app.models.content_category import ContentCategory
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.admin_notifications import notify_admins
from app.services.marketplace import get_or_create_profile
from app.utils.ui import back_menu

router = Router(name="publish")

CATEGORY_PAGE_SIZE = 20
FIXED_CIRCLE_VIEW_PRICE_CC = 1


def _category_keyboard(
    categories: list[ContentCategory],
    offset: int,
    total: int,
    *,
    allow_none: bool = False,
) -> types.InlineKeyboardMarkup:
    rows = [
        [types.InlineKeyboardButton(
            text=f"{category.emoji} {category.name}".strip()[:64],
            callback_data=f"publish:category:{category.id}",
        )]
        for category in categories
    ]
    navigation = []
    if offset:
        navigation.append(types.InlineKeyboardButton(
            text="⬅️",
            callback_data=f"publish:page:{max(0, offset - CATEGORY_PAGE_SIZE)}",
        ))
    if offset + len(categories) < total:
        navigation.append(types.InlineKeyboardButton(
            text="➡️",
            callback_data=f"publish:page:{offset + CATEGORY_PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    if allow_none:
        rows.append([types.InlineKeyboardButton(
            text="Продолжить без категории",
            callback_data="publish:category:none",
        )])
    rows.extend([
        [types.InlineKeyboardButton(text="◀️ Назад в ленту", callback_data="feed:new")],
        [types.InlineKeyboardButton(text="⌂ Главное меню", callback_data="menu")],
    ])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def _confirm_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="✅ Отправить на модерацию",
            callback_data="publish:confirm",
        )],
        [types.InlineKeyboardButton(text="❌ Отмена", callback_data="publish:cancel")],
    ])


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
async def publish_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.update_data(publish_owner_id=callback.from_user.id)
    async with AsyncSessionLocal() as session:
        categories = list((await session.scalars(
            select(ContentCategory)
            .where(ContentCategory.is_active.is_(True))
            .order_by(ContentCategory.sort_order, ContentCategory.id)
            .limit(CATEGORY_PAGE_SIZE + 1)
        )).all())
        total = len(categories)
        categories = categories[:CATEGORY_PAGE_SIZE]
    await state.update_data(publish_category_page=0)
    await state.set_state(PublishCircle.waiting_for_category)
    prompt = (
        "<b>🎬 Новая публикация</b>\n"
        "Шаг 1 из 3. Выберите категорию — так пользователям будет проще найти ваш кружок. Затем добавьте заголовок, описание и само видеосообщение."
        if total
        else "<b>🎬 Новая публикация</b>\n"
        "Активных категорий пока нет. Можно продолжить без категории, затем добавить описание и отправить видеокружок."
    )
    await callback.message.edit_text(
        prompt,
        reply_markup=_category_keyboard(categories, 0, total, allow_none=not total),
    )
    await callback.answer()


@router.message(F.text.in_({"➕ Загрузить кружок", "Публикация", "📹 Публикация"}))
async def publish_from_keyboard(message: types.Message, state: FSMContext) -> None:
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    await state.clear()
    await state.update_data(publish_owner_id=message.from_user.id)
    async with AsyncSessionLocal() as session:
        categories = list((await session.scalars(
            select(ContentCategory)
            .where(ContentCategory.is_active.is_(True))
            .order_by(ContentCategory.sort_order, ContentCategory.id)
            .limit(CATEGORY_PAGE_SIZE + 1)
        )).all())
        total = len(categories)
        categories = categories[:CATEGORY_PAGE_SIZE]
    await state.update_data(publish_category_page=0)
    await state.set_state(PublishCircle.waiting_for_category)
    prompt = (
        "<b>🎬 Создание кружка</b>\n"
        "Выберите активную категорию."
        if total
        else "<b>🎬 Создание кружка</b>\n"
        "Активных категорий пока нет — продолжите без категории."
    )
    await message.answer(
        prompt,
        reply_markup=_category_keyboard(categories, 0, total, allow_none=not total),
    )


@router.callback_query(F.data.startswith("publish:page:"))
async def change_category_page(callback: types.CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != PublishCircle.waiting_for_category.state:
        await callback.answer("Сначала начните публикацию заново", show_alert=True)
        return
    offset_text = (callback.data or "").rsplit(":", 1)[-1]
    if not offset_text.isascii() or not offset_text.isdecimal():
        await callback.answer("Некорректная страница", show_alert=True)
        return
    offset = int(offset_text)
    async with AsyncSessionLocal() as session:
        categories = list((await session.scalars(
            select(ContentCategory)
            .where(ContentCategory.is_active.is_(True))
            .order_by(ContentCategory.sort_order, ContentCategory.id)
            .offset(offset)
            .limit(CATEGORY_PAGE_SIZE + 1)
        )).all())
    if not categories and offset:
        offset = 0
        async with AsyncSessionLocal() as session:
            categories = list((await session.scalars(
                select(ContentCategory)
                .where(ContentCategory.is_active.is_(True))
                .order_by(ContentCategory.sort_order, ContentCategory.id)
                .limit(CATEGORY_PAGE_SIZE + 1)
            )).all())
    has_next = len(categories) > CATEGORY_PAGE_SIZE
    categories = categories[:CATEGORY_PAGE_SIZE]
    data = await state.get_data()
    await state.update_data(publish_category_page=offset)
    await callback.message.edit_reply_markup(
        reply_markup=_category_keyboard(
            categories,
            offset,
            offset + len(categories) + int(has_next),
            allow_none=offset == 0 and not categories and not has_next,
        )
    )
    await callback.answer()


@router.callback_query(F.data.startswith("publish:category:"))
async def select_category(callback: types.CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != PublishCircle.waiting_for_category.state:
        await callback.answer("Сначала начните публикацию заново", show_alert=True)
        return
    category_value = (callback.data or "").rsplit(":", 1)[-1]
    category_id: int | None
    if category_value == "none":
        async with AsyncSessionLocal() as session:
            has_active_categories = await session.scalar(
                select(ContentCategory.id)
                .where(ContentCategory.is_active.is_(True))
                .limit(1)
            )
        if has_active_categories:
            await callback.answer("Выберите активную категорию из списка.", show_alert=True)
            return
        category_id = None
        await state.update_data(publish_category_name=None)
    elif category_value.isascii() and category_value.isdecimal() and int(category_value) > 0:
        category_id = int(category_value)
        async with AsyncSessionLocal() as session:
            category = await session.scalar(
                select(ContentCategory).where(
                    ContentCategory.id == category_id,
                    ContentCategory.is_active.is_(True),
                )
            )
        if not category:
            await callback.answer("Категория уже отключена. Обновите список.", show_alert=True)
            return
        await state.update_data(publish_category_name=category.name)
    else:
        await callback.answer("Некорректная категория", show_alert=True)
        return

    await state.update_data(publish_category_id=category_id)
    await state.set_state(PublishCircle.waiting_for_metadata)
    await callback.message.edit_text(
        "Отправьте заголовок и описание (необязательно).\n"
        "Для заголовка начните с <code>Заголовок: ...</code>, "
        "описание укажите со следующей строки. Можно пропустить.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
            types.InlineKeyboardButton(
                text="Пропустить",
                callback_data="publish:metadata:skip",
            )
        ]]),
    )
    await callback.message.answer(
        "Стоимость просмотра после публикации: <b>1 Circle Coin</b>."
    )
    await callback.answer("Категория выбрана" if category_id else "Без категории")


@router.callback_query(F.data == "publish:metadata:skip")
async def skip_metadata(callback: types.CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != PublishCircle.waiting_for_metadata.state:
        await callback.answer("Сначала начните публикацию заново", show_alert=True)
        return
    await state.update_data(publish_title=None, publish_description=None)
    await state.set_state(PublishCircle.waiting_for_video)
    await callback.message.edit_text(
        "<b>Шаг 3 из 3 — видеокружок</b>\n"
        "Отправьте именно круглое видеосообщение Telegram (кружок), не обычное видео. "
        "Перед отправкой публикации вы увидите предпросмотр и сможете подтвердить её."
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
        "✅ Данные сохранены.\n"
        "<b>Шаг 3 из 3 — видеокружок</b>\n"
        "Теперь отправьте именно круглое видеосообщение Telegram, а не обычный видеофайл."
    )


@router.message(PublishCircle.waiting_for_video, F.video_note)
async def receive_video(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("publish_owner_id") != message.from_user.id:
        await state.clear()
        await message.answer("Сценарий публикации устарел. Начните заново.")
        return
    await state.update_data(publish_file_id=message.video_note.file_id)
    await state.set_state(PublishCircle.confirming)
    title = escape(str(data.get("publish_title") or "Без заголовка"))
    description = escape(str(data.get("publish_description") or "Описание не добавлено"))
    category_name = escape(str(data.get("publish_category_name") or "Без категории"))
    await message.answer(
        f"<b>🔎 Проверьте публикацию</b>\n"
        f"Категория: {category_name}\n"
        f"Заголовок: <b>{title}</b>\n"
        f"Описание: {description}\n"
        f"Цена просмотра для зрителя: <b>{FIXED_CIRCLE_VIEW_PRICE_CC} CC</b>.\n\n"
        "После отправки кружок попадёт на модерацию. Пока он не одобрен, другие пользователи не увидят его в ленте.\n\n"
        "Всё верно? Отправить на проверку?",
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
        await callback.answer("Не найден файл кружка. Начните публикацию заново.", show_alert=True)
        return
    category_id = data.get("publish_category_id")
    if category_id is not None and not isinstance(category_id, int):
        await callback.answer("Категория недействительна. Выберите её заново.", show_alert=True)
        await state.set_state(PublishCircle.waiting_for_category)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await state.clear()
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        if category_id is not None:
            category = await session.scalar(
                select(ContentCategory).where(
                    ContentCategory.id == category_id,
                    ContentCategory.is_active.is_(True),
                )
            )
            if not category:
                await state.set_state(PublishCircle.waiting_for_category)
                categories = list((await session.scalars(
                    select(ContentCategory)
                    .where(ContentCategory.is_active.is_(True))
                    .order_by(ContentCategory.sort_order, ContentCategory.id)
                    .limit(CATEGORY_PAGE_SIZE + 1)
                )).all())
                total = len(categories)
                categories = categories[:CATEGORY_PAGE_SIZE]
                await state.update_data(publish_category_page=0)
                await callback.message.edit_text(
                    "Выбранная категория отключена. Выберите актуальную категорию "
                    "или продолжите без категории, если активных категорий больше нет.",
                    reply_markup=_category_keyboard(
                        categories,
                        0,
                        total,
                        allow_none=not total,
                    ),
                )
                await callback.answer("Категория отключена; выберите актуальную.", show_alert=True)
                return
        await get_or_create_profile(session, user)
        circle = VideoCircle(
            author_id=user.id,
            file_id=file_id,
            title=data.get("publish_title"),
            description=data.get("publish_description"),
            category_id=category_id,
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
        "<b>✅ КРУЖОК ОТПРАВЛЕН</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Публикация ожидает модерации. После одобрения она появится в случайной ленте.",
        reply_markup=back_menu(),
    )
    await callback.answer("Отправлено на модерацию")


@router.callback_query(F.data == "publish:cancel")
async def cancel_publication(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.message.edit_text(
        "Публикация отменена.",
        reply_markup=back_menu(),
    )
    await callback.answer()


@router.message(PublishCircle.waiting_for_category)
async def require_category_choice(message: types.Message) -> None:
    await message.answer("Выберите категорию кнопкой или продолжите без категории.")


@router.message(PublishCircle.waiting_for_video)
async def require_video(message: types.Message) -> None:
    await message.answer("Пожалуйста, отправьте именно видеокружок, а не обычное видео.")


@router.message(PublishCircle.confirming)
async def require_publication_confirmation(message: types.Message) -> None:
    await message.answer("Проверьте предпросмотр и подтвердите отправку кнопкой.")
