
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
from app.services.star_pricing import (
    COIN_PACKS,
    DEFAULT_STAR_PRICES,
    MAX_STAR_PRICE,
    get_star_prices,
)
from app.utils.ui import BALANCE_BUTTON_TEXT, format_number, premium_button

router = Router(name="premium")
BALANCE_BUTTON_LABELS = {BALANCE_BUTTON_TEXT, "Баланс"}


def _parse_star_invoice_payload(
    payload: str,
) -> tuple[str, str, int | None] | None:
    parts = payload.split(":")
    if len(parts) not in {2, 3}:
        return None
    category, product = parts[:2]
    if category == "coins" and product in COIN_PACKS:
        setting_key = f"coins:{product}"
        canonical_payload = setting_key
    elif category == "premium" and product in {"month", "year"}:
        setting_key = f"premium:{product}"
        canonical_payload = setting_key
    else:
        return None

    quoted_price = None
    if len(parts) == 3:
        price_text = parts[2]
        if not price_text.isascii() or not price_text.isdecimal():
            return None
        quoted_price = int(price_text)
        if not 1 <= quoted_price <= MAX_STAR_PRICE:
            return None
    return setting_key, canonical_payload, quoted_price


def _premium_text() -> str:
    return (
        "<b>💎 CIRCLE NOVA PREMIUM</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>×2</b> — ежедневная награда Circles Coin\n\n"
        "<i>Поддержите Circle Nova и получайте увеличенную ежедневную награду.</i>\n"
        "<i>Новые кружки в ленте по-прежнему стоят 1 CC за просмотр.</i>\n\n"
        "Выберите тариф ➡️"
    )


def _premium_keyboard(
    prices: dict[str, int] | None = None,
) -> types.InlineKeyboardMarkup:
    prices = prices or DEFAULT_STAR_PRICES
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(
                text=f"💎  1 месяц · {prices['premium:month']:,} ⭐".replace(",", " "),
                callback_data="buy_premium:month",
                style=ButtonStyle.PRIMARY,
            )
        ],
        [
            premium_button(
                f"💎  1 год · {prices['premium:year']:,} ⭐  ·  ВЫГОДНЕЕ".replace(",", " "),
                "buy_premium:year",
            )
        ],
        [types.InlineKeyboardButton(text="💰 Circles Coin", callback_data="coins")],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])


@router.callback_query(F.data == "premium")
async def premium_menu(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
    await callback.message.edit_text(
        _premium_text(),
        reply_markup=_premium_keyboard(prices),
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
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
    await message.answer(_premium_text(), reply_markup=_premium_keyboard(prices))


@router.callback_query(F.data.startswith("buy_premium:"))
async def buy_premium(callback: types.CallbackQuery):
    period = callback.data.split(":", 1)[1]
    if period not in {"month", "year"}:
        await callback.answer("Неизвестный тариф", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
    stars = prices[f"premium:{period}"]
    title = "Circle Nova Premium — месяц" if period == "month" else "Circle Nova Premium — год"
    await callback.message.answer_invoice(
        title=title,
        description="Premium-подписка с удвоенной ежедневной наградой Circles Coin",
        payload=f"premium:{period}:{stars}",
        currency="XTR",
        prices=[LabeledPrice(label="Premium", amount=stars)],
    )
    await callback.answer()


def _coins_keyboard(
    prices: dict[str, int] | None = None,
) -> types.InlineKeyboardMarkup:
    prices = prices or DEFAULT_STAR_PRICES
    small = COIN_PACKS["small"]
    medium = COIN_PACKS["medium"]
    large = COIN_PACKS["large"]

    def amount(value: int) -> str:
        return f"{value:,}".replace(",", " ")

    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(
                text=f"🔥 Популярное: {amount(medium)} CC · {amount(prices['coins:medium'])} ⭐",
                callback_data="buy_coins:medium",
                style=ButtonStyle.PRIMARY,
            )
        ],
        [
            types.InlineKeyboardButton(
                text=f"{amount(small)} CC · {amount(prices['coins:small'])} ⭐",
                callback_data="buy_coins:small",
            ),
            types.InlineKeyboardButton(
                text=f"{amount(large)} CC · {amount(prices['coins:large'])} ⭐",
                callback_data="buy_coins:large",
            ),
        ],
        [types.InlineKeyboardButton(text="💎 Premium · ×2 ежедневный бонус", callback_data="premium")],
        [types.InlineKeyboardButton(text="◀️ Назад", callback_data="balance")],
    ])


def _balance_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(text="💸 Зарабатывать", callback_data="daily"),
            types.InlineKeyboardButton(text="⭐ Купить", callback_data="coins"),
        ],
        [types.InlineKeyboardButton(text="👥 Позвать друга — получить CC", callback_data="referral")],
        [types.InlineKeyboardButton(text="💎 Premium · ×2 бонус", callback_data="premium")],
        [types.InlineKeyboardButton(text="🏠 Главное меню", callback_data="menu")],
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
        f"🪙 <b>Баланс: {format_number(balance)} CC</b> — просмотр нового кружка стоит 1 CC.",
        "",
        "Монеты можно получить за ежедневный бонус, рекламные задания, приглашения друзей и промо-чеки.",
        "Пополнить баланс можно за ⭐ в «Магазине».",
    ]
    if balance <= 0:
        lines.extend([
            "",
            "<b>Коины закончились?</b>",
            "• Заберите ежедневный бонус в разделе «🎁 Бонусы».",
            "• Выполняйте доступные рекламные задания и приглашайте друзей.",
            "• Активируйте промо-чеки или пополните баланс в «Магазине».",
            "CC нельзя вывести напрямую. Старый баланс VC, если он есть, выводится отдельно через профиль после проверки администратора.",
        ])
    if transactions:
        lines.extend(["", "<b>Последние операции</b>"])
        for transaction in transactions:
            amount = format_number(abs(transaction.amount))
            signed_amount = f"+{amount}" if transaction.amount > 0 else f"−{amount}"
            description = escape(
                (transaction.description or transaction.type)[:64]
            )
            lines.append(f"• {signed_amount} CC · {description}")
    else:
        lines.append("\\nОпераций пока нет.")
    return "\\n".join(lines)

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
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
    promotion = await _first_coin_purchase_offer(callback.from_user.id)
    await callback.message.edit_text(
        "<b>⭐ МАГАЗИН CIRCLES COIN</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите пакет монет. Оплата проходит через Telegram Stars.\n"
        "Чем больше пакет, тем больше CC получите.\n\n"
        + (f"{promotion}\n\n" if promotion else "")
        + "🪙 1 CC = один просмотр нового кружка.",
        reply_markup=_coins_keyboard(prices),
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
        for coins in COIN_PACKS.values()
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
    _, coins = pack
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
    stars = prices[f"coins:{pack_id}"]
    await callback.message.answer_invoice(
        title=f"{coins:,} Circles Coin".replace(",", " "),
        description="Пакет внутренней валюты Circle Nova",
        payload=f"coins:{pack_id}:{stars}",
        currency="XTR",
        prices=[LabeledPrice(label=f"{coins} Circles Coin", amount=stars)],
    )
    await callback.answer()


@router.pre_checkout_query()
async def pre_checkout(pre_checkout_query: types.PreCheckoutQuery):
    invoice = _parse_star_invoice_payload(pre_checkout_query.invoice_payload)
    if invoice is None:
        await pre_checkout_query.answer(ok=False, error_message="Неизвестный товар")
        return
    setting_key, _, quoted_price = invoice
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == pre_checkout_query.from_user.id)
        )
    expected_price = (
        quoted_price
        if quoted_price is not None
        else DEFAULT_STAR_PRICES[setting_key]
    )
    if (
        pre_checkout_query.currency != "XTR"
        or pre_checkout_query.total_amount != expected_price
    ):
        await pre_checkout_query.answer(ok=False, error_message="Некорректная сумма оплаты")
        return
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
    invoice = _parse_star_invoice_payload(payment.invoice_payload)
    if invoice is None:
        await message.answer("❌ Неизвестный тип платежа")
        return
    setting_key, canonical_payload, quoted_price = invoice
    category, product_id = canonical_payload.split(":", 1)
    charge_id = payment.telegram_payment_charge_id

    async with AsyncSessionLocal() as session:
        expected_stars = (
            quoted_price
            if quoted_price is not None
            else DEFAULT_STAR_PRICES[setting_key]
        )
        if payment.currency != "XTR" or payment.total_amount != expected_stars:
            await message.answer("❌ Некорректная сумма платежа")
            return
        user = await session.scalar(select(User).where(User.telegram_id == message.from_user.id))
        if not user:
            await message.answer("❌ Пользователь не найден")
            return
        user_id = user.id

        try:
            if category == "premium":
                _, expires, created = await activate_premium_purchase(
                    session,
                    user,
                    charge_id,
                    product_id,
                    payment.total_amount,
                    expected_stars=expected_stars,
                )
            else:
                _, created = await apply_stars_pack_payment(
                    session,
                    user,
                    charge_id,
                    product_id,
                    payment.total_amount,
                    expected_stars=expected_stars,
                )
                expires = None
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = await session.scalar(
                select(Payment).where(Payment.telegram_charge_id == charge_id)
            )
            expected_kind = "premium" if category == "premium" else "currency_pack"
            if (
                not existing
                or existing.user_id != user_id
                or existing.kind != expected_kind
                or existing.payload != canonical_payload
                or existing.stars != payment.total_amount
            ):
                raise
            created = False
            expires = None

    if created:
        if expires:
            await message.answer(
                "<b>💎 PREMIUM АКТИВИРОВАН</b>\n"
                "━━━━━━━━━━━━━━━━━━\n\n"
                f"Подписка действует до {expires.strftime('%d.%m.%Y')}. Спасибо за поддержку!",
            )
        else:
            coins = COIN_PACKS[product_id]
            await message.answer(
                f"✅ На баланс начислено <b>{coins:,}</b> Circles Coin.".replace(",", " ")
            )
    else:
        await message.answer("✅ Этот платеж уже обработан")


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
