from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import func, select

from app.db import AsyncSessionLocal
from app.handlers.states import CreatorBundle
from app.models.author_bundle import (
    AuthorBundle,
    AuthorBundleItem,
    AuthorBundlePurchase,
    AuthorBundlePurchaseItem,
)
from app.models.creator_profile import CreatorProfile
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.bundles import (
    create_author_bundle,
    purchase_author_bundle,
    update_author_bundle,
    update_author_bundle_items,
    validate_bundle_description,
    validate_bundle_name,
    validate_bundle_price,
)
from app.services.marketplace import available_author_circles_page, profile_is_public

router = Router(name="author_bundles")
PAGE_SIZE = 20


def _id(value: str) -> int | None:
    if not value.isascii() or not value.isdecimal():
        return None
    result = int(value)
    return result if result > 0 else None


def _offset(value: str) -> int | None:
    if not value.isascii() or not value.isdecimal():
        return None
    return int(value)


def _price_text(price: int) -> str:
    return "бесплатно" if price == 0 else f"{price} CC"


def _circle_selection_keyboard(
    circles: list[VideoCircle],
    selected_ids: set[int],
    offset: int,
    total: int,
    *,
    editing: bool,
    bundle_id: int | None,
) -> types.InlineKeyboardMarkup:
    rows = []
    for circle in circles:
        marker = "✅ " if circle.id in selected_ids else ""
        rows.append([types.InlineKeyboardButton(
            text=f"{marker}{(circle.title or f'Кружок #{circle.id}')[:45]}",
            callback_data=f"author_bundle:compose:toggle:{circle.id}",
        )])
    navigation = []
    if offset:
        navigation.append(types.InlineKeyboardButton(
            text="⬅️",
            callback_data=f"author_bundle:compose:page:{max(0, offset - PAGE_SIZE)}",
        ))
    if offset + len(circles) < total:
        navigation.append(types.InlineKeyboardButton(
            text="➡️",
            callback_data=f"author_bundle:compose:page:{offset + PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.extend([
        [types.InlineKeyboardButton(
            text=f"✅ Готово · выбрано {len(selected_ids)}",
            callback_data="author_bundle:compose:finish",
        )],
        [types.InlineKeyboardButton(
            text="↩️ Отмена",
            callback_data=(
                f"author_bundle:manage:{bundle_id}"
                if editing and bundle_id is not None
                else "author_bundle:list"
            ),
        )],
    ])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)

def _bundle_detail_keyboard(bundle: AuthorBundle) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="✏️ Название", callback_data=f"author_bundle:edit-name:{bundle.id}")],
        [types.InlineKeyboardButton(text="📝 Описание", callback_data=f"author_bundle:edit-description:{bundle.id}")],
        [types.InlineKeyboardButton(text="🖼 Обложка", callback_data=f"author_bundle:edit-cover:{bundle.id}")],
        [types.InlineKeyboardButton(text="🎬 Состав кружков", callback_data=f"author_bundle:edit-circles:{bundle.id}")],
        [types.InlineKeyboardButton(text="💰 Цена", callback_data=f"author_bundle:edit-price:{bundle.id}")],
        [types.InlineKeyboardButton(
            text="⏸ Отключить" if bundle.is_active else "🟢 Активировать",
            callback_data=f"author_bundle:toggle:{bundle.id}",
        )],
        [types.InlineKeyboardButton(text="🗑 Удалить", callback_data=f"author_bundle:delete:{bundle.id}")],
        [types.InlineKeyboardButton(text="↩️ К наборам", callback_data="author_bundle:list")],
    ])


def _purchase_keyboard(purchase_id: int, offset: int = 0, total: int = 0) -> types.InlineKeyboardMarkup:
    rows = []
    end = min(offset + PAGE_SIZE, total)
    for item_index in range(offset, end):
        rows.append([types.InlineKeyboardButton(
            text=f"▶️ Открыть кружок {item_index + 1}",
            callback_data=f"author_bundle:open-item:{purchase_id}:{item_index}",
        )])
    navigation = []
    if offset:
        navigation.append(types.InlineKeyboardButton(
            text="⬅️",
            callback_data=f"author_bundle:purchase:{purchase_id}:{max(0, offset - PAGE_SIZE)}",
        ))
    if end < total:
        navigation.append(types.InlineKeyboardButton(
            text="➡️",
            callback_data=f"author_bundle:purchase:{purchase_id}:{end}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([types.InlineKeyboardButton(text="↩️ Мои покупки", callback_data="author_bundle:purchases")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def _bundle_purchases_keyboard(
    purchases: list[AuthorBundlePurchase],
    offset: int,
    total: int,
) -> types.InlineKeyboardMarkup:
    rows = [[types.InlineKeyboardButton(
        text=f"📦 Набор #{purchase.id} · {purchase.amount} CC",
        callback_data=f"author_bundle:purchase:{purchase.id}:0",
    )] for purchase in purchases]
    navigation = []
    if offset:
        navigation.append(types.InlineKeyboardButton(
            text="⬅️",
            callback_data=f"author_bundle:purchases:page:{max(0, offset - PAGE_SIZE)}",
        ))
    if offset + len(purchases) < total:
        navigation.append(types.InlineKeyboardButton(
            text="➡️",
            callback_data=f"author_bundle:purchases:page:{offset + PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([types.InlineKeyboardButton(text="↩️ Мои наборы", callback_data="author_bundle:list")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_bundle_composition(
    message: types.Message,
    state: FSMContext,
    *,
    author_id: int,
    bundle_id: int | None = None,
) -> None:
    data = await state.get_data()
    selected_value = data.get("bundle_circle_ids", [])
    selected_ids = {
        value for value in selected_value if isinstance(value, int)
    } if isinstance(selected_value, list) else set()
    offset = 0
    async with AsyncSessionLocal() as session:
        circles, total, offset = await available_author_circles_page(
            session,
            author_id,
            offset=offset,
            limit=PAGE_SIZE,
        )
    await state.set_state(CreatorBundle.circles)
    await state.update_data(
        bundle_author_id=author_id,
        bundle_id=bundle_id,
        bundle_circle_ids=list(selected_ids),
        bundle_circle_page=offset,
    )
    await message.answer(
        "Выберите одобренные кружки, которые войдут в набор. "
        "Нажмите «Готово» после выбора.",
        reply_markup=_circle_selection_keyboard(
            circles,
            selected_ids,
            offset,
            total,
            editing=bundle_id is not None,
            bundle_id=bundle_id,
        ),
    )


async def _show_owned_bundles(
    message: types.Message,
    telegram_id: int,
    *,
    page: int = 0,
) -> None:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            await message.answer("Сначала откройте /start.")
            return
        total = await session.scalar(
            select(func.count()).select_from(AuthorBundle).where(
                AuthorBundle.author_id == user.id
            )
        )
        total = total or 0
        start = min(
            max(0, (page // PAGE_SIZE) * PAGE_SIZE),
            max(0, ((total - 1) // PAGE_SIZE) * PAGE_SIZE),
        )
        current = list((await session.scalars(
            select(AuthorBundle)
            .where(AuthorBundle.author_id == user.id)
            .order_by(AuthorBundle.created_at.desc(), AuthorBundle.id.desc())
            .offset(start)
            .limit(PAGE_SIZE)
        )).all())
    rows = [
        [types.InlineKeyboardButton(
            text=f"{'🟢' if bundle.is_active else '⚪'} {bundle.name[:35]} · {_price_text(bundle.price)}",
            callback_data=f"author_bundle:manage:{bundle.id}",
        )]
        for bundle in current
    ]
    navigation = []
    if start:
        navigation.append(types.InlineKeyboardButton(
            text="⬅️",
            callback_data=f"author_bundle:list-page:{max(0, start - PAGE_SIZE)}",
        ))
    if start + len(current) < total:
        navigation.append(types.InlineKeyboardButton(
            text="➡️",
            callback_data=f"author_bundle:list-page:{start + PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.extend([
        [types.InlineKeyboardButton(text="➕ Создать набор", callback_data="author_bundle:create")],
        [types.InlineKeyboardButton(text="📦 Мои покупки", callback_data="author_bundle:purchases")],
        [types.InlineKeyboardButton(text="↩️ Профиль", callback_data="profile")],
    ])
    text = "<b>🎁 Мои авторские наборы</b>\n"
    text += (
        f"Показано {start + 1}–{start + len(current)} из {total}."
        if current
        else "Вы ещё не создали набор."
    )
    await message.answer(text, reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(CreatorBundle.name, F.text)
async def receive_bundle_name(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("bundle_author_id") is None:
        await state.clear()
        await message.answer("Сценарий создания устарел. Начните заново.")
        return
    try:
        name = validate_bundle_name(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(bundle_name=name)
    await state.set_state(CreatorBundle.description)
    await message.answer("Введите описание набора до 3000 символов или отправьте «-».")


@router.message(CreatorBundle.description, F.text)
async def receive_bundle_description(message: types.Message, state: FSMContext) -> None:
    value = "" if (message.text or "").strip() == "-" else message.text or ""
    try:
        description = validate_bundle_description(value)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.update_data(bundle_description=description)
    await state.set_state(CreatorBundle.cover)
    await message.answer("Отправьте фотографию-обложку или «-», чтобы пропустить.")


@router.message(CreatorBundle.cover, F.photo)
async def receive_bundle_cover(message: types.Message, state: FSMContext) -> None:
    await state.update_data(bundle_cover_file_id=message.photo[-1].file_id)
    data = await state.get_data()
    author_id = data.get("bundle_author_id")
    if not isinstance(author_id, int):
        await state.clear()
        await message.answer("Сценарий создания устарел. Начните заново.")
        return
    await _show_bundle_composition(message, state, author_id=author_id)


@router.message(CreatorBundle.cover, F.text == "-")
async def skip_bundle_cover(message: types.Message, state: FSMContext) -> None:
    await state.update_data(bundle_cover_file_id=None)
    data = await state.get_data()
    author_id = data.get("bundle_author_id")
    if not isinstance(author_id, int):
        await state.clear()
        await message.answer("Сценарий создания устарел. Начните заново.")
        return
    await _show_bundle_composition(message, state, author_id=author_id)


@router.callback_query(F.data == "author_bundle:list")
async def show_own_bundles(callback: types.CallbackQuery) -> None:
    await _show_owned_bundles(callback.message, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:list-page:"))
async def show_own_bundles_page(callback: types.CallbackQuery) -> None:
    page_text = (callback.data or "").rsplit(":", 1)[-1]
    if not page_text.isascii() or not page_text.isdecimal():
        await callback.answer("Некорректная страница", show_alert=True)
        return
    page = int(page_text)
    await _show_owned_bundles(callback.message, callback.from_user.id, page=page)
    await callback.answer()


@router.callback_query(F.data == "author_bundle:create")
async def create_bundle_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.update_data(bundle_author_telegram_id=callback.from_user.id)
    await state.set_state(CreatorBundle.name)
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
    if not user:
        await state.clear()
        await callback.answer("Сначала откройте /start", show_alert=True)
        return
    await state.update_data(bundle_author_id=user.id)
    await callback.message.answer("Введите название набора (до 128 символов).")
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:compose:"))
async def compose_bundle(callback: types.CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    author_id = data.get("bundle_author_id")
    if not isinstance(author_id, int):
        await callback.answer("Сценарий набора устарел", show_alert=True)
        return
    action_parts = (callback.data or "").split(":")
    action = action_parts[2] if len(action_parts) > 2 else ""
    selected_value = data.get("bundle_circle_ids", [])
    selected = {
        value for value in selected_value if isinstance(value, int)
    } if isinstance(selected_value, list) else set()
    offset = data.get("bundle_circle_page", 0)
    if not isinstance(offset, int):
        offset = 0

    async with AsyncSessionLocal() as session:
        owner = await session.scalar(
            select(User.id).where(
                User.id == author_id,
                User.telegram_id == callback.from_user.id,
            )
        )
        if not owner:
            await state.clear()
            await callback.answer("Нет доступа к этому набору", show_alert=True)
            return
        if action == "toggle":
            circle_id = _id(action_parts[3]) if len(action_parts) == 4 else None
            available_circle_id = await session.scalar(
                select(VideoCircle.id).where(
                    VideoCircle.id == circle_id,
                    VideoCircle.author_id == author_id,
                    VideoCircle.status == "approved",
                    VideoCircle.is_moderated.is_(True),
                )
            ) if circle_id is not None else None
            if available_circle_id is None:
                await callback.answer("Можно выбрать только свой одобренный кружок", show_alert=True)
                return
            if circle_id in selected:
                selected.remove(circle_id)
            else:
                selected.add(circle_id)
        elif action == "page":
            requested = _offset(action_parts[3]) if len(action_parts) == 4 else None
            if requested is None:
                await callback.answer("Некорректная страница", show_alert=True)
                return
            offset = requested
        elif action == "finish":
            if not selected:
                await callback.answer("Выберите хотя бы один кружок", show_alert=True)
                return
            bundle_id = data.get("bundle_id")
            if isinstance(bundle_id, int):
                try:
                    await update_author_bundle_items(
                        session, author_id, bundle_id, list(selected)
                    )
                    await session.commit()
                except ValueError as exc:
                    await session.rollback()
                    await callback.answer(str(exc), show_alert=True)
                    return
                await state.clear()
                await callback.message.answer(
                    "✅ Состав набора обновлён. Покупки, совершённые ранее, сохраняют прежний состав."
                )
                await callback.answer()
                return
            await state.set_state(CreatorBundle.price)
            await state.update_data(bundle_circle_ids=list(selected))
            await callback.message.answer("Укажите цену всего набора в CC (0 — бесплатно).")
            await callback.answer()
            return
        else:
            await callback.answer("Неизвестное действие", show_alert=True)
            return

        page_circles, total, offset = await available_author_circles_page(
            session,
            author_id,
            offset=offset,
            limit=PAGE_SIZE,
        )
    await state.update_data(
        bundle_circle_ids=list(selected),
        bundle_circle_page=offset,
    )
    await callback.message.edit_reply_markup(
        reply_markup=_circle_selection_keyboard(
            page_circles,
            selected,
            offset,
            total,
            editing=isinstance(data.get("bundle_id"), int),
            bundle_id=(
                data["bundle_id"]
                if isinstance(data.get("bundle_id"), int)
                else None
            ),
        )
    )
    await callback.answer()


@router.message(CreatorBundle.price, F.text)
async def receive_bundle_price(message: types.Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw.isascii() or not raw.isdecimal():
        await message.answer("Цена должна быть неотрицательным целым числом.")
        return
    try:
        price = validate_bundle_price(int(raw))
    except ValueError as exc:
        await message.answer(str(exc))
        return
    data = await state.get_data()
    author_id = data.get("bundle_author_id")
    circle_ids = data.get("bundle_circle_ids")
    name = data.get("bundle_name")
    description = data.get("bundle_description", "")
    cover = data.get("bundle_cover_file_id")
    if (
        not isinstance(author_id, int)
        or not isinstance(circle_ids, list)
        or not isinstance(name, str)
        or not all(isinstance(value, int) for value in circle_ids)
    ):
        await state.clear()
        await message.answer("Сценарий создания набора устарел. Начните заново.")
        return
    async with AsyncSessionLocal() as session:
        try:
            owner = await session.scalar(
                select(User.id).where(
                    User.id == author_id,
                    User.telegram_id == message.from_user.id,
                )
            )
            if not owner:
                await state.clear()
                await message.answer("Нет доступа к созданию этого набора.")
                return
            bundle = await create_author_bundle(
                session,
                author_id,
                name=name,
                description=str(description),
                cover_file_id=cover if isinstance(cover, str) else None,
                circle_ids=circle_ids,
                price=price,
            )
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await message.answer(str(exc))
            return
    await state.clear()
    await message.answer(
        f"✅ Набор «{escape(bundle.name)}» создан. "
        f"Кружков: {len(circle_ids)} · цена: {_price_text(bundle.price)}."
    )


@router.callback_query(F.data.startswith("author_bundle:manage:"))
async def manage_bundle(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Набор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        bundle = await session.scalar(
            select(AuthorBundle).where(
                AuthorBundle.id == bundle_id,
                AuthorBundle.author_id == owner.id if owner else False,
            )
        )
        if not owner or not bundle:
            await callback.answer("Набор не найден", show_alert=True)
            return
        item_count = await session.scalar(
            select(func.count()).select_from(AuthorBundleItem).where(
                AuthorBundleItem.bundle_id == bundle.id
            )
        )
        purchase_count = await session.scalar(
            select(func.count()).select_from(AuthorBundlePurchase).where(
                AuthorBundlePurchase.bundle_id == bundle.id
            )
        )
    text = (
        f"<b>{escape(bundle.name)}</b>\n"
        f"{escape(bundle.description)}\n"
        f"Цена: <b>{_price_text(bundle.price)}</b>\n"
        f"Кружков: <b>{item_count or 0}</b> · покупок: <b>{purchase_count or 0}</b>\n"
        f"Статус: <b>{'активен' if bundle.is_active else 'отключён'}</b>"
    )
    await callback.message.answer(
        text,
        reply_markup=_bundle_detail_keyboard(bundle),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:edit-"))
async def edit_bundle_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer("Некорректный набор", show_alert=True)
        return
    field, bundle_id = parts[1], _id(parts[2])
    if bundle_id is None:
        await callback.answer("Набор не найден", show_alert=True)
        return
    state_for = {
        "edit-name": (CreatorBundle.edit_name, "Введите новое название."),
        "edit-description": (CreatorBundle.edit_description, "Введите новое описание."),
        "edit-cover": (CreatorBundle.edit_cover, "Отправьте новую фотографию или «-», чтобы убрать обложку."),
        "edit-price": (CreatorBundle.edit_price, "Введите новую цену набора в CC."),
    }
    if field == "edit-circles":
        state_info = None
    else:
        state_info = state_for.get(field)
        if not state_info:
            await callback.answer("Неизвестное действие", show_alert=True)
            return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        bundle = await session.scalar(
            select(AuthorBundle).where(
                AuthorBundle.id == bundle_id,
                AuthorBundle.author_id == owner.id if owner else False,
            )
        )
        if not owner or not bundle:
            await callback.answer("Набор не найден", show_alert=True)
            return
        selected_ids = []
        if field == "edit-circles":
            selected_ids = list((await session.scalars(
                select(AuthorBundleItem.videocircle_id).where(
                    AuthorBundleItem.bundle_id == bundle.id,
                    AuthorBundleItem.videocircle_id.is_not(None),
                )
            )).all())
    await state.clear()
    await state.update_data(
        bundle_author_id=owner.id,
        bundle_id=bundle.id,
        bundle_circle_ids=selected_ids,
    )
    if field == "edit-circles":
        await _show_bundle_composition(
            callback.message,
            state,
            author_id=owner.id,
            bundle_id=bundle.id,
        )
    else:
        await state.set_state(state_info[0])
        await callback.message.answer(state_info[1])
    await callback.answer()


async def _save_bundle_field(
    message: types.Message,
    state: FSMContext,
    *,
    field: str,
    value: str | int | None,
) -> None:
    data = await state.get_data()
    author_id = data.get("bundle_author_id")
    bundle_id = data.get("bundle_id")
    if not isinstance(author_id, int) or not isinstance(bundle_id, int):
        await state.clear()
        await message.answer("Сценарий изменения набора устарел.")
        return
    try:
        async with AsyncSessionLocal() as session:
            owner = await session.scalar(
                select(User.id).where(
                    User.id == author_id,
                    User.telegram_id == message.from_user.id,
                )
            )
            if not owner:
                await state.clear()
                await message.answer("Нет доступа к этому набору.")
                return
            await update_author_bundle(
                session,
                author_id,
                bundle_id,
                field=field,
                value=value,
            )
            await session.commit()
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.clear()
    await message.answer(
        "✅ Изменение сохранено. Ранее совершённые покупки сохраняют прежний состав."
    )


@router.message(CreatorBundle.edit_name, F.text)
async def edit_bundle_name(message: types.Message, state: FSMContext) -> None:
    try:
        value = validate_bundle_name(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await _save_bundle_field(message, state, field="name", value=value)


@router.message(CreatorBundle.edit_description, F.text)
async def edit_bundle_description(message: types.Message, state: FSMContext) -> None:
    try:
        value = validate_bundle_description(message.text or "")
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await _save_bundle_field(message, state, field="description", value=value)


@router.message(CreatorBundle.edit_price, F.text)
async def edit_bundle_price(message: types.Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw.isascii() or not raw.isdecimal():
        await message.answer("Цена должна быть неотрицательным целым числом.")
        return
    try:
        value = validate_bundle_price(int(raw))
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await _save_bundle_field(message, state, field="price", value=value)


@router.message(CreatorBundle.edit_cover, F.photo)
async def edit_bundle_cover(message: types.Message, state: FSMContext) -> None:
    await _save_bundle_field(
        message,
        state,
        field="cover_file_id",
        value=message.photo[-1].file_id,
    )


@router.message(CreatorBundle.edit_cover, F.text == "-")
async def remove_bundle_cover(message: types.Message, state: FSMContext) -> None:
    await _save_bundle_field(
        message,
        state,
        field="cover_file_id",
        value=None,
    )


@router.callback_query(F.data.startswith("author_bundle:toggle:"))
async def toggle_bundle(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Набор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(select(User).where(
            User.telegram_id == callback.from_user.id
        ))
        bundle = await session.scalar(select(AuthorBundle).where(
            AuthorBundle.id == bundle_id,
            AuthorBundle.author_id == owner.id if owner else False,
        ))
        if not owner or not bundle:
            await callback.answer("Набор не найден", show_alert=True)
            return
        bundle.is_active = not bundle.is_active
        await session.commit()
        active = bundle.is_active
    await callback.answer("Набор активирован" if active else "Набор отключён")


@router.callback_query(F.data.startswith("author_bundle:delete:"))
async def delete_bundle_prompt(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Набор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(select(User).where(
            User.telegram_id == callback.from_user.id
        ))
        bundle = await session.scalar(select(AuthorBundle).where(
            AuthorBundle.id == bundle_id,
            AuthorBundle.author_id == owner.id if owner else False,
        ))
        if not owner or not bundle:
            await callback.answer("Набор не найден", show_alert=True)
            return
        purchases = await session.scalar(select(func.count()).select_from(
            AuthorBundlePurchase
        ).where(AuthorBundlePurchase.bundle_id == bundle.id))
    await callback.message.answer(
        f"Удалить «{escape(bundle.name)}»? Новые покупки прекратятся. "
        f"Состав {purchases or 0} прошлых покупок останется доступен.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(
                text="🗑 Подтвердить удаление",
                callback_data=f"author_bundle:delete-confirm:{bundle.id}",
            )],
            [types.InlineKeyboardButton(
                text="↩️ Отмена",
                callback_data=f"author_bundle:manage:{bundle.id}",
            )],
        ]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:delete-confirm:"))
async def delete_bundle(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Набор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(select(User).where(
            User.telegram_id == callback.from_user.id
        ))
        bundle = await session.scalar(select(AuthorBundle).where(
            AuthorBundle.id == bundle_id,
            AuthorBundle.author_id == owner.id if owner else False,
        ))
        if not owner or not bundle:
            await callback.answer("Набор не найден", show_alert=True)
            return
        await session.delete(bundle)
        await session.commit()
    await callback.message.edit_text(
        "Набор удалён. Снимки содержимого предыдущих покупок сохранены."
    )
    await callback.answer("Удалено")


@router.callback_query(F.data.startswith("author_bundle:public:"))
async def show_public_bundles(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    author_id = _id(parts[2]) if len(parts) in {3, 4} else None
    offset_text = parts[3] if len(parts) == 4 else "0"
    if (
        author_id is None
        or not offset_text.isascii()
        or not offset_text.isdecimal()
    ):
        await callback.answer("Автор не найден", show_alert=True)
        return
    requested_offset = int(offset_text)
    async with AsyncSessionLocal() as session:
        author = await session.get(User, author_id)
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == author_id)
        )
        if (
            not author
            or author.is_blocked
            or not profile
            or profile.is_hidden
            or not profile_is_public(profile)
        ):
            await callback.answer("Наборы автора недоступны", show_alert=True)
            return
        total = await session.scalar(
            select(func.count()).select_from(AuthorBundle).where(
                AuthorBundle.author_id == author_id,
                AuthorBundle.is_active.is_(True),
            )
        )
        total = total or 0
        offset = min(
            max(0, (requested_offset // PAGE_SIZE) * PAGE_SIZE),
            max(0, ((total - 1) // PAGE_SIZE) * PAGE_SIZE),
        )
        bundles = list((await session.scalars(
            select(AuthorBundle)
            .where(
                AuthorBundle.author_id == author_id,
                AuthorBundle.is_active.is_(True),
            )
            .order_by(AuthorBundle.created_at.desc(), AuthorBundle.id.desc())
            .offset(offset)
            .limit(PAGE_SIZE)
        )).all())
    rows = [[types.InlineKeyboardButton(
        text=f"🎁 {bundle.name[:38]} · {_price_text(bundle.price)}",
        callback_data=f"author_bundle:buy:{bundle.id}",
    )] for bundle in bundles]
    navigation = []
    if offset:
        navigation.append(types.InlineKeyboardButton(
            text="⬅️",
            callback_data=f"author_bundle:public:{author_id}:{max(0, offset - PAGE_SIZE)}",
        ))
    if offset + len(bundles) < total:
        navigation.append(types.InlineKeyboardButton(
            text="➡️",
            callback_data=f"author_bundle:public:{author_id}:{offset + PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.extend([
        [types.InlineKeyboardButton(
            text="👤 Профиль автора",
            callback_data=f"profile_author:{author_id}",
        )],
        [types.InlineKeyboardButton(
            text="🏠 Главное меню",
            callback_data="menu",
        )],
    ])
    text = (
        f"🎁 <b>Авторские наборы</b> · {offset + 1}–"
        f"{offset + len(bundles)} из {total}"
        if bundles
        else "🎁 <b>У автора пока нет активных наборов</b>"
    )
    reply_markup = types.InlineKeyboardMarkup(inline_keyboard=rows)
    if len(parts) == 4:
        await callback.message.edit_text(text, reply_markup=reply_markup)
    else:
        await callback.message.answer(text, reply_markup=reply_markup)
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:buy:"))
async def confirm_bundle_purchase(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Набор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        bundle = await session.get(AuthorBundle, bundle_id)
        if not buyer or not bundle or not bundle.is_active:
            await callback.answer("Набор больше недоступен", show_alert=True)
            return
        author_profile = await session.scalar(
            select(CreatorProfile).where(
                CreatorProfile.user_id == bundle.author_id
            )
        )
        author = await session.get(User, bundle.author_id)
        if (
            not author
            or author.is_blocked
            or not author_profile
            or author_profile.is_hidden
            or not profile_is_public(author_profile)
        ):
            await callback.answer("Набор автора недоступен", show_alert=True)
            return
        existing = await session.scalar(select(AuthorBundlePurchase).where(
            AuthorBundlePurchase.buyer_id == buyer.id,
            AuthorBundlePurchase.bundle_id == bundle.id,
        ))
        if existing:
            await callback.answer("Набор уже приобретён без повторного списания", show_alert=True)
            return
        count = await session.scalar(select(func.count()).select_from(
            AuthorBundleItem
        ).join(
            VideoCircle, VideoCircle.id == AuthorBundleItem.videocircle_id
        ).where(
            AuthorBundleItem.bundle_id == bundle.id,
            VideoCircle.author_id == bundle.author_id,
            VideoCircle.status == "approved",
            VideoCircle.is_moderated.is_(True),
        ))
        if not count:
            await callback.answer("В наборе нет доступных одобренных кружков", show_alert=True)
            return
    rows = [[types.InlineKeyboardButton(
        text="✅ Подтвердить покупку",
        callback_data=f"author_bundle:buy-confirm:{bundle_id}:{bundle.price}",
    )], [types.InlineKeyboardButton(
        text="❌ Отмена",
        callback_data=f"author_bundle:public:{bundle.author_id}",
    )]]
    if bundle.cover_file_id:
        await callback.message.answer_photo(
            bundle.cover_file_id,
            caption=f"🎁 <b>{escape(bundle.name)}</b>",
        )
    await callback.message.answer(
        f"<b>{escape(bundle.name)}</b>\n"
        f"{escape(bundle.description)}\n"
        f"Кружков: <b>{count}</b>\n"
        f"Цена: <b>{_price_text(bundle.price)}</b>\n"
        f"Ваш баланс: <b>{buyer.balance} CC</b>\n\n"
        "После покупки текущий состав будет сохранён для вас навсегда.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:buy-confirm:"))
async def buy_bundle(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    bundle_id = _id(parts[2]) if len(parts) == 4 else None
    expected_price_text = parts[3] if len(parts) == 4 else ""
    if (
        bundle_id is None
        or not expected_price_text.isascii()
        or not expected_price_text.isdecimal()
    ):
        await callback.answer("Набор не найден", show_alert=True)
        return
    expected_price = int(expected_price_text)
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not buyer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            purchase, items, created = await purchase_author_bundle(
                session,
                buyer,
                bundle_id,
                expected_price=expected_price,
            )
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    text = (
        "✅ Набор куплен.\n"
        if created
        else "Этот набор уже был куплен — повторного списания нет.\n"
    )
    text += (
        f"Кружков сохранено: <b>{len(items)}</b>\n"
        f"Списано: <b>{purchase.amount} CC</b>\n"
        f"Баланс: <b>{buyer.balance} CC</b>"
    )
    await callback.message.answer(
        text,
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
            types.InlineKeyboardButton(
                text="📦 Открыть сохранённый состав",
                callback_data=f"author_bundle:purchase:{purchase.id}:0",
            )
        ]]),
    )
    await callback.answer("Покупка завершена" if created else "Уже приобретено")


@router.callback_query(F.data == "author_bundle:purchases")
async def show_bundle_purchases(callback: types.CallbackQuery) -> None:
    await _show_bundle_purchases_page(callback, 0, edit=False)


@router.callback_query(F.data.startswith("author_bundle:purchases:page:"))
async def show_bundle_purchases_page(callback: types.CallbackQuery) -> None:
    page_text = (callback.data or "").rsplit(":", 1)[-1]
    if not page_text.isascii() or not page_text.isdecimal():
        await callback.answer("Некорректная страница", show_alert=True)
        return
    await _show_bundle_purchases_page(callback, int(page_text), edit=True)


async def _show_bundle_purchases_page(
    callback: types.CallbackQuery,
    offset: int,
    *,
    edit: bool,
) -> None:
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not buyer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        total = await session.scalar(
            select(func.count()).select_from(AuthorBundlePurchase).where(
                AuthorBundlePurchase.buyer_id == buyer.id
            )
        )
        total = total or 0
        offset = min(
            max(0, (offset // PAGE_SIZE) * PAGE_SIZE),
            max(0, ((total - 1) // PAGE_SIZE) * PAGE_SIZE),
        )
        purchases = list((await session.scalars(
            select(AuthorBundlePurchase)
            .where(AuthorBundlePurchase.buyer_id == buyer.id)
            .order_by(
                AuthorBundlePurchase.created_at.desc(),
                AuthorBundlePurchase.id.desc(),
            )
            .offset(offset)
            .limit(PAGE_SIZE)
        )).all())
    text = (
        "<b>📦 Купленные авторские наборы</b>\n"
        + (
            f"Покупки {offset + 1}–{offset + len(purchases)} из {total}."
            if purchases
            else "Покупок пока нет."
        )
    )
    reply_markup = _bundle_purchases_keyboard(purchases, offset, total)
    if edit:
        await callback.message.edit_text(text, reply_markup=reply_markup)
    else:
        await callback.message.answer(text, reply_markup=reply_markup)
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:purchase:"))
async def show_purchase_items(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    purchase_id = _id(parts[2]) if len(parts) > 2 else None
    offset = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    if purchase_id is None:
        await callback.answer("Покупка не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        purchase = await session.scalar(select(AuthorBundlePurchase).where(
            AuthorBundlePurchase.id == purchase_id,
            AuthorBundlePurchase.buyer_id == buyer.id if buyer else False,
        ))
        if not buyer or not purchase:
            await callback.answer("Покупка не найдена", show_alert=True)
            return
        total = await session.scalar(select(func.count()).select_from(
            AuthorBundlePurchaseItem
        ).where(AuthorBundlePurchaseItem.purchase_id == purchase.id))
    if not total:
        await callback.answer("В сохранённой покупке нет кружков", show_alert=True)
        return
    await callback.message.answer(
        f"Сохранённый состав покупки #{purchase.id}: {total} кружков.",
        reply_markup=_purchase_keyboard(purchase.id, offset, total),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:open-item:"))
async def open_purchased_item(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    purchase_id = _id(parts[2]) if len(parts) > 2 else None
    item_index = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else -1
    if purchase_id is None or item_index < 0:
        await callback.answer("Кружок не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        purchase = await session.scalar(select(AuthorBundlePurchase).where(
            AuthorBundlePurchase.id == purchase_id,
            AuthorBundlePurchase.buyer_id == buyer.id if buyer else False,
        ))
        item = None
        if purchase:
            item = await session.scalar(
                select(AuthorBundlePurchaseItem)
                .where(AuthorBundlePurchaseItem.purchase_id == purchase.id)
                .order_by(AuthorBundlePurchaseItem.id)
                .offset(item_index)
                .limit(1)
            )
        if not buyer or not purchase or not item:
            await callback.answer("Покупка или кружок не найдены", show_alert=True)
            return
    await callback.message.answer_video_note(item.file_id)
    label = escape(item.title or f"Кружок из набора #{purchase_id}")
    if item.description:
        label += f"\n{escape(item.description)}"
    await callback.message.answer(label)
    await callback.answer()
