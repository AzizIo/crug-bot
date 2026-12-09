
from datetime import datetime, timezone
from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.enums import ButtonStyle
from aiogram.types import LabeledPrice
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db import AsyncSessionLocal
from app.models.payment import Payment
from app.models.promotion import FirstPurchaseBonusGrant, FirstPurchaseCampaign
from app.models.transaction import Transaction
from app.models.user import User
from app.services.economy import (
    STAR_PACKS,
    activate_premium_purchase,
    apply_stars_pack_payment,
    refund_payment,
)
from app.utils.ui import BALANCE_BUTTON_TEXT, format_number, premium_button

router = Router(name="premium")
BALANCE_BUTTON_LABELS = {BALANCE_BUTTON_TEXT, "Баланс"}


def _premium_text() -> str:
    return (
        "<b>💎 CIRCLE NOVA PREMIUM</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>×2</b> — ежедневная награда Circles Coin\n\n"
        "<i>Поддержите Circle Nova и получайте увеличенную ежедневную награду.</i>\n"
        "<i>Новые кружки в ленте по-прежнему стоят 1 CC за просмотр.</i>\n\n"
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
        [types.InlineKeyboardButton(text="💰 Circles Coin", callback_data="coins")],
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
        description="Premium-подписка с удвоенной ежедневной наградой Circles Coin",
        payload=f"premium:{period}",
        currency="XTR",
        prices=[LabeledPrice(label="Premium", amount=stars)],
    )
    await callback.answer()


def _coins_keyboard() -> types.InlineKeyboardMarkup:
    labels = {
        "small": "1 000 CC · 100 ⭐",
        "medium": "5 500 CC · 500 ⭐",
        "large": "12 000 CC · 1 000 ⭐",
    }
    return types.InlineKeyboardMarkup(
        inline_keyboard=[
            [
                types.InlineKeyboardButton(
                    text=labels[pack_id],
                    callback_data=f"buy_coins:{pack_id}",
                )
            ]
            for pack_id in STAR_PACKS
        ]
        + [
            [types.InlineKeyboardButton(text="💰 Баланс", callback_data="balance")],
            [types.InlineKeyboardButton(text="◀️ Premium", callback_data="premium")],
        ]
    )


def _balance_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="💰 Купить Circles Coin", callback_data="coins")],
        [types.InlineKeyboardButton(text="🎁 Ежедневный бонус", callback_data="daily")],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


async def _load_balance(telegram_id: int):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == telegram_id)
        )
        if not user:
            return None, []
        transactions = list((await session.scalars(
            select(Transaction)
            .where(Transaction.user_id == user.id)
            .order_by(Transaction.created_at.desc(), Transaction.id.desc())
            .limit(5)
        )).all())
        return user.balance, transactions


def _balance_text(balance: int, transactions: list[Transaction]) -> str:
    lines = [
        "<b>💰 МОЙ БАЛАНС</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"\n<b>{format_number(balance)} Circles Coin</b>",
    ]
    if transactions:
        lines.extend(["\n<b>Последние операции</b>"])
        for transaction in transactions:
            amount = format_number(abs(transaction.amount))
            signed_amount = f"+{amount}" if transaction.amount > 0 else f"−{amount}"
            description = escape(
                (transaction.description or transaction.type)[:64]
            )
            lines.append(f"• {signed_amount} CC · {description}")
    else:
        lines.append("\nОпераций пока нет.")
    return "\n".join(lines)


@router.message(F.text.in_(BALANCE_BUTTON_LABELS))
async def balance_from_keyboard(message: types.Message, state: FSMContext):
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=False)
    balance, transactions = await _load_balance(message.from_user.id)
    if balance is None:
        await message.answer("Сначала откройте /start, чтобы создать профиль и баланс.")
        return
    await message.answer(
        _balance_text(balance, transactions),
        reply_markup=_balance_keyboard(),
    )


@router.callback_query(F.data == "balance")
async def balance_from_callback(callback: types.CallbackQuery):
    balance, transactions = await _load_balance(callback.from_user.id)
    if balance is None:
        await callback.answer("Сначала откройте /start", show_alert=True)
        return
    await callback.message.edit_text(
        _balance_text(balance, transactions),
        reply_markup=_balance_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data == "coins")
async def coins_menu(callback: types.CallbackQuery):
    promotion = await _first_coin_purchase_offer(callback.from_user.id)
    await callback.message.edit_text(
        "<b>💰 CIRCLES COIN</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите пакет внутренней валюты. Оплата проводится через Telegram Stars.\n\n"
        + (f"{promotion}\n\n" if promotion else "")
        + "Каждый новый просмотр стоит 1 CC.",
        reply_markup=_coins_keyboard(),
    )
    await callback.answer()


async def _first_coin_purchase_offer(telegram_id: int) -> str | None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == telegram_id)
        )
        if not user:
            return None
        grant = await session.scalar(
            select(FirstPurchaseBonusGrant.id).where(
                FirstPurchaseBonusGrant.user_id == user.id
            )
        )
        previous_payment = await session.scalar(
            select(Payment.id).where(
                Payment.user_id == user.id,
                Payment.kind == "currency_pack",
                Payment.status == "completed",
            ).limit(1)
        )
        if grant or previous_payment:
            return None
        campaign = await session.scalar(
            select(FirstPurchaseCampaign)
            .where(
                FirstPurchaseCampaign.is_active.is_(True),
                FirstPurchaseCampaign.started_at <= now,
                FirstPurchaseCampaign.expires_at > now,
            )
            .order_by(FirstPurchaseCampaign.id.desc())
            .limit(1)
        )
        if not campaign:
            return None

    pack_bonuses = [
        f"{coins + coins * campaign.percent // 100:,}".replace(",", " ")
        for _, coins in STAR_PACKS.values()
    ]
    return (
        f"🎁 <b>Бонус к первому пополнению: +{campaign.percent}%</b>\n"
        f"Акция действует ещё до {campaign.expires_at.astimezone(timezone.utc):%d.%m %H:%M UTC}. "
        f"С пакетами можно получить {', '.join(pack_bonuses)} CC."
    )


@router.callback_query(F.data.startswith("buy_coins:"))
async def buy_coins(callback: types.CallbackQuery):
    pack_id = callback.data.split(":", 1)[1]
    pack = STAR_PACKS.get(pack_id)
    if pack is None:
        await callback.answer("Неизвестный пакет", show_alert=True)
        return
    stars, coins = pack
    await callback.message.answer_invoice(
        title=f"{coins:,} Circles Coin".replace(",", " "),
        description="Пакет внутренней валюты Circle Nova",
        payload=f"coins:{pack_id}",
        currency="XTR",
        prices=[LabeledPrice(label=f"{coins} Circles Coin", amount=stars)],
    )
    await callback.answer()


@router.pre_checkout_query()
async def pre_checkout(pre_checkout_query: types.PreCheckoutQuery):
    payload = pre_checkout_query.invoice_payload
    expected_stars = {"month": 500, "year": 4000}
    if payload.startswith("premium:"):
        product = payload.split(":", 1)[1]
        amount = expected_stars.get(product)
    elif payload.startswith("coins:"):
        pack = STAR_PACKS.get(payload.split(":", 1)[1])
        amount = pack[0] if pack else None
    else:
        amount = None

    if amount is None:
        await pre_checkout_query.answer(ok=False, error_message="Неизвестный товар")
        return
    if pre_checkout_query.currency != "XTR" or pre_checkout_query.total_amount != amount:
        await pre_checkout_query.answer(ok=False, error_message="Некорректная сумма оплаты")
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == pre_checkout_query.from_user.id)
        )
    if not user:
        await pre_checkout_query.answer(
            ok=False,
            error_message="Сначала запустите бота через /start.",
        )
        return
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def successful_payment(message: types.Message):
    payment = message.successful_payment
    payload = payment.invoice_payload
    charge_id = payment.telegram_payment_charge_id

    if payload.startswith("premium:"):
        period = payload.split(":", 1)[1]
        expected_stars = {"month": 500, "year": 4000}.get(period)
    elif payload.startswith("coins:"):
        pack = STAR_PACKS.get(payload.split(":", 1)[1])
        expected_stars = pack[0] if pack else None
    else:
        period = None
        expected_stars = None
    if expected_stars is None:
        await message.answer("❌ Неизвестный тип платежа")
        return
    if payment.currency != "XTR" or payment.total_amount != expected_stars:
        await message.answer("❌ Некорректная сумма платежа")
        return

    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("❌ Пользователь не найден")
            return
        user_id = user.id

        try:
            if payload.startswith("premium:"):
                _, expires, created = await activate_premium_purchase(
                    session,
                    user,
                    charge_id,
                    period,
                    payment.total_amount,
                )
            else:
                pack_id = payload.split(":", 1)[1]
                _, created = await apply_stars_pack_payment(
                    session,
                    user,
                    charge_id,
                    pack_id,
                    payment.total_amount,
                )
                expires = None
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = await session.scalar(
                select(Payment).where(Payment.telegram_charge_id == charge_id)
            )
            expected_kind = "premium" if payload.startswith("premium:") else "currency_pack"
            if (
                not existing
                or existing.user_id != user_id
                or existing.kind != expected_kind
                or existing.payload != payload
                or existing.stars != payment.total_amount
            ):
                raise
            created = False
            expires = None

    if not created:
        await message.answer("✅ Этот платеж уже обработан")
    elif expires:
        await message.answer(
            "<b>💎 PREMIUM АКТИВИРОВАН</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            f"Подписка действует до {expires.strftime('%d.%m.%Y')}. Спасибо за поддержку!",
        )
    else:
        coins = STAR_PACKS[payload.split(":", 1)[1]][1]
        await message.answer(
            f"✅ На баланс начислено <b>{coins:,}</b> Circles Coin.".replace(",", " ")
        )


async def refund_telegram_payment(bot, session, user: User, charge_id: str) -> bool:
    """Request a Telegram refund and persist each recoverable local state."""
    payment = await session.scalar(
        select(Payment)
        .where(Payment.telegram_charge_id == charge_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not payment or payment.user_id != user.id:
        raise ValueError("Платёж не найден")
    if payment.status == "refunded" or payment.refunded_at is not None:
        return False
    if payment.status == "refund_confirmed":
        refunded = await refund_payment(session, user, charge_id)
        if refunded:
            await session.commit()
        return refunded
    if payment.status == "refund_pending":
        raise RuntimeError(
            "Результат возврата в Telegram не подтверждён; требуется сверка"
        )
    if payment.status != "completed":
        raise ValueError("Платёж нельзя вернуть в текущем статусе")
    if payment.kind not in {"currency_pack", "premium"}:
        raise ValueError("Этот тип платежа нельзя вернуть")
    if payment.kind == "currency_pack" and payment.payload not in {
        f"coins:{pack_id}" for pack_id in STAR_PACKS
    }:
        raise ValueError("Неизвестный пакет для возврата")

    payment.status = "refund_pending"
    payment.refund_requested_at = datetime.now(timezone.utc)
    await session.commit()

    telegram_refunded = await bot.refund_star_payment(
        user_id=user.telegram_id,
        telegram_payment_charge_id=charge_id,
    )

    payment = await session.scalar(
        select(Payment)
        .where(Payment.telegram_charge_id == charge_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not payment or payment.user_id != user.id:
        raise ValueError("Платёж не найден")
    if payment.status == "refunded":
        return False
    if payment.status == "refund_confirmed":
        refunded = await refund_payment(session, user, charge_id)
        if refunded:
            await session.commit()
        return refunded
    if payment.status != "refund_pending":
        raise RuntimeError("Статус возврата изменился во время запроса")
    if not telegram_refunded:
        payment.status = "completed"
        payment.refund_requested_at = None
        await session.commit()
        return False

    payment.status = "refund_confirmed"
    await session.commit()
    refunded = await refund_payment(session, user, charge_id)
    if refunded:
        await session.commit()
    return refunded
