
from datetime import datetime, timezone
from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.enums import ButtonStyle
from aiogram.types import LabeledPrice
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db import AsyncSessionLocal
from app.handlers.states import CustomCoinPurchase
from app.models.payment import Payment
from app.models.promotion import FirstPurchaseBonusGrant, FirstPurchaseCampaign
from app.models.transaction import Transaction
from app.models.user import User
from app.services.economy import (
    activate_premium_purchase,
    apply_stars_pack_payment,
    lock_user_balances,
    refund_payment,
    validate_currency_pack_refund,
)
from app.services.star_pricing import (
    COIN_PACKS,
    CUSTOM_COINS_STARS_RATE,
    DEFAULT_STAR_PRICES,
    LEGACY_COIN_PACKS,
    MAX_COIN_PACK_AMOUNT,
    MAX_STAR_PRICE,
    PURCHASABLE_PREMIUM_PERIODS,
    coin_pack_amount_from_token,
    get_coin_pack_amounts,
    get_star_prices,
)
from app.utils.ui import BALANCE_BUTTON_TEXT, format_number, main_menu
from app.utils.callbacks import parse_bounded_int

router = Router(name="premium")
BALANCE_BUTTON_LABELS = {BALANCE_BUTTON_TEXT, "Баланс"}


def _parse_star_invoice_payload(
    payload: str,
) -> tuple[str, str, int | None] | None:
    parts = payload.split(":")
    if len(parts) not in {2, 3, 4}:
        return None
    category, product = parts[:2]

    if category == "coins":
        if len(parts) == 4:
            price_text, coins_text = parts[2:]
            if (
                not price_text.isascii()
                or not price_text.isdecimal()
                or not coins_text.isascii()
                or not coins_text.isdecimal()
            ):
                return None
            quoted_price = int(price_text)
            coins = int(coins_text)
            if not 1 <= quoted_price <= MAX_STAR_PRICE:
                return None
            if not 1 <= coins <= MAX_COIN_PACK_AMOUNT:
                return None
            if product == "custom":
                if quoted_price != coins * CUSTOM_COINS_STARS_RATE:
                    return None
                setting_key = "coins:custom"
            elif product in COIN_PACKS:
                setting_key = f"coins:{product}"
            else:
                return None
            return setting_key, f"coins:{product}:{coins}", quoted_price

        if product not in LEGACY_COIN_PACKS and product not in COIN_PACKS:
            return None
        setting_key = f"coins:{product}"
        canonical_payload = setting_key
    elif category == "premium" and product in {"month", "year"}:
        if len(parts) == 4:
            return None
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
        "<b>💎 KRUGIO PREMIUM</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>Безлимитные просмотры кружков</b>\n"
        "С Premium можно смотреть кружки без списания CC.\n\n"
        "✨ Выберите срок подписки:"
    )


def _premium_keyboard(
    prices: dict[str, int] | None = None,
) -> types.InlineKeyboardMarkup:
    prices = prices or DEFAULT_STAR_PRICES
    premium_rows = [[
        types.InlineKeyboardButton(
            text=f"💎  1 месяц · {prices['premium:month']:,} ⭐".replace(",", " "),
            callback_data="buy_premium:month",
            style=ButtonStyle.PRIMARY,
        )
    ]]
    premium_rows.extend([
        [types.InlineKeyboardButton(text="💰 Купить CC", callback_data="coins")],
        [types.InlineKeyboardButton(text="🏠 Меню", callback_data="menu")],
    ])
    return types.InlineKeyboardMarkup(inline_keyboard=premium_rows)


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
    "💎 Premium ✓",
    "Premium ✓",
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
    if period not in PURCHASABLE_PREMIUM_PERIODS:
        message = (
            "Годовая подписка больше недоступна."
            if period == "year"
            else "Неизвестный тариф"
        )
        await callback.answer(message, show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
    stars = prices[f"premium:{period}"]
    title = "KRUGIO Premium — месяц" if period == "month" else "KRUGIO Premium — год"
    await callback.message.answer_invoice(
        title=title,
        description="Безлимитные просмотры кружков на срок подписки.",
        payload=f"premium:{period}:{stars}",
        currency="XTR",
        prices=[LabeledPrice(label="Premium", amount=stars)],
    )
    await callback.answer()


def _coins_keyboard(
    prices: dict[str, int] | None = None,
    coin_pack_amounts: dict[str, int] | None = None,
) -> types.InlineKeyboardMarkup:
    prices = prices or DEFAULT_STAR_PRICES
    coin_pack_amounts = coin_pack_amounts or COIN_PACKS

    def amount(value: int) -> str:
        return f"{value:,}".replace(",", " ")

    def pack_button(pack_id: str, marker: str = "") -> types.InlineKeyboardButton:
        coins = coin_pack_amounts[pack_id]
        stars = prices[f"coins:{pack_id}"]
        regular_price = coins * CUSTOM_COINS_STARS_RATE
        discount = (
            max(0, (regular_price - stars) * 100 // regular_price)
            if regular_price
            else 0
        )
        saving = f" · выгода {discount}%" if discount else ""
        label = f"{marker}{amount(coins)} CC · {amount(stars)} ⭐{saving}"
        return types.InlineKeyboardButton(
            text=label,
            callback_data=f"buy_coins:{pack_id}",
            style=ButtonStyle.PRIMARY if pack_id == "popular" else None,
        )

    return types.InlineKeyboardMarkup(inline_keyboard=[
        [pack_button("starter"), pack_button("standard")],
        [pack_button("popular", "🔥 ")],
        [pack_button("value", "💎 "), pack_button("mega", "🚀 ")],
        [types.InlineKeyboardButton(
            text="✍️ Своя сумма",
            callback_data="buy_coins:custom",
        )],
        [types.InlineKeyboardButton(text="💎 Premium · безлимит", callback_data="premium")],
        [types.InlineKeyboardButton(text="◀️ Назад", callback_data="balance")],
    ])


def _balance_keyboard() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [
            types.InlineKeyboardButton(text="🎁 Получить CC", callback_data="daily"),
            types.InlineKeyboardButton(text="⭐ Купить", callback_data="coins"),
        ],
        [types.InlineKeyboardButton(text="🔗 Пригласить друга", callback_data="referral")],
        [types.InlineKeyboardButton(text="💎 Premium · безлимит", callback_data="premium")],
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
        f"💰 <b>ВАШ БАЛАНС: {format_number(balance)} CC</b>",
        "━━━━━━━━━━━━━━━━━━",
        "🎬 <b>Просмотр:</b> 2 CC за кружок",
        "💎 <b>Premium:</b> безлимитные просмотры",
        "🎁 <b>Как получить CC:</b> бонусы, задания, приглашения и чеки",
    ]
    if balance <= 0:
        lines.append("💡 <b>CC закончились?</b> Забери ежедневный бонус или пополни баланс в магазине.")
    if transactions:
        lines.extend(["", "━━━━━━━━━━━━━━━━━━", "📜 <b>ПОСЛЕДНИЕ ОПЕРАЦИИ</b>"])
        for transaction in transactions[:2]:
            amount = format_number(abs(transaction.amount))
            signed_amount = f"+{amount}" if transaction.amount > 0 else f"−{amount}"
            description = escape((transaction.description or transaction.type)[:40])
            lines.append(f"• {signed_amount} CC · {description}")
    else:
        lines.extend(["", "━━━━━━━━━━━━━━━━━━", "📭 Операций пока нет."])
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


async def _show_coins_menu(callback: types.CallbackQuery) -> None:
    async with AsyncSessionLocal() as session:
        prices = await get_star_prices(session)
        coin_pack_amounts = await get_coin_pack_amounts(session)
    promotion = await _first_coin_purchase_offer(callback.from_user.id)
    await callback.message.edit_text(
        "<b>⭐ МАГАЗИН CC</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "💳 <b>Пополните баланс</b>\n"
        "Выберите готовый пакет или укажите своё количество. Оплата проходит через Telegram Stars.\n\n"
        "📊 <b>Условия</b>\n"
        "Базовый курс — <b>2 ⭐ = 1 CC</b>. В крупных пакетах действует скидка.\n"
        "🎬 2 CC = 1 просмотр · 💎 Premium = безлимит.\n"
        + (f"\n━━━━━━━━━━━━━━━━━━\n{promotion}\n" if promotion else ""),
        reply_markup=_coins_keyboard(prices, coin_pack_amounts),
    )


@router.callback_query(F.data == "coins")
async def coins_menu(callback: types.CallbackQuery):
    await _show_coins_menu(callback)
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
        coin_pack_amounts = await get_coin_pack_amounts(session)

    pack_bonuses = [
        f"{coins + coins * campaign.percent // 100:,}".replace(",", " ")
        for coins in coin_pack_amounts.values()
    ]
    return (
        f"🎁 <b>Бонус к первому пополнению: +{campaign.percent}%</b>\n"
        f"Акция действует ещё до {campaign.expires_at.astimezone(timezone.utc):%d.%m %H:%M UTC}. "
        f"С пакетами можно получить {', '.join(pack_bonuses)} CC."
    )


@router.callback_query(F.data == "coins:custom:cancel")
async def cancel_custom_coin_amount(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    await state.clear()
    await _show_coins_menu(callback)
    await callback.answer()


@router.callback_query(F.data == "buy_coins:custom")
async def ask_custom_coin_amount(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    await state.set_state(CustomCoinPurchase.waiting_for_amount)
    await callback.message.edit_text(
        "<b>✍️ Своя сумма CC</b>\n\n"
        f"Введите, сколько CC хотите купить (от 1 до {MAX_COIN_PACK_AMOUNT:,}).\n"
        f"Стоимость: {CUSTOM_COINS_STARS_RATE} ⭐ за 1 CC. "
        "Сумма к оплате будет рассчитана автоматически.".replace(",", " "),
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(
                text="↩️ Назад в магазин",
                callback_data="coins:custom:cancel",
            )],
        ]),
    )
    await callback.answer()


@router.message(CustomCoinPurchase.waiting_for_amount, F.text)
async def receive_custom_coin_amount(
    message: types.Message,
    state: FSMContext,
):
    raw_value = (message.text or "").strip().replace(" ", "").replace("\u00a0", "")
    if raw_value.lower() in {"/cancel", "отмена"}:
        await state.clear()
        await message.answer("Покупка отменена.")
        return
    coins = parse_bounded_int(
        raw_value,
        minimum=1,
        maximum=MAX_COIN_PACK_AMOUNT,
    )
    if coins is None:
        if raw_value and raw_value.isascii() and raw_value.isdecimal():
            await message.answer(
                f"Количество должно быть от 1 до {MAX_COIN_PACK_AMOUNT:,} CC.".replace(",", " ")
            )
        else:
            await message.answer("Введите целое число CC без букв и знаков.")
        return

    stars = coins * CUSTOM_COINS_STARS_RATE
    if stars > MAX_STAR_PRICE:
        await message.answer("Слишком большая сумма для одного платежа.")
        return

    await state.clear()
    await message.answer_invoice(
        title=f"{coins:,} Circles Coin".replace(",", " "),
        description=f"Пользовательский пакет: {coins:,} CC.".replace(",", " "),
        payload=f"coins:custom:{stars}:{coins}",
        currency="XTR",
        prices=[LabeledPrice(label=f"{coins} Circles Coin", amount=stars)],
    )


@router.callback_query(F.data.startswith("buy_coins:"))
async def buy_coins(callback: types.CallbackQuery):
    pack_id = callback.data.split(":", 1)[1]
    if pack_id in LEGACY_COIN_PACKS:
        coins = LEGACY_COIN_PACKS[pack_id]
        async with AsyncSessionLocal() as session:
            prices = await get_star_prices(session)
        stars = prices[f"coins:{pack_id}"]
        payload = f"coins:{pack_id}:{stars}"
    elif pack_id in COIN_PACKS:
        async with AsyncSessionLocal() as session:
            prices = await get_star_prices(session)
            coin_pack_amounts = await get_coin_pack_amounts(session)
        coins = coin_pack_amounts[pack_id]
        stars = prices[f"coins:{pack_id}"]
        if not 1 <= coins <= MAX_COIN_PACK_AMOUNT or not 1 <= stars <= MAX_STAR_PRICE:
            await callback.answer("Пакет временно настроен некорректно", show_alert=True)
            return
        payload = f"coins:{pack_id}:{stars}:{coins}"
    else:
        await callback.answer("Неизвестный пакет", show_alert=True)
        return

    await callback.message.answer_invoice(
        title=f"{coins:,} Circles Coin".replace(",", " "),
        description="Пакет CC для функций бота.",
        payload=payload,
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
    # Keep parsing old annual invoice payloads for payment reconciliation, but
    # stop Telegram checkout before an annual payment can be completed.
    if setting_key == "premium:year":
        await pre_checkout_query.answer(
            ok=False,
            error_message="Годовая подписка больше недоступна.",
        )
        return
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
                payment_record, created = await apply_stars_pack_payment(
                    session,
                    user,
                    charge_id,
                    product_id,
                    payment.total_amount,
                    expected_stars=expected_stars,
                )
                expires = None
                bonus_amount = 0
                if created:
                    bonus_grant = await session.scalar(
                        select(FirstPurchaseBonusGrant).where(
                            FirstPurchaseBonusGrant.payment_id == payment_record.id
                        )
                    )
                    bonus_amount = int(getattr(bonus_grant, "amount", 0) or 0)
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
                f"💎 Premium активен до {expires.strftime('%d.%m.%Y')}.\n"
                "Безлимитные просмотры кружков включены.",
                reply_markup=main_menu(True),
            )
        else:
            coins = coin_pack_amount_from_token(product_id)
            if coins is None:
                raise ValueError("Не удалось определить количество CC в платеже")
            receipt = f"✅ +{coins:,} CC зачислено.".replace(",", " ")
            if bonus_amount:
                receipt += (
                    "\n🎁 Бонус к первому пополнению: "
                    f"+{format_number(bonus_amount)} CC."
                )
            await message.answer(receipt)
    else:
        await message.answer("✅ Этот платеж уже обработан")


async def refund_telegram_payment(bot, session, user: User, charge_id: str) -> bool:
    """Request a Telegram refund only after local CC reversal preflight succeeds."""
    # Keep the global wallet lock order consistent: user first, then payment,
    # then paid-coin lots. This also serializes spending against the refund flag.
    locked_users = await lock_user_balances(session, (user.id,))
    user = next((item for item in locked_users if item.id == user.id), None)
    if user is None:
        raise ValueError("Пользователь не найден")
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
    if payment.kind == "currency_pack":
        # Reject spent/ambiguous coin lots before any external Stars refund.
        await validate_currency_pack_refund(session, user, payment)

    payment.status = "refund_pending"
    payment.refund_requested_at = datetime.now(timezone.utc)
    await session.commit()

    telegram_refunded = await bot.refund_star_payment(
        user_id=user.telegram_id,
        telegram_payment_charge_id=charge_id,
    )

    # Reacquire locks in the same user -> payment order after the network call.
    locked_users = await lock_user_balances(session, (user.id,))
    user = next((item for item in locked_users if item.id == user.id), None)
    if user is None:
        raise ValueError("Пользователь не найден")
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
