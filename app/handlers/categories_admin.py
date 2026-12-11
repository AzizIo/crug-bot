from html import escape
import os

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from app.db import AsyncSessionLocal
from app.handlers.states import AdminCategory
from app.models.content_category import ContentCategory
from app.models.videocircle import VideoCircle
from app.utils.callbacks import parse_bounded_int
from app.utils.telegram_ids import parse_telegram_id_list

router = Router(name="categories_admin")
PAGE_SIZE = 10


def _is_admin(telegram_id: int) -> bool:
    return telegram_id in {
        int(value.strip())
        for value in os.getenv("ADMIN_IDS", "").split(",")
        if value.strip().isascii() and value.strip().isdecimal()
    }


def _main_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="➕ Создать категорию", callback_data="admin:categories:create")],
        [types.InlineKeyboardButton(text="📋 Все категории", callback_data="admin:categories:list")],
        [types.InlineKeyboardButton(text="✏️ Изменить категорию", callback_data="admin:categories:edit")],
        [types.InlineKeyboardButton(text="🔀 Изменить порядок", callback_data="admin:categories:order")],
        [types.InlineKeyboardButton(text="🟢 Активировать / отключить", callback_data="admin:categories:toggle")],
        [types.InlineKeyboardButton(text="🗑 Удалить категорию", callback_data="admin:categories:delete")],
        [types.InlineKeyboardButton(text="📊 Статистика категорий", callback_data="admin:categories:stats")],
        [types.InlineKeyboardButton(text="↩️ Назад", callback_data="admin:main")],
    ])


async def _category_page(
    session: AsyncSession,
    offset: int,
) -> tuple[list[ContentCategory], int, int]:
    total = await session.scalar(select(func.count()).select_from(ContentCategory))
    total = total or 0
    offset = min(
        (max(0, offset) // PAGE_SIZE) * PAGE_SIZE,
        max(0, ((total - 1) // PAGE_SIZE) * PAGE_SIZE),
    )
    categories = list((await session.scalars(
        select(ContentCategory)
        .order_by(ContentCategory.sort_order, ContentCategory.id)
        .offset(offset)
        .limit(PAGE_SIZE)
    )).all())
    return categories, total, offset


def _page_keyboard(action: str, offset: int, total: int) -> types.InlineKeyboardMarkup:
    rows = []
    navigation = []
    if offset:
        navigation.append(types.InlineKeyboardButton(
            text="⬅️",
            callback_data=f"admin:categories:page:{action}:{max(0, offset - PAGE_SIZE)}",
        ))
    if offset + PAGE_SIZE < total:
        navigation.append(types.InlineKeyboardButton(
            text="➡️",
            callback_data=f"admin:categories:page:{action}:{offset + PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([types.InlineKeyboardButton(
        text="↩️ Назад",
        callback_data="admin:categories",
    )])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def _selection_keyboard(
    categories: list[ContentCategory],
    action: str,
    offset: int,
    total: int,
) -> types.InlineKeyboardMarkup:
    rows = []
    for category in categories:
        label = f"{category.emoji} {category.name}".strip()
        if action == "toggle":
            label = f"{'🟢' if category.is_active else '⚪'} {label}"
        if action == "toggle":
            desired_active = not category.is_active
            callback_data = (
                f"admin:categories:set-active:{category.id}:"
                f"{1 if desired_active else 0}"
            )
            label = f"{'🟢 Выключить' if category.is_active else '⚪ Включить'} · {label}"
        else:
            callback_data = f"admin:categories:{action}:{category.id}"
        rows.append([types.InlineKeyboardButton(
            text=label[:64],
            callback_data=callback_data,
        )])
    rows.extend(_page_keyboard(action, offset, total).inline_keyboard[:-1])
    rows.append([types.InlineKeyboardButton(
        text="↩️ Назад",
        callback_data="admin:categories",
    )])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def _detail_keyboard(category_id: int) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="✏️ Название", callback_data=f"admin:categories:edit-name:{category_id}")],
        [types.InlineKeyboardButton(text="📝 Описание", callback_data=f"admin:categories:edit-description:{category_id}")],
        [types.InlineKeyboardButton(text="😀 Эмодзи", callback_data=f"admin:categories:edit-emoji:{category_id}")],
        [types.InlineKeyboardButton(text="↩️ К категориям", callback_data="admin:categories:edit")],
    ])


def _parse_category_id(value: str) -> int | None:
    return parse_bounded_int(value, minimum=1)


async def _show_category_page(
    callback: types.CallbackQuery,
    action: str,
    requested_offset: int,
) -> None:
    async with AsyncSessionLocal() as session:
        categories, total, offset = await _category_page(session, requested_offset)
        if action == "stats":
            counts = {}
            if categories:
                count_rows = await session.execute(
                    select(VideoCircle.category_id, func.count(VideoCircle.id))
                    .where(VideoCircle.category_id.in_(
                        [category.id for category in categories]
                    ))
                    .group_by(VideoCircle.category_id)
                )
                counts = dict(count_rows.all())
            uncategorized = await session.scalar(
                select(func.count()).select_from(VideoCircle).where(
                    VideoCircle.category_id.is_(None)
                )
            )
            text = "\n".join(
                f"{category.emoji} <b>{escape(category.name)}</b>: "
                f"{counts.get(category.id, 0)}"
                for category in categories
            ) or "Категорий пока нет."
            if categories:
                text = (
                    f"<b>📊 Статистика · {offset + 1}–"
                    f"{offset + len(categories)} из {total}</b>\n{text}"
                )
            text += f"\n\nБез категории: <b>{uncategorized or 0}</b>"
            markup = _page_keyboard(action, offset, total)
        elif action == "list":
            text = "\n".join(
                f"{category.emoji} <b>{escape(category.name)}</b> · "
                f"{'активна' if category.is_active else 'отключена'} · "
                f"порядок {category.sort_order}"
                for category in categories
            ) or "Категорий пока нет."
            if categories:
                text = (
                    f"<b>📋 Категории · {offset + 1}–"
                    f"{offset + len(categories)} из {total}</b>\n{text}"
                )
            markup = _page_keyboard(action, offset, total)
        else:
            if not categories:
                await callback.answer("Категорий пока нет", show_alert=True)
                return
            text = (
                f"Выберите категорию · {offset + 1}–"
                f"{offset + len(categories)} из {total}:"
            )
            markup = _selection_keyboard(categories, action, offset, total)
    await callback.message.edit_text(text, reply_markup=markup)
    await callback.answer()


@router.callback_query(
    F.data.in_({
        "admin:categories",
        "admin:categories:create",
        "admin:categories:list",
        "admin:categories:edit",
        "admin:categories:order",
        "admin:categories:toggle",
        "admin:categories:delete",
        "admin:categories:stats",
    })
)
async def category_admin_callback(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return

    data = callback.data or ""
    if data == "admin:categories":
        await state.clear()
        await callback.message.edit_text(
            "<b>📂 Управление категориями</b>",
            reply_markup=_main_keyboard(),
        )
        await callback.answer()
        return
    if data == "admin:categories:create":
        await state.clear()
        await state.set_state(AdminCategory.creating_name)
        await callback.message.answer("Введите название новой категории (до 64 символов).")
        await callback.answer()
        return
    if data == "admin:categories:list":
        await _show_category_page(callback, "list", 0)
        return
    if data in {
        "admin:categories:edit",
        "admin:categories:order",
        "admin:categories:toggle",
        "admin:categories:delete",
    }:
        action = data.rsplit(":", 1)[1]
        await _show_category_page(callback, action, 0)
        return
    if data == "admin:categories:stats":
        await _show_category_page(callback, "stats", 0)
        return

    await callback.answer("Неизвестное действие", show_alert=True)


@router.callback_query(F.data.startswith("admin:categories:page:"))
async def category_admin_page(callback: types.CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    offset = (
        parse_bounded_int(parts[4], minimum=0)
        if len(parts) == 5
        else None
    )
    if (
        len(parts) != 5
        or parts[3] not in {"list", "edit", "order", "toggle", "delete", "stats"}
        or offset is None
    ):
        await callback.answer("Некорректная страница", show_alert=True)
        return
    await _show_category_page(callback, parts[3], offset)


@router.callback_query(
    F.data.startswith((
        "admin:categories:edit:",
        "admin:categories:order:",
        "admin:categories:toggle:",
        "admin:categories:set-active:",
        "admin:categories:delete:",
    ))
)
async def category_admin_select(callback: types.CallbackQuery, state: FSMContext) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    data = callback.data or ""
    parts = data.split(":")
    if len(parts) >= 3:
        action = parts[2]
    else:
        await callback.answer("Некорректное действие", show_alert=True)
        return

    if action == "toggle":
        # Old keyboards only requested a toggle and are unsafe to replay.
        await _show_category_page(callback, "toggle", 0)
        return
    if action == "set-active":
        if len(parts) != 5 or parts[4] not in {"0", "1"}:
            await callback.answer("Некорректный статус категории", show_alert=True)
            return
        category_id_text = parts[3]
        desired_active = parts[4] == "1"
    else:
        if len(parts) != 4:
            await callback.answer("Некорректное действие", show_alert=True)
            return
        category_id_text = parts[3]
        desired_active = None

    category_id = _parse_category_id(category_id_text)
    if category_id is None:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        if action == "set-active":
            category = await session.scalar(
                select(ContentCategory)
                .where(ContentCategory.id == category_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        else:
            category = await session.get(ContentCategory, category_id)
        if not category:
            await callback.answer("Категория не найдена", show_alert=True)
            return
        if action == "edit":
            count = await session.scalar(
                select(func.count()).select_from(VideoCircle).where(
                    VideoCircle.category_id == category.id
                )
            )
            await callback.message.edit_text(
                f"{category.emoji} <b>{escape(category.name)}</b>\n"
                f"{escape(category.description)}\n"
                f"Кружков: <b>{count or 0}</b>\n"
                f"Статус: <b>{'активна' if category.is_active else 'отключена'}</b>\n"
                f"Порядок: <b>{category.sort_order}</b>",
                reply_markup=_detail_keyboard(category.id),
            )
            await callback.answer()
            return
        if action == "order":
            await state.clear()
            await state.update_data(category_id=category.id)
            await state.set_state(AdminCategory.changing_order)
            await callback.message.answer("Введите новый порядок отображения целым числом.")
            await callback.answer()
            return
        if action == "set-active":
            category.is_active = bool(desired_active)
            await session.commit()
            await callback.answer(
                "Категория активирована" if category.is_active else "Категория отключена"
            )
            await callback.message.edit_text(
                "<b>📂 Управление категориями</b>",
                reply_markup=_main_keyboard(),
            )
            return
        if action == "delete":
            count = await session.scalar(
                select(func.count()).select_from(VideoCircle).where(
                    VideoCircle.category_id == category.id
                )
            )
        else:
            await callback.answer("Неизвестное действие", show_alert=True)
            return

    await callback.message.edit_text(
        f"Удалить категорию <b>{escape(category.name)}</b>?\n"
        f"Связанные кружки ({count or 0}) останутся без категории.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(
                text="🗑 Подтвердить удаление",
                callback_data=f"admin:categories:delete-confirm:{category.id}",
            )],
            [types.InlineKeyboardButton(text="↩️ Отмена", callback_data="admin:categories")],
        ]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:categories:edit-"))
async def begin_category_edit(callback: types.CallbackQuery, state: FSMContext) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    data = (callback.data or "").split(":")
    if len(data) != 4:
        await callback.answer("Некорректное действие", show_alert=True)
        return
    action, category_id = data[2], _parse_category_id(data[3])
    state_by_action = {
        "edit-name": (AdminCategory.editing_name, "Введите новое название (до 64 символов)."),
        "edit-description": (AdminCategory.editing_description, "Введите новое описание (до 1000 символов)."),
        "edit-emoji": (AdminCategory.editing_emoji, "Введите эмодзи категории или отправьте «-», чтобы убрать его."),
    }
    state_info = state_by_action.get(action)
    if not category_id or not state_info:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        if not await session.get(ContentCategory, category_id):
            await callback.answer("Категория не найдена", show_alert=True)
            return
    await state.clear()
    await state.update_data(category_id=category_id)
    await state.set_state(state_info[0])
    await callback.message.answer(state_info[1])
    await callback.answer()


@router.callback_query(F.data.startswith("admin:categories:delete-confirm:"))
async def confirm_category_delete(callback: types.CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    category_id = _parse_category_id((callback.data or "").rsplit(":", 1)[-1])
    if category_id is None:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        category = await session.get(ContentCategory, category_id)
        if not category:
            await callback.answer("Категория уже удалена", show_alert=True)
            return
        await session.delete(category)
        await session.commit()
    await callback.message.edit_text(
        "Категория удалена. Связанные кружки сохранены без категории.",
        reply_markup=_main_keyboard(),
    )
    await callback.answer("Удалено")


@router.message(AdminCategory.creating_name, F.text)
async def receive_category_name(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    name = (message.text or "").strip()
    if not name or len(name) > 64:
        await message.answer("Название должно содержать от 1 до 64 символов.")
        return
    await state.update_data(category_name=name)
    await state.set_state(AdminCategory.creating_description)
    await message.answer("Введите описание категории (до 1000 символов) или «-».")


@router.message(AdminCategory.creating_description, F.text)
async def receive_category_description(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    description = "" if (message.text or "").strip() == "-" else (message.text or "").strip()
    if len(description) > 1000:
        await message.answer("Описание не должно превышать 1000 символов.")
        return
    await state.update_data(category_description=description)
    await state.set_state(AdminCategory.creating_emoji)
    await message.answer("Введите эмодзи категории или «-», чтобы не задавать его.")


@router.message(AdminCategory.creating_emoji, F.text)
async def receive_category_emoji(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    emoji = "" if (message.text or "").strip() == "-" else (message.text or "").strip()
    if len(emoji) > 32:
        await message.answer("Эмодзи не должен превышать 32 символа.")
        return
    data = await state.get_data()
    name = data.get("category_name")
    if not isinstance(name, str):
        await state.clear()
        await message.answer("Создание категории прервано. Начните заново из админ-панели.")
        return
    async with AsyncSessionLocal() as session:
        duplicate = await session.scalar(
            select(ContentCategory.id).where(
                func.lower(ContentCategory.name) == name.casefold()
            )
        )
        if duplicate:
            await message.answer("Категория с таким названием уже существует.")
            await state.set_state(AdminCategory.creating_name)
            return
        last_order = await session.scalar(select(func.max(ContentCategory.sort_order)))
        session.add(ContentCategory(
            name=name,
            description=str(data.get("category_description", "")),
            emoji=emoji,
            sort_order=(last_order if last_order is not None else -1) + 1,
            is_active=True,
        ))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            await message.answer("Категория с таким названием уже существует.")
            await state.set_state(AdminCategory.creating_name)
            return
    await state.clear()
    await message.answer("✅ Категория создана и сразу доступна в публикации.")


async def _save_category_field(
    message: types.Message,
    state: FSMContext,
    *,
    field: str,
    value: str,
    max_length: int,
) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    value = value.strip()
    if field == "emoji" and value == "-":
        value = ""
    if not value and field == "name":
        await message.answer("Название категории не может быть пустым.")
        return
    if len(value) > max_length:
        await message.answer(f"Максимальная длина — {max_length} символов.")
        return
    data = await state.get_data()
    category_id = data.get("category_id")
    if not isinstance(category_id, int):
        await state.clear()
        await message.answer("Категория не найдена. Начните изменение заново.")
        return
    async with AsyncSessionLocal() as session:
        category = await session.get(ContentCategory, category_id)
        if not category:
            await state.clear()
            await message.answer("Категория уже удалена.")
            return
        if field == "name":
            duplicate = await session.scalar(
                select(ContentCategory.id).where(
                    func.lower(ContentCategory.name) == value.casefold(),
                    ContentCategory.id != category.id,
                )
            )
            if duplicate:
                await message.answer("Категория с таким названием уже существует.")
                return
        setattr(category, field, value)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            await message.answer("Категория с таким названием уже существует.")
            return
    await state.clear()
    await message.answer("✅ Категория обновлена.")


@router.message(AdminCategory.editing_name, F.text)
async def receive_category_edit_name(message: types.Message, state: FSMContext) -> None:
    await _save_category_field(
        message, state, field="name", value=message.text or "", max_length=64
    )


@router.message(AdminCategory.editing_description, F.text)
async def receive_category_edit_description(message: types.Message, state: FSMContext) -> None:
    await _save_category_field(
        message, state, field="description", value=message.text or "", max_length=1000
    )


@router.message(AdminCategory.editing_emoji, F.text)
async def receive_category_edit_emoji(message: types.Message, state: FSMContext) -> None:
    await _save_category_field(
        message, state, field="emoji", value=message.text or "", max_length=32
    )


@router.message(AdminCategory.changing_order, F.text)
async def receive_category_order(message: types.Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    raw_value = (message.text or "").strip()
    order = parse_bounded_int(raw_value, minimum=0)
    if order is None:
        if raw_value and raw_value.isascii() and raw_value.isdecimal():
            await message.answer("Число превышает допустимый диапазон.")
        else:
            await message.answer("Порядок должен быть неотрицательным целым числом.")
        return
    data = await state.get_data()
    category_id = data.get("category_id")
    if not isinstance(category_id, int):
        await state.clear()
        await message.answer("Категория не найдена.")
        return
    async with AsyncSessionLocal() as session:
        category = await session.get(ContentCategory, category_id)
        if not category:
            await state.clear()
            await message.answer("Категория уже удалена.")
            return
        category.sort_order = order
        await session.commit()
    await state.clear()
    await message.answer("✅ Порядок обновлён.")
