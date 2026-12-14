"""Creator finance, Stars withdrawals and operator reconciliation."""
import logging
import os
from datetime import timezone
from html import escape

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.services.admin_notifications import notify_admins
from app.models import (
    CreatorEarningEntry,
    CreatorStarsWithdrawal,
    CreatorStarsWithdrawalItem,
    User,
)
from app.services.creator_earnings import (
    MAX_HISTORY_OFFSET,
    CreatorEarningsNotFound,
    CreatorEarningsReport,
    EarningsHistoryPage,
    get_creator_earnings,
    get_creator_earnings_history,
)
from app.services.creator_revenue import (
    CreatorStarsBalance,
    _finish_withdrawal,
    create_creator_stars_withdrawal,
    get_creator_stars_balance,
    get_creator_stars_withdrawal_history,
    reconcile_creator_stars_withdrawal,
)
from app.services.payouts import (
    MIN_CREATOR_PAYOUT_STARS,
    PayoutConfigurationError,
    get_minimum_creator_payout_stars,
    creator_withdrawals_enabled,
    manual_payouts_enabled,
)
from app.utils.telegram_ids import parse_telegram_id_list

logger = logging.getLogger(__name__)
router = Router(name="creator_finance")
PAGE_SIZE = 10
PAGE_CALLBACK_PREFIX = "creator:finance:page:"
MANUAL_PAYOUT_PENDING_NOTE = "manual_payout_pending"


_TRANSACTION_TYPE_LABELS = {
    "circle_approval_reward": "Бонус за одобрение кружка (CC)",
    "withdrawable_circle_feed_reward": "Архивный бонус за одобрение кружка",
    "withdrawable_bundle_sale": "Архивное начисление с продажи набора",
    "creator_withdrawal_reserved": "Архивный резерв заявки",
    "creator_withdrawal_refund": "Возврат по архивной заявке",
    "author_bundle_purchase": "Покупка набора",
    "contact_purchase": "Открытие контакта",
}
_WITHDRAWAL_STATUS_LABELS = {
    "pending": "ожидает обработки",
    "processing": "в обработке",
    "paid": "выплачена",
    "refunded": "возвращена в доступный баланс",
    "manual_review": "ручная проверка",
}


def _format_stars(milli_stars: int) -> str:
    return f"{milli_stars / 1000:.3f}".rstrip("0").rstrip(".")


def _withdrawal_status_label(item: CreatorStarsWithdrawal) -> str:
    if item.status == "manual_review" and item.review_note == MANUAL_PAYOUT_PENDING_NOTE:
        return "ожидает ручной выплаты"
    return _WITHDRAWAL_STATUS_LABELS.get(item.status, item.status)


def _minimum_payout_stars() -> int:
    try:
        return get_minimum_creator_payout_stars()
    except PayoutConfigurationError:
        # Invalid payout settings disable transfers; keep the screen readable
        # and show the hard safety floor rather than crashing finance history.
        logger.exception("Invalid CREATOR_PAYOUT_MIN_STARS; displaying hard minimum")
        return MIN_CREATOR_PAYOUT_STARS


def _format_history(page: EarningsHistoryPage) -> str:
    if not page.items:
        return "История операций пока пуста."
    lines = ["<b>История операций</b>"]
    for entry in page.items:
        timestamp = entry.created_at
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        date_text = timestamp.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
        description = " ".join((entry.description or "").split())
        if len(description) > 120:
            description = description[:117] + "..."
        description = escape(description)
        if entry.kind == "transaction":
            label = _TRANSACTION_TYPE_LABELS.get(
                entry.status, entry.status.replace("_", " ")
            )
            if entry.status in {
                "withdrawable_circle_feed_reward",
                "withdrawable_bundle_sale",
                "creator_withdrawal_reserved",
                "creator_withdrawal_refund",
            }:
                details = f"Архивная запись · {escape(label)}"
            else:
                details = f"{entry.amount:+d} {escape(entry.currency)} · {escape(label)}"
            if description:
                details += f" — {description}"
        elif entry.kind in {"bundle_sale", "contact_sale"}:
            details = (
                f"оборот {entry.amount} CC; доля автора "
                f"{entry.creator_amount} CC; комиссия {entry.commission_amount} CC"
            )
        elif entry.kind == "creator_earning":
            total = _format_stars(entry.amount)
            reserved = _format_stars(entry.creator_amount)
            settled = _format_stars(entry.commission_amount)
            remaining_milli = max(
                0,
                entry.amount - entry.creator_amount - entry.commission_amount,
            )
            remaining = _format_stars(remaining_milli)
            if entry.status == "pending":
                details = f"доля автора {total} Stars · на удержании: {remaining} Stars"
            else:
                details = f"доля автора {total} Stars · доступно: {remaining} Stars"
            if entry.creator_amount:
                details += f" · зарезервировано: {reserved} Stars"
            if entry.commission_amount:
                details += f" · выплачено: {settled} Stars"
            if description:
                details += f" — {description}"
        elif entry.kind == "withdrawal":
            label = _WITHDRAWAL_STATUS_LABELS.get(
                entry.status, entry.status.replace("_", " ")
            )
            details = f"Архивная заявка · статус: {escape(label)}"
        else:
            details = f"{entry.amount} {escape(entry.currency)} · {escape(entry.status)}"
        lines.append(f"• {date_text} — {details}")
    return "\n".join(lines)


def _pagination_keyboard(page: EarningsHistoryPage) -> InlineKeyboardMarkup | None:
    buttons: list[InlineKeyboardButton] = []
    if page.offset > 0:
        buttons.append(InlineKeyboardButton(
            text="← Назад",
            callback_data=f"{PAGE_CALLBACK_PREFIX}{max(0, page.offset - page.limit)}",
        ))
    if page.has_next and page.offset + page.limit <= MAX_HISTORY_OFFSET:
        buttons.append(InlineKeyboardButton(
            text="Далее →",
            callback_data=f"{PAGE_CALLBACK_PREFIX}{page.offset + page.limit}",
        ))
    return InlineKeyboardMarkup(inline_keyboard=[buttons]) if buttons else None


def render_finance_screen(
    report: CreatorEarningsReport,
    page: EarningsHistoryPage,
    balance: CreatorStarsBalance,
    *,
    transfers_enabled: bool,
    manual_mode: bool = False,
    withdrawals: tuple[CreatorStarsWithdrawal, ...] = (),
) -> str:
    lines = [
        "<b>💰 Финансы автора</b>",
        "━━━━━━━━━━━━━━━━━━",
        "💎 <b>БАЛАНС В TELEGRAM STARS</b>",
        f"🟢 Доступно к выводу: <b>{_format_stars(balance.available_milli_stars)} Stars</b>",
        f"⏳ На удержании: {_format_stars(balance.pending_milli_stars)} Stars",
        f"🔒 Зарезервировано заявками: {_format_stars(balance.reserved_milli_stars)} Stars",
        f"✅ Уже выплачено: {_format_stars(balance.settled_milli_stars)} Stars",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📊 <b>ДВЕ РАЗНЫЕ ВАЛЮТЫ</b>",
        "🪙 <b>CC</b> — внутренняя валюта для просмотра кружков и покупок в боте. Её нельзя вывести.",
        "💎 <b>Stars</b> — отдельный доход автора. Начисляется только с оплаченной части покупок, совершённых за купленные CC.",
        "Бонусные, реферальные, промо- и старые CC не создают выводимый доход.",
        "🤝 Доля автора — <b>40%</b>, доля платформы — <b>60%</b>.",
        "⚡ Новое начисление становится доступным сразу после успешного платного действия.",
        f"💸 Минимальный вывод — <b>{_minimum_payout_stars()} Stars</b>.",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📊 <b>ИСТОРИЧЕСКАЯ СТАТИСТИКА CC</b>",
        f"🎬 Одобренных кружков: {report.approved_circles}.",
        f"🎁 Бонусы за одобрение: {report.approval_bonus_cc} CC.",
        f"🎁 Наборы: {report.bundle_sales.count}; оборот {report.bundle_sales.gross_cc} CC.",
        "   Доля автора по сохранённым полям: "
        f"{report.bundle_sales.creator_share_cc} CC; комиссия платформы: "
        f"{report.bundle_sales.platform_commission_cc} CC.",
        f"🔓 Контакты: {report.contact_openings.count}; оборот {report.contact_openings.gross_cc} CC.",
        "   Доля автора по сохранённым полям: "
        f"{report.contact_openings.creator_share_cc} CC; комиссия платформы: "
        f"{report.contact_openings.platform_commission_cc} CC.",
        "Оборот CC — сумма покупок, а не заработок автора; доля и комиссия показаны отдельно.",
        f"💰 Обычный баланс: {report.regular_balance_cc} CC.",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📤 <b>ПОСЛЕДНИЕ ЗАЯВКИ НА ВЫВОД</b>",
        *(
            [
                f"#{item.id} · {item.amount_stars} Stars · "
                f"{_withdrawal_status_label(item)}"
                for item in withdrawals
            ] or ["Заявок пока нет."]
        ),
        "",
        (
            "✍️ Выплаты сейчас ручные: после заявки администратор отправит Stars и отметит перевод в боте."
            if manual_mode
            else (
                "🚀 Автовыплаты через TgSuperstars подключены."
                if transfers_enabled
                else "Начисления Stars учитываются отдельно от CC. Для вывода нужна активная настройка способа выплаты."
            )
        ),
        "",
        _format_history(page),
    ]
    return "\n".join(lines)


async def _load_finance_screen(
    telegram_id: int,
    offset: int = 0,
) -> tuple[
    CreatorEarningsReport,
    EarningsHistoryPage,
    CreatorStarsBalance,
    tuple[CreatorStarsWithdrawal, ...],
] | None:
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if user is None:
            return None
        report = await get_creator_earnings(session, user.id)
        history = await get_creator_earnings_history(
            session, user.id, offset=offset, limit=PAGE_SIZE
        )
        balance = await get_creator_stars_balance(session, user.id)
        withdrawals = await get_creator_stars_withdrawal_history(session, user.id)
        return report, history, balance, withdrawals


def _finance_keyboard(
    page: EarningsHistoryPage,
    balance: CreatorStarsBalance,
    *,
    transfers_enabled: bool,
    has_active_withdrawal: bool = False,
) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    if (
        transfers_enabled
        and not has_active_withdrawal
        and balance.available_stars >= _minimum_payout_stars()
    ):
        rows.append([InlineKeyboardButton(
            text=f"💸 Вывести {balance.available_stars} Stars",
            callback_data="creator:payout:request",
        )])
    pagination = _pagination_keyboard(page)
    if pagination:
        rows.extend(pagination.inline_keyboard)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def _send_finance(message: Message, telegram_id: int) -> None:
    if message.chat.type != ChatType.PRIVATE:
        await message.answer("Финансы автора доступны только в личном чате с ботом.")
        return
    try:
        result = await _load_finance_screen(telegram_id)
    except CreatorEarningsNotFound:
        result = None
    if result is None:
        await message.answer("Профиль пользователя не найден. Финансовая статистика недоступна.")
        return
    report, history, balance, withdrawals = result
    manual_mode = manual_payouts_enabled()
    transfers = creator_withdrawals_enabled()
    has_active_withdrawal = any(
        item.status in {"pending", "processing", "manual_review"}
        for item in withdrawals
    )
    await message.answer(
        render_finance_screen(
            report, history, balance,
            transfers_enabled=transfers,
            manual_mode=manual_mode,
            withdrawals=withdrawals,
        ),
        reply_markup=_finance_keyboard(
            history,
            balance,
            transfers_enabled=transfers,
            has_active_withdrawal=has_active_withdrawal,
        ),
    )


@router.message(Command("creator_finance"))
async def show_creator_finance(message: Message) -> None:
    if message.from_user is not None:
        await _send_finance(message, message.from_user.id)


@router.callback_query(F.data == "creator:finance:open")
async def open_creator_finance(callback: CallbackQuery) -> None:
    if not isinstance(callback.message, Message) or callback.message.chat.type != ChatType.PRIVATE:
        await callback.answer("Финансы доступны только в личном чате.", show_alert=True)
        return
    await callback.answer()
    await _send_finance(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith(PAGE_CALLBACK_PREFIX))
async def show_creator_finance_page(callback: CallbackQuery) -> None:
    if callback.from_user is None or callback.message is None:
        await callback.answer("Не удалось открыть историю.", show_alert=True)
        return
    if callback.message.chat.type != ChatType.PRIVATE:
        await callback.answer("История доступна только в личном чате.", show_alert=True)
        return
    raw_offset = (callback.data or "").removeprefix(PAGE_CALLBACK_PREFIX)
    try:
        offset = int(raw_offset)
        if offset < 0 or offset > MAX_HISTORY_OFFSET or offset % PAGE_SIZE:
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
    report, history, balance, withdrawals = result
    has_active_withdrawal = any(
        item.status in {"pending", "processing", "manual_review"}
        for item in withdrawals
    )
    manual_mode = manual_payouts_enabled()
    transfers = creator_withdrawals_enabled()
    await callback.message.answer(
        render_finance_screen(
            report, history, balance,
            transfers_enabled=transfers,
            manual_mode=manual_mode,
            withdrawals=withdrawals,
        ),
        reply_markup=_finance_keyboard(
            history,
            balance,
            transfers_enabled=transfers,
            has_active_withdrawal=has_active_withdrawal,
        ),
    )
    await callback.answer()


@router.callback_query(F.data == "creator:payout:request")
async def request_creator_payout(callback: CallbackQuery) -> None:
    if callback.message is None or callback.message.chat.type != ChatType.PRIVATE:
        await callback.answer("Вывод доступен только в личном чате.", show_alert=True)
        return
    manual_mode = manual_payouts_enabled()
    if manual_mode and not parse_telegram_id_list(os.getenv("ADMIN_IDS", "")):
        await callback.answer(
            "Ручной вывод пока не настроен: администратор не указан.",
            show_alert=True,
        )
        return
    if not creator_withdrawals_enabled():
        await callback.answer(
            "Вывод Stars пока не настроен. Обратитесь к администратору.",
            show_alert=True,
        )
        return
    try:
        async with AsyncSessionLocal() as session:
            request = await create_creator_stars_withdrawal(
                session,
                callback.from_user.id,
                telegram_username=callback.from_user.username or "",
            )
            request_id = request.id
            amount = request.amount_stars
            destination = request.destination_username
            if manual_mode:
                request.status = "manual_review"
                request.review_note = MANUAL_PAYOUT_PENDING_NOTE
            await session.commit()

        if manual_mode:
            username = escape((callback.from_user.username or destination.lstrip("@"))[:64])
            full_name = escape((callback.from_user.full_name or "Автор")[:128])
            try:
                await notify_admins(
                    callback.bot,
                    (
                        "<b>💸 Новая заявка на ручную выплату Stars</b>\n"
                        f"Заявка: <b>#{request_id}</b>\n"
                        f"Получатель: <b>{full_name}</b> · @{username}\n"
                        f"Telegram ID: <code>{callback.from_user.id}</code>\n"
                        f"Сумма: <b>{amount} Stars</b>\n\n"
                        "Важно: Stars из личного баланса напрямую не переводятся. Открой «Подарить Stars» и купи Stars для получателя. Подтверди заявку только после того, как Stars поступили на его аккаунт."
                    ),
                    button_text="✅ Я уже отправил Stars",
                    callback_data=f"admin:creator_payout:paid:{request_id}",
                )
            except Exception:
                logger.exception("Could not notify admins about manual Stars payout %s", request_id)
            await callback.answer("Заявка передана администратору.")
            await callback.message.answer(
                f"✅ Заявка <b>#{request_id}</b> на <b>{amount} Stars</b> принята.\n"
                f"Получатель: @{escape(destination.lstrip('@'))}.\n\n"
                "Выплата проводится вручную. Администратор отправит Stars и обновит статус заявки."
            )
            return

        await callback.answer("Заявка создана. Отправляем Stars…")
        try:
            await reconcile_creator_stars_withdrawal(request_id)
        except Exception:
            # The request and its balance reservation are already committed.
            # The worker will retry with the exact same provider idempotency key.
            logger.exception("Immediate Stars payout reconciliation failed: %s", request_id)
        async with AsyncSessionLocal() as session:
            current = await session.scalar(
                select(CreatorStarsWithdrawal).where(
                    CreatorStarsWithdrawal.id == request_id
                )
            )
            status = current.status if current else "processing"
        if status == "paid":
            result_text = f"✅ Выплата {amount} Stars завершена."
        elif status == "manual_review":
            result_text = (
                f"⚠️ Заявка на {amount} Stars остановлена для ручной сверки. "
                "Средства зарезервированы и не будут отправлены повторно автоматически."
            )
        elif status == "refunded":
            result_text = "Выплата не выполнена. Сумма возвращена в доступный баланс."
        else:
            result_text = (
                f"⏳ Заявка на {amount} Stars принята и находится в обработке. "
                "Статус будет обновляться автоматически."
            )
        await callback.message.answer(result_text)
    except (ValueError, PayoutConfigurationError) as exc:
        await callback.answer(str(exc), show_alert=True)
    except Exception:
        logger.exception("Creator payout request failed")
        await callback.answer(
            "Не удалось создать выплату. Средства не списаны; обратитесь в поддержку.",
            show_alert=True,
        )


@router.message(Command("creator_payouts"))
async def list_creator_payout_reviews(message: Message) -> None:
    if message.from_user is None or message.from_user.id not in parse_telegram_id_list(
        os.getenv("ADMIN_IDS", "")
    ):
        return
    async with AsyncSessionLocal() as session:
        rows = list((await session.scalars(
            select(CreatorStarsWithdrawal)
            .where(CreatorStarsWithdrawal.status == "manual_review")
            .order_by(CreatorStarsWithdrawal.created_at, CreatorStarsWithdrawal.id)
            .limit(20)
        )).all())
    if not rows:
        await message.answer("Заявок на выплату Stars нет.")
        return
    await message.answer(
        "<b>📤 Заявки на выплату Stars</b>\n"
        "Для ручной выплаты используй «Подарить Stars» и купи Stars для получателя. "
        "Личный баланс Stars нельзя переводить напрямую. "
        "Отмечай выплату только после фактического зачисления. "
        "Отмена заявки возвращает резерв в доступный баланс автора."
    )
    for request in rows:
        manual_request = request.review_note == MANUAL_PAYOUT_PENDING_NOTE
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Я отправил Stars" if manual_request else "✅ Подтверждена у провайдера",
                    callback_data=f"admin:creator_payout:paid:{request.id}",
                ),
                InlineKeyboardButton(
                    text="↩️ Отменить заявку" if manual_request else "↩️ Провайдер вернул средства",
                    callback_data=f"admin:creator_payout:refunded:{request.id}",
                ),
            ]
        ])
        description = (
            "Ручная выплата: купи Stars через «Подарить Stars» для этого получателя, затем подтверди."
            if manual_request
            else (
                f"Заказ TgSuperstars: {escape(request.provider_order_id or 'не получен')}\n"
                f"Ошибка: {escape(request.last_error_code or 'не указана')}"
            )
        )
        await message.answer(
            f"Выплата #{request.id} · <b>{request.amount_stars} Stars</b> · "
            f"{escape(request.destination_username)}\n{description}",
            reply_markup=keyboard,
        )


@router.callback_query(F.data.startswith("admin:creator_payout:"))
async def resolve_creator_payout_review(callback: CallbackQuery) -> None:
    if callback.from_user.id not in parse_telegram_id_list(os.getenv("ADMIN_IDS", "")):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 4 or parts[2] not in {"paid", "refunded"}:
        await callback.answer("Некорректное действие.", show_alert=True)
        return
    try:
        request_id = int(parts[3])
    except ValueError:
        await callback.answer("Некорректный номер выплаты.", show_alert=True)
        return
    try:
        async with AsyncSessionLocal() as session:
            request = await session.scalar(
                select(CreatorStarsWithdrawal)
                .where(CreatorStarsWithdrawal.id == request_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if request is None or request.status != "manual_review":
                raise ValueError("Заявка уже обработана или не найдена.")
            user = await session.scalar(
                select(User).where(User.id == request.user_id)
            )
            user_telegram_id = user.telegram_id if user else None
            request_amount = request.amount_stars
            await _finish_withdrawal(
                session,
                request,
                paid=parts[2] == "paid",
            )
            request.reviewed_by_telegram_id = callback.from_user.id
            manual_request = request.review_note == MANUAL_PAYOUT_PENDING_NOTE
            if manual_request:
                request.review_note = (
                    "manual_stars_sent_by_admin"
                    if parts[2] == "paid"
                    else "manual_payout_cancelled_by_admin"
                )
            else:
                request.review_note = (
                    "Provider dashboard manually confirmed paid"
                    if parts[2] == "paid"
                    else "Provider dashboard manually confirmed refunded"
                )
            await session.commit()
        await callback.answer("Статус выплаты обновлён.")
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
        if user_telegram_id:
            try:
                if parts[2] == "paid" and manual_request:
                    notice = f"✅ Администратор подтвердил ручную выплату {request_amount} Stars."
                elif parts[2] == "refunded" and manual_request:
                    notice = "↩️ Заявка отменена. Сумма снова доступна к выводу."
                elif parts[2] == "paid":
                    notice = f"✅ Выплата {request_amount} Stars подтверждена провайдером."
                else:
                    notice = "↩️ Провайдер вернул средства. Сумма снова доступна к выводу."
                await callback.bot.send_message(user_telegram_id, notice)
            except Exception:
                logger.exception("Could not notify creator about payout review %s", request_id)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
    except Exception:
        logger.exception("Creator payout review failed: %s", request_id)
        await callback.answer("Не удалось обновить заявку.", show_alert=True)
