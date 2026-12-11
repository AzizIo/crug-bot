"""Read-only creator finance screen.

The primary app dispatcher intentionally does not register this router yet; the
main integration flow owns button and router registration.
"""
from datetime import timezone
from html import escape

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models import User
from app.services.creator_earnings import (
    MAX_HISTORY_OFFSET,
    CreatorEarningsNotFound,
    CreatorEarningsReport,
    EarningsHistoryPage,
    get_creator_earnings,
    get_creator_earnings_history,
)

router = Router(name="creator_finance")
PAGE_SIZE = 10
PAGE_CALLBACK_PREFIX = "creator:finance:page:"

_TRANSACTION_TYPE_LABELS = {
    "circle_approval_reward": "Бонус за одобрение кружка (CC)",
    "withdrawable_circle_feed_reward": "Старый бонус за одобрение кружка (VC)",
    "withdrawable_bundle_sale": "Старое начисление с продажи набора (VC)",
    "creator_withdrawal_reserved": "Резерв заявки на вывод (VC)",
    "creator_withdrawal_refund": "Возврат по заявке на вывод (VC)",
    "author_bundle_purchase": "Покупка набора",
    "contact_purchase": "Открытие контакта",
}
_WITHDRAWAL_STATUS_LABELS = {
    "pending": "ожидает обработки",
    "processing": "в обработке",
    "paid": "выплачена",
    "rejected": "отклонена",
    "cancelled": "отменена",
}


def _format_history(page: EarningsHistoryPage) -> str:
    if not page.items:
        return "История операций пока пуста."

    lines = ["<b>История операций</b>"]
    for entry in page.items:
        timestamp = entry.created_at
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        timestamp = timestamp.astimezone(timezone.utc)
        date_text = timestamp.strftime("%d.%m.%Y %H:%M UTC")
        # Keep the Telegram message comfortably below its length limit even
        # when legacy transaction descriptions approach the DB's 256-char cap.
        # Keep each operation on one line so a legacy description cannot
        # visually inject a fake entry into the history.
        raw_description = " ".join((entry.description or "").split())
        if len(raw_description) > 120:
            raw_description = raw_description[:117] + "..."
        description = escape(raw_description)
        status = escape(entry.status)

        if entry.kind == "transaction":
            amount = f"{entry.amount:+d} {escape(entry.currency)}"
            transaction_label = _TRANSACTION_TYPE_LABELS.get(
                entry.status,
                entry.status.replace("_", " "),
            )
            details = f"{amount} · {escape(transaction_label)}"
            if description:
                details += f" — {description}"
        elif entry.kind == "bundle_sale":
            details = (
                f"оборот {entry.amount} CC; доля автора по записи "
                f"{entry.creator_amount} CC; комиссия {entry.commission_amount} CC"
            )
        elif entry.kind == "contact_sale":
            details = (
                f"оборот {entry.amount} CC; доля автора по записи "
                f"{entry.creator_amount} CC; комиссия {entry.commission_amount} CC"
            )
        elif entry.kind == "withdrawal":
            withdrawal_status = _WITHDRAWAL_STATUS_LABELS.get(
                entry.status,
                entry.status.replace("_", " "),
            )
            details = f"{entry.amount} VC · статус: {escape(withdrawal_status)}"
        else:
            details = f"{entry.amount} {escape(entry.currency)} · {status}"

        lines.append(f"• {date_text} — {details}")

    return "\n".join(lines)


def _pagination_keyboard(page: EarningsHistoryPage) -> InlineKeyboardMarkup | None:
    buttons: list[InlineKeyboardButton] = []
    if page.offset > 0:
        previous_offset = max(0, page.offset - page.limit)
        buttons.append(
            InlineKeyboardButton(
                text="← Назад",
                callback_data=f"{PAGE_CALLBACK_PREFIX}{previous_offset}",
            )
        )
    if page.has_next:
        next_offset = page.offset + page.limit
        if next_offset <= MAX_HISTORY_OFFSET:
            buttons.append(
                InlineKeyboardButton(
                    text="Далее →",
                    callback_data=f"{PAGE_CALLBACK_PREFIX}{next_offset}",
                )
            )
    return InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None


def render_finance_screen(
    report: CreatorEarningsReport,
    page: EarningsHistoryPage,
) -> str:
    bundle = report.bundle_sales
    contacts = report.contact_openings
    payout_status = (
        "Выплатная интеграция отмечена как доступная, но этот экран не отправляет платежи."
        if report.payouts_enabled
        else "Выплаты авторам сейчас отключены; создать заявку или отправить платёж здесь нельзя."
    )
    lines = [
        "<b>Финансы автора · только просмотр</b>",
        "",
        "<b>Фактически начислено</b>",
        (
            f"Бонус за одобрение кружка (обычно 6 CC): фактически начислено <b>{report.approval_bonus_cc} CC</b> "
            f"по {report.approval_bonus_count} положительным reward-транзакциям."
        ),
        f"Одобренных кружков: {report.approved_circles}.",
        "",
        "<b>Покупки наборов</b>",
        f"Записей о покупках (включая бесплатные): {bundle.count}.",
        f"Оборот проекта: {bundle.gross_cc} CC.",
        f"Комиссия платформы по сохранённым данным: {bundle.platform_commission_cc} CC.",
        f"Доля автора по сохранённым полям purchase: {bundle.creator_share_cc} CC.",
        "",
        "<b>Открытия контактов</b>",
        f"Количество: {contacts.count}.",
        f"Оборот проекта: {contacts.gross_cc} CC.",
        f"Комиссия платформы по сохранённым данным: {contacts.platform_commission_cc} CC.",
        f"Доля автора по сохранённым полям purchase: {contacts.creator_share_cc} CC.",
        "",
        "<b>Балансы</b>",
        f"Обычный баланс CC: {report.regular_balance_cc} CC.",
        f"Старый отдельный баланс VC: {report.legacy_vc_balance} VC.",
        "Доступно к выводу через этот экран: нет — экран только для просмотра; старый баланс VC не является новым расчётным доходом.",
        "",
        "<b>Будущая доля</b>",
        "Процент владельцем не утверждён. Расчёт не включён, новые начисления не создаются.",
        "Оборот проекта не является заработком автора. Доходы от просмотров не начисляются.",
        escape(payout_status),
        "",
        _format_history(page),
    ]
    return "\n".join(lines)


async def _load_finance_screen(
    telegram_id: int,
    offset: int = 0,
) -> tuple[CreatorEarningsReport, EarningsHistoryPage] | None:
    async with AsyncSessionLocal() as session:
        # Never accept a database user ID from callback data; map the sender's
        # Telegram ID to their own account for every screen and page request.
        user = await session.scalar(
            select(User).where(User.telegram_id == telegram_id)
        )
        if user is None:
            return None
        report = await get_creator_earnings(session, user.id)
        history = await get_creator_earnings_history(
            session,
            user.id,
            offset=offset,
            limit=PAGE_SIZE,
        )
        return report, history


@router.message(Command("creator_finance"))
async def show_creator_finance(message: Message) -> None:
    if message.from_user is None:
        return
    if message.chat.type != ChatType.PRIVATE:
        await message.answer("Финансовая статистика доступна только в личном чате с ботом.")
        return
    try:
        result = await _load_finance_screen(message.from_user.id)
    except CreatorEarningsNotFound:
        result = None
    if result is None:
        await message.answer("Профиль пользователя не найден. Финансовая статистика недоступна.")
        return
    report, history = result
    await message.answer(
        render_finance_screen(report, history),
        reply_markup=_pagination_keyboard(history),
    )


@router.callback_query(F.data.startswith(PAGE_CALLBACK_PREFIX))
async def show_creator_finance_page(callback: CallbackQuery) -> None:
    if callback.from_user is None or callback.message is None:
        await callback.answer("Не удалось открыть историю.", show_alert=True)
        return
    if callback.message.chat.type != ChatType.PRIVATE:
        await callback.answer(
            "Финансовая статистика доступна только в личном чате с ботом.",
            show_alert=True,
        )
        return
    raw_offset = (callback.data or "").removeprefix(PAGE_CALLBACK_PREFIX)
    try:
        offset = int(raw_offset)
        if offset < 0 or offset > MAX_HISTORY_OFFSET or offset % PAGE_SIZE != 0:
            raise ValueError
    except ValueError:
        await callback.answer("Некорректная страница истории.", show_alert=True)
        return

    try:
        result = await _load_finance_screen(callback.from_user.id, offset)
    except CreatorEarningsNotFound:
        result = None
    if result is None:
        await callback.answer("Профиль пользователя не найден.", show_alert=True)
        return

    report, history = result
    await callback.message.answer(
        render_finance_screen(report, history),
        reply_markup=_pagination_keyboard(history),
    )
    await callback.answer()
