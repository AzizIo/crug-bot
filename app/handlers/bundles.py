from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import exists, func, select

from app.db import AsyncSessionLocal
from app.handlers.states import CreatorBundle
from app.models.author_bundle import AuthorBundle, AuthorBundlePurchase, AuthorBundlePurchaseItem
from app.models.creator_profile import CreatorProfile
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.services.bundles import (
    get_or_create_full_author_bundle,
    purchase_author_bundle,
    update_author_bundle,
    validate_bundle_price,
)
from app.services.marketplace import is_public_author, profile_is_public
from app.utils.callbacks import parse_bounded_int

router = Router(name="author_bundles")
PAGE_SIZE = 20


def _id(value: str) -> int | None:
    return parse_bounded_int(value, minimum=1)


def _offset(value: str) -> int | None:
    return parse_bounded_int(value, minimum=0)


def _price_text(price: int) -> str:
    return "бесплатно" if price == 0 else f"{price} CC"


def _bundle_purchases_keyboard(
    purchases: list[AuthorBundlePurchase],
    offset: int,
    total: int,
) -> types.InlineKeyboardMarkup:
    rows = [[types.InlineKeyboardButton(
        text=f"📦 Покупка #{purchase.id} · {purchase.amount} CC",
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
    rows.append([types.InlineKeyboardButton(
        text="↩️ Мои наборы",
        callback_data="author_bundle:list",
    )])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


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
    rows.append([types.InlineKeyboardButton(
        text="↩️ Мои покупки",
        callback_data="author_bundle:purchases",
    )])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


def _owned_bundle_keyboard(bundle: AuthorBundle, circle_count: int) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(
            text="💰 Изменить цену полного набора",
            callback_data=f"author_bundle:price:{bundle.id}",
        )],
        [types.InlineKeyboardButton(
            text="⏸ Отключить продажи" if bundle.is_active else "🟢 Открыть продажи",
            callback_data=f"author_bundle:toggle:{bundle.id}",
        )],
        [types.InlineKeyboardButton(
            text="👁 Предпросмотр коллекции",
            callback_data=f"author_bundle:public:{bundle.author_id}",
        )],
        [types.InlineKeyboardButton(
            text="📦 Мои покупки",
            callback_data="author_bundle:purchases",
        )],
        [types.InlineKeyboardButton(
            text="↩️ Профиль",
            callback_data="profile",
        )],
    ])


async def _show_owned_bundle(message: types.Message, telegram_id: int) -> None:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            await message.answer("Сначала откройте /start.")
            return
        try:
            bundle, circles = await get_or_create_full_author_bundle(session, user.id)
        except ValueError as exc:
            await session.rollback()
            await message.answer(str(exc))
            return
        purchase_count = await session.scalar(
            select(func.count()).select_from(AuthorBundlePurchase).where(
                AuthorBundlePurchase.bundle_id == bundle.id
            )
        )
        await session.commit()
        circle_count = len(circles)
        price = bundle.price
        active = bundle.is_active
        author_id = user.id
        bundle_id = bundle.id

    text = (
        "<b>🎁 МОЯ ПОЛНАЯ КОЛЛЕКЦИЯ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "📌 <b>Как устроен набор</b>\n"
        "В него автоматически входят все ваши одобренные и опубликованные кружки. "
        "Вручную выбирать состав не нужно — новые одобренные видео добавятся сами.\n\n"
        "📊 <b>Статистика</b>\n"
        f"🎬 Кружков: <b>{circle_count}</b>\n"
        f"🛒 Покупок: <b>{purchase_count or 0}</b>\n"
        f"💰 Цена набора: <b>{_price_text(price)}</b>\n"
        f"🔔 Продажи: <b>{'открыты' if active else 'выключены'}</b>\n\n"
        "💎 <b>Доход автора</b>\n"
        "С оплаченной части покупок наборов, просмотров и открытий контакта автору начисляется 40% в отдельном балансе Stars. "
        "Бонусные и промо-CC не учитываются.\n"
        "✍️ Вывод Stars — вручную после заявки в разделе «Финансы автора».\n"
        "🎬 Просмотр кружка стоит 2 CC."
    )
    bundle_for_keyboard = AuthorBundle(
        id=bundle_id,
        author_id=author_id,
        name="Полная коллекция",
        description="",
        price=price,
        is_active=active,
        is_full_collection=True,
    )
    await message.answer(
        text,
        reply_markup=_owned_bundle_keyboard(bundle_for_keyboard, circle_count),
    )


async def _begin_price_edit(
    callback: types.CallbackQuery,
    state: FSMContext,
    bundle_id: int,
) -> None:
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        bundle = await session.scalar(
            select(AuthorBundle).where(
                AuthorBundle.id == bundle_id,
                AuthorBundle.author_id == owner.id if owner else False,
                AuthorBundle.is_full_collection.is_(True),
            )
        )
        if not owner or not bundle:
            await callback.answer("Полная коллекция не найдена", show_alert=True)
            return
        author_id = owner.id
        current_price = bundle.price
    await state.clear()
    await state.set_state(CreatorBundle.edit_price)
    await state.update_data(bundle_author_id=author_id, bundle_id=bundle_id)
    await callback.message.answer(
        f"Введите новую цену за всю коллекцию в CC.\n"
        f"Сейчас: <b>{_price_text(current_price)}</b>\n"
        "Введите целое число от 0. Значение 0 означает бесплатную коллекцию."
    )
    await callback.answer()


@router.callback_query(F.data == "author_bundle:list")
async def show_own_bundles(callback: types.CallbackQuery, state: FSMContext) -> None:
    # Clear stale FSM data from the removed manual-composition flow.
    await state.clear()
    await _show_owned_bundle(callback.message, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:list-page:"))
async def show_own_bundles_page(callback: types.CallbackQuery) -> None:
    await _show_owned_bundle(callback.message, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data == "author_bundle:create")
async def create_bundle_start(callback: types.CallbackQuery) -> None:
    # Backward-compatible callback: there is exactly one full collection per author.
    await _show_owned_bundle(callback.message, callback.from_user.id)
    await callback.answer("У вас одна общая коллекция всех одобренных кружков")


@router.callback_query(F.data.startswith("author_bundle:manage:"))
async def manage_bundle(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Коллекция не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        bundle = await session.scalar(
            select(AuthorBundle).where(
                AuthorBundle.id == bundle_id,
                AuthorBundle.author_id == owner.id if owner else False,
                AuthorBundle.is_full_collection.is_(True),
            )
        )
    if not owner or not bundle:
        await callback.answer("Коллекция не найдена", show_alert=True)
        return
    await _show_owned_bundle(callback.message, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:price:"))
async def set_bundle_price(callback: types.CallbackQuery, state: FSMContext) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Коллекция не найдена", show_alert=True)
        return
    await _begin_price_edit(callback, state, bundle_id)


@router.callback_query(F.data.startswith("author_bundle:edit-price:"))
async def legacy_edit_bundle_price(callback: types.CallbackQuery, state: FSMContext) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Коллекция не найдена", show_alert=True)
        return
    await _begin_price_edit(callback, state, bundle_id)


@router.message(CreatorBundle.edit_price, F.text)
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
    bundle_id = data.get("bundle_id")
    if not isinstance(author_id, int) or not isinstance(bundle_id, int):
        await state.clear()
        await message.answer("Сценарий изменения цены устарел. Откройте «Мои наборы» ещё раз.")
        return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(
            select(User.id).where(
                User.id == author_id,
                User.telegram_id == message.from_user.id,
            )
        )
        if not owner:
            await state.clear()
            await message.answer("Нет доступа к этой коллекции.")
            return
        try:
            await update_author_bundle(
                session,
                author_id,
                bundle_id,
                field="price",
                value=price,
            )
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await message.answer(str(exc))
            return
    await state.clear()
    await message.answer(
        f"✅ Цена полной коллекции сохранена: <b>{_price_text(price)}</b>. "
        "Цена отдельных кружков не меняется — один просмотр стоит 1 CC."
    )


@router.callback_query(F.data.startswith("author_bundle:toggle:"))
async def toggle_bundle(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Коллекция не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        owner = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        bundle = await session.scalar(
            select(AuthorBundle).where(
                AuthorBundle.id == bundle_id,
                AuthorBundle.author_id == owner.id if owner else False,
                AuthorBundle.is_full_collection.is_(True),
            ).with_for_update()
        )
        if not owner or not bundle:
            await callback.answer("Коллекция не найдена", show_alert=True)
            return
        if not bundle.is_active:
            profile = await session.scalar(
                select(CreatorProfile).where(CreatorProfile.user_id == owner.id)
            )
            circles = list((await session.scalars(
                select(VideoCircle.id).where(
                    VideoCircle.author_id == owner.id,
                    VideoCircle.status == "approved",
                    VideoCircle.is_moderated.is_(True),
                ).limit(1)
            )).all())
            if not circles:
                await callback.answer("Сначала опубликуйте хотя бы один одобренный кружок", show_alert=True)
                return
            if not profile or profile.is_hidden or not profile_is_public(profile):
                await callback.answer("Сначала опубликуйте и одобрите свой профиль", show_alert=True)
                return
        bundle.is_active = not bundle.is_active
        active = bundle.is_active
        await session.commit()
    await callback.answer("Продажи полной коллекции открыты" if active else "Продажи отключены")
    await _show_owned_bundle(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("author_bundle:public:"))
async def show_public_bundles(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    author_id = _id(parts[2]) if len(parts) in {3, 4} else None
    offset_text = parts[3] if len(parts) == 4 else "0"
    if author_id is None or _offset(offset_text) is None:
        await callback.answer("Автор не найден", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        author = await session.get(User, author_id)
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == author_id)
        )
        bundle = await session.scalar(
            select(AuthorBundle).where(
                AuthorBundle.author_id == author_id,
                AuthorBundle.is_full_collection.is_(True),
                AuthorBundle.is_active.is_(True),
            )
        )
        if (
            not is_public_author(author)
            or not profile
            or profile.is_hidden
            or not profile_is_public(profile)
            or not bundle
        ):
            await callback.answer("Полная коллекция автора недоступна", show_alert=True)
            return
        circles = list((await session.scalars(
            select(VideoCircle.id).where(
                VideoCircle.author_id == author_id,
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            ).order_by(VideoCircle.id)
        )).all())
        if not circles:
            await callback.answer("У автора пока нет одобренных кружков", show_alert=True)
            return
        if author.id == (await session.scalar(
            select(User.id).where(User.telegram_id == callback.from_user.id)
        )):
            await callback.answer("Это ваша собственная коллекция", show_alert=True)
            return
        count = len(circles)
        price = bundle.price
        bundle_id = bundle.id
        name = "Полная коллекция"
        await session.commit()
    rows = [[types.InlineKeyboardButton(
        text=f"🎁 Купить всю коллекцию · {_price_text(price)}",
        callback_data=f"author_bundle:buy:{bundle_id}",
    )], [types.InlineKeyboardButton(
        text="👤 Профиль автора",
        callback_data=f"profile_author:{author_id}",
    )], [types.InlineKeyboardButton(
        text="🏠 Главное меню",
        callback_data="menu",
    )]]
    text = (
        f"<b>🎁 {name.upper()}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 <b>Автор:</b> {escape(profile.nickname)}\n"
        f"🎬 <b>Одобренных кружков:</b> {count}\n"
        f"💰 <b>Цена:</b> {_price_text(price)} за всю коллекцию\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📦 <b>Что входит в покупку</b>\n"
        "Все одобренные кружки автора на момент оплаты. "
        "Новые публикации после покупки в сохранённый состав не добавляются."
    )
    await callback.message.answer(
        text,
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:buy:"))
async def confirm_bundle_purchase(callback: types.CallbackQuery) -> None:
    bundle_id = _id((callback.data or "").rsplit(":", 1)[-1])
    if bundle_id is None:
        await callback.answer("Коллекция не найдена", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        bundle = await session.scalar(
            select(AuthorBundle).where(
                AuthorBundle.id == bundle_id,
                AuthorBundle.is_full_collection.is_(True),
                AuthorBundle.is_active.is_(True),
            )
        )
        if not buyer or not bundle:
            await callback.answer("Коллекция больше недоступна", show_alert=True)
            return
        author = await session.get(User, bundle.author_id)
        profile = await session.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == bundle.author_id)
        )
        if (
            not is_public_author(author)
            or not profile
            or profile.is_hidden
            or not profile_is_public(profile)
        ):
            await callback.answer("Коллекция автора недоступна", show_alert=True)
            return
        if buyer.id == author.id:
            await callback.answer("Нельзя купить собственную коллекцию", show_alert=True)
            return
        existing = await session.scalar(select(AuthorBundlePurchase).where(
            AuthorBundlePurchase.buyer_id == buyer.id,
            AuthorBundlePurchase.bundle_id == bundle.id,
        ))
        if existing:
            await callback.answer("Коллекция уже приобретена без повторного списания", show_alert=True)
            return
        count = await session.scalar(
            select(func.count()).select_from(VideoCircle).where(
                VideoCircle.author_id == bundle.author_id,
                VideoCircle.status == "approved",
                VideoCircle.is_moderated.is_(True),
            )
        )
        if not count:
            await callback.answer("У автора пока нет одобренных кружков", show_alert=True)
            return
        expected_price = bundle.price
        price = bundle.price
        balance = buyer.balance
        author_id = bundle.author_id
    rows = [[types.InlineKeyboardButton(
        text="✅ Подтвердить покупку",
        callback_data=f"author_bundle:buy-confirm:{bundle_id}:{expected_price}",
    )], [types.InlineKeyboardButton(
        text="❌ Отмена",
        callback_data=f"author_bundle:public:{author_id}",
    )]]
    await callback.message.answer(
        "<b>🛒 ПОДТВЕРЖДЕНИЕ ПОКУПКИ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"🎬 Кружков в коллекции: <b>{count}</b>\n"
        f"💰 К оплате: <b>{_price_text(price)}</b>\n"
        f"👛 Ваш баланс: <b>{balance} CC</b>\n\n"
        "📦 Состав коллекции будет зафиксирован на момент оплаты.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:buy-confirm:"))
async def buy_bundle(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    bundle_id = _id(parts[2]) if len(parts) == 4 else None
    expected_text = parts[3] if len(parts) == 4 else ""
    if bundle_id is None or not expected_text.isascii() or not expected_text.isdecimal():
        await callback.answer("Коллекция не найдена", show_alert=True)
        return
    buyer_telegram_id = callback.from_user.id
    async with AsyncSessionLocal() as session:
        buyer = await session.scalar(
            select(User).where(User.telegram_id == buyer_telegram_id)
        )
        if not buyer:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            purchase, items, created = await purchase_author_bundle(
                session,
                buyer,
                bundle_id,
                expected_price=int(expected_text),
            )
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
        balance = buyer.balance
    text = (
        "<b>🎉 КОЛЛЕКЦИЯ КУПЛЕНА!</b>\n"
        if created
        else "<b>✅ КОЛЛЕКЦИЯ УЖЕ ЕСТЬ У ВАС</b>\n"
    )
    text += (
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"📦 Сохранено кружков: <b>{len(items)}</b>\n"
        f"💰 Списано: <b>{purchase.amount} CC</b>\n"
        f"👛 Остаток баланса: <b>{balance} CC</b>\n\n"
        "Откройте сохранённый состав кнопкой ниже."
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
    offset = _offset(page_text)
    if offset is None:
        await callback.answer("Некорректная страница", show_alert=True)
        return
    await _show_bundle_purchases_page(callback, offset, edit=True)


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
            .order_by(AuthorBundlePurchase.created_at.desc(), AuthorBundlePurchase.id.desc())
            .offset(offset)
            .limit(PAGE_SIZE)
        )).all())
    text = (
        "<b>📦 Купленные полные коллекции</b>\n"
        + (
            f"Покупки {offset + 1}–{offset + len(purchases)} из {total}."
            if purchases
            else "Покупок пока нет."
        )
    )
    markup = _bundle_purchases_keyboard(purchases, offset, total)
    if edit:
        await callback.message.edit_text(text, reply_markup=markup)
    else:
        await callback.message.answer(text, reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:purchase:"))
async def show_purchase_items(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    purchase_id = _id(parts[2]) if len(parts) > 2 else None
    offset = _offset(parts[3]) if len(parts) > 3 else 0
    if purchase_id is None or offset is None:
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
        total = total or 0
    if not total:
        await callback.answer("В сохранённой покупке нет кружков", show_alert=True)
        return
    offset = min(
        max(0, (offset // PAGE_SIZE) * PAGE_SIZE),
        max(0, ((total - 1) // PAGE_SIZE) * PAGE_SIZE),
    )
    await callback.message.answer(
        f"Сохранённый состав покупки #{purchase.id}: {total} кружков.",
        reply_markup=_purchase_keyboard(purchase.id, offset, total),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:open-item:"))
async def open_purchased_item(callback: types.CallbackQuery) -> None:
    parts = (callback.data or "").split(":")
    purchase_id = _id(parts[2]) if len(parts) > 2 else None
    item_index = _offset(parts[3]) if len(parts) > 3 else None
    if purchase_id is None or item_index is None:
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
        if (
            buyer
            and purchase
            and item
            and item.videocircle_id is not None
        ):
            # A purchased bundle stores a snapshot of Telegram's file_id, but
            # moderation must still revoke access to content removed later.
            available_circle_id = await session.scalar(
                select(VideoCircle.id).where(
                    VideoCircle.id == item.videocircle_id,
                    VideoCircle.author_id == purchase.author_id,
                    VideoCircle.status == "approved",
                    VideoCircle.is_moderated.is_(True),
                    ~exists().where(
                        User.id == VideoCircle.author_id,
                        User.is_blocked.is_(True),
                    ),
                )
            )
        else:
            available_circle_id = None
        if not buyer or not purchase or not item:
            await callback.answer("Покупка или кружок не найдены", show_alert=True)
            return
        if not available_circle_id:
            await callback.answer(
                "Этот кружок больше недоступен после проверки модерацией.",
                show_alert=True,
            )
            return
    await callback.message.answer_video_note(
        item.file_id,
        protect_content=True,
    )
    label = escape(item.title or f"Кружок из коллекции #{purchase_id}")
    if item.description:
        label += f"\n{escape(item.description)}"
    await callback.message.answer(label)
    await callback.answer()


@router.callback_query(F.data.startswith("author_bundle:compose:"))
@router.callback_query(F.data.startswith(("author_bundle:edit-name:", "author_bundle:edit-description:", "author_bundle:edit-cover:", "author_bundle:edit-circles:", "author_bundle:delete:", "author_bundle:delete-confirm:")))
async def reject_legacy_bundle_management(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> None:
    await state.clear()
    await callback.answer(
        "Состав полной коллекции формируется автоматически. Изменять можно только её цену.",
        show_alert=True,
    )
