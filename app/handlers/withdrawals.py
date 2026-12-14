import os
from datetime import datetime
from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from sqlalchemy import func, select

from app.db import AsyncSessionLocal
from app.handlers.states import CreatorWithdrawalFlow
from app.models.creator_withdrawal import CreatorWithdrawal
from app.models.user import User
from app.services.admin_notifications import notify_admins
from app.utils.callbacks import parse_bounded_int
from app.utils.telegram_ids import parse_telegram_id_list
from app.services.withdrawals import (
    complete_withdrawal,
    create_withdrawal_request,
    reject_withdrawal,
)
from app.services.payouts import payouts_enabled

router = Router(name="creator_withdrawals")
PAGE_SIZE = 20
METHOD_LABELS = {"stars": "Telegram Stars", "ton": "TON"}


def _admin_ids() -> set[int]:
    return parse_telegram_id_list(os.getenv("ADMIN_IDS", ""))


def _user_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="⭐ Telegram Stars", callback_data="creator:withdrawal:method:stars")],
        [types.InlineKeyboardButton(text="💎 TON", callback_data="creator:withdrawal:method:ton")],
        [types.InlineKeyboardButton(text="📋 История заявок", callback_data="creator:withdrawal:history")],
        [types.InlineKeyboardButton(text="◀️ В профиль", callback_data="profile")],
    ])


def _admin_queue_keyboard(requests: list[CreatorWithdrawal], offset: int, total: int) -> types.InlineKeyboardMarkup:
    rows = [[types.InlineKeyboardButton(
        text=f"#{item.id} · {item.amount_vc} VC · {METHOD_LABELS[item.method]}",
        callback_data=f"admin:withdrawal:view:{item.id}",
    )] for item in requests]
    nav = []
    if offset:
        nav.append(types.InlineKeyboardButton(text="⬅️", callback_data=f"admin:withdrawals:page:{max(0, offset-PAGE_SIZE)}"))
    if offset + len(requests) < total:
        nav.append(types.InlineKeyboardButton(text="➡️", callback_data=f"admin:withdrawals:page:{offset+PAGE_SIZE}"))
    if nav:
        rows.append(nav)
    rows.append([types.InlineKeyboardButton(text="↩️ В раздел пользователей", callback_data="admin:group:users")])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


async def _redirect_legacy_withdrawal_to_stars(message, state: FSMContext | None = None) -> None:
    if state is not None:
        await state.clear()
    from app.handlers.creator_finance import _send_finance

    await _send_finance(message, message.from_user.id)


def _request_keyboard(request_id: int) -> types.InlineKeyboardMarkup:
    rows = []
    if payouts_enabled():
        rows.append([types.InlineKeyboardButton(
            text="✅ Выплата выполнена",
            callback_data=f"admin:withdrawal:paid-confirm:{request_id}",
        )])
    rows.extend([
        [types.InlineKeyboardButton(
            text="❌ Отклонить и вернуть VC",
            callback_data=f"admin:withdrawal:reject:{request_id}",
        )],
        [types.InlineKeyboardButton(text="⬅️ К заявкам", callback_data="admin:withdrawals")],
    ])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "creator:withdrawal:start")
async def start_withdrawal(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Открываю новый баланс автора в Stars.")
    if callback.message is not None and hasattr(callback.message, "chat") and hasattr(callback.message, "answer"):
        await _redirect_legacy_withdrawal_to_stars(callback.message)
    return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        balance = user.withdrawable_balance
        pending_count = await session.scalar(
            select(func.count()).select_from(CreatorWithdrawal).where(
                CreatorWithdrawal.user_id == user.id,
                CreatorWithdrawal.status == "pending",
            )
        )
    await callback.message.answer(
        "<b>💸 ВЫВОД ЗАРАБОТКА</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"💰 <b>Доступно:</b> {balance} VC\n"
        f"📋 <b>Активных заявок:</b> {pending_count or 0}\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📤 <b>КАК ПОЛУЧИТЬ ВЫПЛАТУ</b>\n"
        "1. Выберите способ получения.\n"
        "2. Укажите сумму и реквизиты.\n"
        "3. Дождитесь проверки администратором.\n\n"
        "🔒 После отправки заявки сумма будет зарезервирована и не сможет "
        "использоваться в другой заявке.\n\n"
        "ℹ️ Stars и TON выплачиваются вручную вне бота. "
        "Автоматический перевод Stars через Bot API не поддерживается.",
        reply_markup=_user_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("creator:withdrawal:method:"))
async def choose_withdrawal_method(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Старый вывод VC заменён на вывод заработка в Stars.")
    if callback.message is not None and hasattr(callback.message, "chat") and hasattr(callback.message, "answer"):
        await _redirect_legacy_withdrawal_to_stars(callback.message)
    return
    method = (callback.data or "").rsplit(":", 1)[-1]
    if method not in METHOD_LABELS:
        await callback.answer("Способ выплаты не поддерживается", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        balance = user.withdrawable_balance
    if balance <= 0:
        await callback.answer("Пока нет доступного заработка для вывода", show_alert=True)
        return
    await state.clear()
    await state.update_data(withdrawal_method=method)
    await state.set_state(CreatorWithdrawalFlow.amount)
    await callback.message.answer(
        f"<b>💸 ВЫВОД ЧЕРЕЗ {METHOD_LABELS[method].upper()}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"💰 Доступно: <b>{balance} VC</b>\n\n"
        "Введите целое количество VC, которое хотите вывести."
    )
    await callback.answer()


@router.message(CreatorWithdrawalFlow.amount, F.text)
async def receive_withdrawal_amount(message: types.Message, state: FSMContext) -> None:
    await _redirect_legacy_withdrawal_to_stars(message, state)
    return
    raw = (message.text or "").strip()
    amount = parse_bounded_int(raw, minimum=1, maximum=2**63 - 1)
    if amount is None:
        await message.answer("Введите положительное целое число VC в допустимом диапазоне.")
        return
    data = await state.get_data()
    method = data.get("withdrawal_method")
    if method not in METHOD_LABELS:
        await state.clear()
        await message.answer("Сценарий вывода устарел. Откройте профиль и начните заново.")
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await state.clear()
            await message.answer("Сначала откройте /start")
            return
        balance = user.withdrawable_balance
    if amount > balance:
        await message.answer(f"Недостаточно средств. Доступно: {balance} VC.")
        return
    await state.update_data(withdrawal_amount=amount)
    await state.set_state(CreatorWithdrawalFlow.details)
    if method == "stars":
        prompt = "Отправьте ваш Telegram @username или числовой Telegram ID для выплаты Stars через внешнего поставщика."
    else:
        prompt = "Отправьте TON-адрес кошелька. Проверьте его внимательно — выплата будет направлена на него."
    await message.answer(
        f"<b>📥 РЕКВИЗИТЫ ДЛЯ {METHOD_LABELS[method].upper()}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"{prompt}"
    )


@router.message(CreatorWithdrawalFlow.details, F.text)
async def receive_withdrawal_details(message: types.Message, state: FSMContext) -> None:
    await _redirect_legacy_withdrawal_to_stars(message, state)
    return
    details = (message.text or "").strip()
    if not details or len(details) > 256:
        await message.answer("Реквизиты должны содержать от 1 до 256 символов.")
        return
    data = await state.get_data()
    method = data.get("withdrawal_method")
    amount = data.get("withdrawal_amount")
    if method not in METHOD_LABELS or not isinstance(amount, int) or amount <= 0:
        await state.clear()
        await message.answer("Сценарий вывода устарел. Откройте профиль и начните заново.")
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await state.clear()
            await message.answer("Сначала откройте /start")
            return
        try:
            request = await create_withdrawal_request(session, user, amount, method, details)
            request_id = request.id
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await message.answer(str(exc))
            return
    await state.clear()
    await message.answer(
        f"✅ Заявка <b>#{request_id}</b> отправлена.\n"
        f"Сумма: <b>{amount} VC</b>\n"
        f"Способ: <b>{METHOD_LABELS[method]}</b>\n"
        "Средства зарезервированы и больше не доступны для повторного вывода. "
        "После проверки администратор подтвердит выплату или вернёт VC при отказе."
    )
    await notify_admins(
        message.bot,
        "<b>💸 Новая заявка на вывод</b>\n"
        f"Заявка: <b>#{request_id}</b>\n"
        f"Автор: <code>{message.from_user.id}</code> · {escape(message.from_user.full_name or '')}\n"
        f"Сумма: <b>{amount} VC</b>\n"
        f"Способ: <b>{METHOD_LABELS[method]}</b>\n"
        f"Реквизиты: <code>{escape(details)}</code>",
        button_text="Открыть заявки на вывод",
        callback_data="admin:withdrawals",
    )


@router.callback_query(F.data == "creator:withdrawal:history")
async def withdrawal_history(callback: types.CallbackQuery) -> None:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        items = list((await session.scalars(
            select(CreatorWithdrawal)
            .where(CreatorWithdrawal.user_id == user.id)
            .order_by(CreatorWithdrawal.created_at.desc(), CreatorWithdrawal.id.desc())
            .limit(10)
        )).all())
    labels = {"pending": "⏳ Ожидает выплаты", "paid": "✅ Выплачено", "rejected": "❌ Отклонено · VC возвращены"}
    if not items:
        body = "Заявок пока нет."
    else:
        body = "\n\n".join(
            f"#{item.id} · <b>{item.amount_vc} VC</b>\n"
            f"{METHOD_LABELS[item.method]} · {labels[item.status]}\n"
            f"Дата: {item.created_at:%d.%m.%Y %H:%M}"
            for item in items
        )
    await callback.message.answer(
        "<b>📋 ИСТОРИЯ ВЫПЛАТ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n" + body,
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[[
            types.InlineKeyboardButton(text="◀️ К выводу", callback_data="creator:withdrawal:start")
        ]]),
    )
    await callback.answer()


async def _show_admin_withdrawal_queue(callback: types.CallbackQuery, offset: int = 0) -> None:
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count()).select_from(CreatorWithdrawal).where(CreatorWithdrawal.status == "pending")
        )
        total = total or 0
        offset = min(max(0, (offset // PAGE_SIZE) * PAGE_SIZE), max(0, ((total - 1) // PAGE_SIZE) * PAGE_SIZE))
        requests = list((await session.scalars(
            select(CreatorWithdrawal)
            .where(CreatorWithdrawal.status == "pending")
            .order_by(CreatorWithdrawal.created_at.asc(), CreatorWithdrawal.id.asc())
            .offset(offset)
            .limit(PAGE_SIZE)
        )).all())
    await callback.message.edit_text(
        "<b>💸 Заявки на вывод</b>\n\n"
        + (f"Ожидают обработки: <b>{total}</b>. Показаны {offset+1}–{offset+len(requests)}." if requests else "Нет заявок, ожидающих обработки."),
        reply_markup=_admin_queue_keyboard(requests, offset, total),
    )
    await callback.answer()


async def _show_admin_withdrawal(callback: types.CallbackQuery, request_id: int) -> None:
    async with AsyncSessionLocal() as session:
        request = await session.get(CreatorWithdrawal, request_id)
        user = await session.get(User, request.user_id) if request else None
    if not request or not user:
        await callback.answer("Заявка не найдена", show_alert=True)
        return
    await callback.message.edit_text(
        "<b>💸 Заявка на вывод</b>\n"
        f"Номер: <b>#{request.id}</b>\n"
        f"Автор: <code>{user.telegram_id}</code> · {escape(user.full_name or '')}\n"
        f"Username: @{escape(user.username or 'нет')}\n"
        f"Сумма: <b>{request.amount_vc} VC</b>\n"
        f"Способ: <b>{METHOD_LABELS[request.method]}</b>\n"
        f"Реквизиты: <code>{escape(request.payout_details)}</code>\n"
        f"Создана: {request.created_at:%d.%m.%Y %H:%M}\n\n"
        "<i>Подтверждайте выплату только после фактического перевода вне бота. "
        "Telegram Stars не переводятся между пользователями через Bot API.</i>",
        reply_markup=_request_keyboard(request.id),
    )
    await callback.answer()


@router.callback_query(F.data == "admin:withdrawals")
async def admin_withdrawals(callback: types.CallbackQuery) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    await _show_admin_withdrawal_queue(callback)


@router.callback_query(F.data.startswith("admin:withdrawals:page:"))
async def admin_withdrawals_page(callback: types.CallbackQuery) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    page_text = (callback.data or "").rsplit(":", 1)[-1]
    page = parse_bounded_int(page_text, minimum=0)
    if page is None:
        await callback.answer("Некорректная страница", show_alert=True)
        return
    await _show_admin_withdrawal_queue(callback, page)


@router.callback_query(F.data.startswith("admin:withdrawal:view:"))
async def admin_withdrawal_view(callback: types.CallbackQuery) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    value_text = (callback.data or "").rsplit(":", 1)[-1]
    request_id = parse_bounded_int(value_text, minimum=1)
    if request_id is None:
        await callback.answer("Некорректная заявка", show_alert=True)
        return
    await _show_admin_withdrawal(callback, request_id)


@router.callback_query(F.data.startswith("admin:withdrawal:paid-confirm:"))
async def admin_withdrawal_paid_confirm(callback: types.CallbackQuery) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    if not payouts_enabled():
        await callback.answer("Старая заявка VC не относится к новому Stars-балансу.", show_alert=True)
        return
    value_text = (callback.data or "").rsplit(":", 1)[-1]
    request_id = parse_bounded_int(value_text, minimum=1)
    if request_id is None:
        await callback.answer("Некорректная заявка", show_alert=True)
        return
    await callback.message.edit_text(
        f"Подтвердите, что заявка #{request_id} уже фактически оплачена. "
        "Эта операция окончательная.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(text="Да, выплата выполнена", callback_data=f"admin:withdrawal:paid:{request_id}")],
            [types.InlineKeyboardButton(text="↩️ Назад", callback_data=f"admin:withdrawal:view:{request_id}")],
        ]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:withdrawal:paid:"))
async def admin_withdrawal_paid(callback: types.CallbackQuery) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    if not payouts_enabled():
        await callback.answer("Старая заявка VC не относится к новому Stars-балансу.", show_alert=True)
        return
    value_text = (callback.data or "").rsplit(":", 1)[-1]
    request_id = parse_bounded_int(value_text, minimum=1)
    if request_id is None:
        await callback.answer("Некорректная заявка", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        admin_user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not admin_user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            request = await complete_withdrawal(session, request_id, admin_user)
            user = await session.get(User, request.user_id)
            recipient_id = user.telegram_id if user else None
            amount = request.amount_vc
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    if recipient_id:
        try:
            await callback.bot.send_message(
                recipient_id,
                f"✅ Заявка на вывод #{request_id} отмечена как выплаченная. Сумма: {amount} VC.",
            )
        except Exception:
            pass
    await _show_admin_withdrawal_queue(callback)


@router.callback_query(F.data.startswith("admin:withdrawal:reject:"))
async def admin_withdrawal_reject(callback: types.CallbackQuery) -> None:
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    value_text = (callback.data or "").rsplit(":", 1)[-1]
    request_id = parse_bounded_int(value_text, minimum=1)
    if request_id is None:
        await callback.answer("Некорректная заявка", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        admin_user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not admin_user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            request = await reject_withdrawal(session, request_id, admin_user)
            user = await session.get(User, request.user_id)
            recipient_id = user.telegram_id if user else None
            amount = request.amount_vc
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    if recipient_id:
        try:
            await callback.bot.send_message(
                recipient_id,
                f"❌ Заявка на вывод #{request_id} отклонена. <b>{amount} VC возвращены на баланс.</b>",
            )
        except Exception:
            pass
    await _show_admin_withdrawal_queue(callback)
