from datetime import datetime, timedelta, timezone

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.enums import ButtonStyle
from aiogram.types import LabeledPrice
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.payment import Payment
from app.models.premium import PremiumSubscription
from app.models.user import User
from app.utils.ui import premium_button

router = Router(name="premium")


def _premium_text() -> str:
    return (
        "<b>💎 CIRCLE NOVA PREMIUM</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>Без лимита</b> — вся коллекция кружков\n"
        "<b>×2</b> — ежедневные награды\n"
        "<b>💎 Diamond</b> — особый профильный статус\n"
        "<b>🚀 Priority</b> — ускоренная публикация\n\n"
        "<i>Поддержите Circle Nova и откройте больше возможностей.</i>\n\n"
        "Выберите тариф ➡️"
    )


def _premium_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(
                text="💎  1 месяц · 500 ⭐",
                callback_data="buy_premium:month",
                style=ButtonStyle.PRIMARY,
            )
        ],
        [
            premium_button(
                "💎  1 год · 4000 ⭐  ·  ВЫГОДНЕЕ",
                "buy_premium:year",
            )
        ],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


@router.callback_query(F.data == "premium")
async def premium_menu(callback: types.CallbackQuery):
    await callback.message.edit_text(
        _premium_text(),
        reply_markup=_premium_keyboard(),
    )
    await callback.answer()


@router.message(F.text.in_({
    "💎 Premium",
    "💎 Premium активен",
    "Premium",
    "Premium активен",
}))
async def premium_from_keyboard(message: types.Message, state: FSMContext):
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    await message.answer(_premium_text(), reply_markup=_premium_keyboard())


@router.callback_query(F.data.startswith("buy_premium:"))
async def buy_premium(callback: types.CallbackQuery):
    period = callback.data.split(":", 1)[1]
    if period not in {"month", "year"}:
        await callback.answer("Неизвестный тариф", show_alert=True)
        return
    stars = 500 if period == "month" else 4000
    title = "Circle Nova Premium — месяц" if period == "month" else "Circle Nova Premium — год"
    await callback.message.answer_invoice(
        title=title,
        description="Premium-подписка с бонусами и приоритетом в ленте",
        payload=f"premium:{period}",
        currency="XTR",
        prices=[LabeledPrice(label="Premium", amount=stars)],
    )
    await callback.answer()


@router.pre_checkout_query()
async def pre_checkout(pre_checkout_query: types.PreCheckoutQuery):
    payload = pre_checkout_query.invoice_payload
    expected_stars = {"month": 500, "year": 4000}
    period = payload.split(":", 1)[1] if payload.startswith("premium:") else None
    if period not in expected_stars:
        await pre_checkout_query.answer(ok=False, error_message="Неизвестный товар")
        return
    if pre_checkout_query.currency != "XTR" or pre_checkout_query.total_amount != expected_stars[period]:
        await pre_checkout_query.answer(ok=False, error_message="Некорректная сумма оплаты")
        return
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def successful_payment(message: types.Message):
    payment = message.successful_payment
    payload = payment.invoice_payload
    charge_id = payment.telegram_payment_charge_id

    expected_stars = {"month": 500, "year": 4000}
    period = payload.split(":", 1)[1] if payload.startswith("premium:") else None
    if period not in expected_stars:
        await message.answer("❌ Неизвестный тип платежа")
        return
    if payment.currency != "XTR" or payment.total_amount != expected_stars[period]:
        await message.answer("❌ Некорректная сумма платежа")
        return

    async with AsyncSessionLocal() as session:
        existing = await session.scalar(select(Payment).where(Payment.telegram_charge_id == charge_id))
        if existing:
            await message.answer("✅ Этот платеж уже обработан")
            return

        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("❌ Пользователь не найден")
            return

        days = 30 if period == "month" else 365
        now = datetime.now(timezone.utc)
        base = user.premium_until if user.premium_until and user.premium_until > now else now
        expires = base + timedelta(days=days)
        user.is_premium = True
        user.premium_until = expires

        session.add(PremiumSubscription(user_id=user.id, started_at=now, expires_at=expires))
        session.add(Payment(
            user_id=user.id,
            telegram_charge_id=charge_id,
            stars=payment.total_amount,
            kind="premium",
            payload=payload,
        ))
        await session.commit()

    await message.answer(
        "<b>💎 PREMIUM АКТИВИРОВАН</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"Подписка действует до {expires.strftime('%d.%m.%Y')}. Спасибо за поддержку!",
    )
