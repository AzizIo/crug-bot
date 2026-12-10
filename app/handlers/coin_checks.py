import os
import secrets

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.coin_check import CoinCheck
from app.utils.telegram_ids import parse_telegram_id_list

router = Router(name="coin_checks")


class CoinCheckCreation(StatesGroup):
    waiting_for_amount = State()
    waiting_for_limit = State()


def _admin_ids() -> set[int]:
    return parse_telegram_id_list(os.getenv("ADMIN_IDS", ""))


def _cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="coincheck:cancel")]
    ])


def _parse_positive_int(value: str | None, maximum: int) -> int | None:
    if not value:
        return None
    raw = value.strip()
    if not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
        return None
    parsed = int(raw)
    return parsed if 1 <= parsed <= maximum else None


@router.callback_query(F.data == "coincheck:create")
async def start_coin_check_creation(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await state.set_state(CoinCheckCreation.waiting_for_amount)
    await callback.message.edit_text(
        "<b>🎟 Создание промо-чека</b>\n\n"
        "Сколько Circle Coin получит каждый пользователь?\n"
        "Введите целое число от 1 до 1 000 000.",
        reply_markup=_cancel_keyboard(),
    )
    await callback.answer()


@router.message(CoinCheckCreation.waiting_for_amount)
async def receive_coin_check_amount(message: Message, state: FSMContext):
    if message.from_user.id not in _admin_ids():
        await state.clear()
        return
    amount = _parse_positive_int(message.text, 1_000_000)
    if amount is None:
        await message.answer("Введите целое число от 1 до 1 000 000.", reply_markup=_cancel_keyboard())
        return
    await state.update_data(amount=amount)
    await state.set_state(CoinCheckCreation.waiting_for_limit)
    await message.answer(
        f"Награда: <b>{amount} CC</b>.\n"
        "Сколько раз можно активировать чек? Введите число от 1 до 1 000 000.",
        reply_markup=_cancel_keyboard(),
    )


@router.message(CoinCheckCreation.waiting_for_limit)
async def receive_coin_check_limit(message: Message, state: FSMContext):
    if message.from_user.id not in _admin_ids():
        await state.clear()
        return
    limit = _parse_positive_int(message.text, 1_000_000)
    if limit is None:
        await message.answer("Введите целое число от 1 до 1 000 000.", reply_markup=_cancel_keyboard())
        return
    data = await state.get_data()
    amount = int(data["amount"])
    code = secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:20]
    async with AsyncSessionLocal() as session:
        check = CoinCheck(
            code=code,
            amount=amount,
            max_activations=limit,
            created_by_telegram_id=message.from_user.id,
        )
        session.add(check)
        await session.commit()

    bot_username = (await message.bot.get_me()).username
    if not bot_username:
        await state.clear()
        await message.answer("Чек создан, но не удалось получить имя бота для ссылки. Обратитесь к разработчику.")
        return
    link = f"https://t.me/{bot_username}?start=check_{code}"
    share_keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Забрать монеты", url=link, style=ButtonStyle.SUCCESS)]
    ])
    await state.clear()
    await message.answer(
        "<b>✅ Промо-чек создан!</b>\n\n"
        f"💰 Награда: <b>{amount} CC</b> каждому\n"
        f"👥 Активаций: <b>0 / {limit}</b>\n"
        f"🪙 Всего будет начислено: <b>{amount * limit:,} CC</b>\n\n"
        "Это готовая публикация. Перешлите следующее сообщение в свой канал:",
    )
    await message.answer(
        "🎁 <b>ПОДАРОК ДЛЯ ПОДПИСЧИКОВ</b>\n\n"
        f"Активируйте чек и получите <b>{amount} Circle Coin</b>!\n"
        f"Количество активаций ограничено: <b>{limit}</b>.\n"
        "⏳ Полученные монеты действуют 2 часа после активации.\n\n"
        "Нажмите кнопку ниже, чтобы забрать подарок.",
        reply_markup=share_keyboard,
    )


@router.callback_query(F.data == "coincheck:list")
async def list_coin_checks(callback: CallbackQuery):
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        checks = (await session.scalars(
            select(CoinCheck).order_by(CoinCheck.created_at.desc(), CoinCheck.id.desc()).limit(15)
        )).all()
    if not checks:
        text = "🎟 Чеков пока нет."
    else:
        lines = ["<b>🎟 Последние промо-чеки</b>", ""]
        for item in checks:
            status = "активен" if item.is_active and item.activations_used < item.max_activations else "завершён"
            lines.append(
                f"#{item.id} · <b>{item.amount} CC</b> · "
                f"{item.activations_used}/{item.max_activations} · {status}"
            )
        text = "\n".join(lines)
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Создать чек", callback_data="coincheck:create")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="admin:group:growth")],
    ]))
    await callback.answer()


@router.callback_query(F.data == "coincheck:cancel")
async def cancel_coin_check_creation(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await callback.message.edit_text("Создание чека отменено.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ К росту и коммуникациям", callback_data="admin:group:growth")]
    ]))
    await callback.answer()
