import logging
import os
from dataclasses import dataclass
from html import escape

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import selectinload

from app.db import AsyncSessionLocal
from app.handlers.states import (
    AdminCircleDeleteConfirmation,
    AdminCircleRejectReason,
)
from app.models.admin_action_log import AdminActionLog
from app.models.complaint import Complaint
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.models.videocircle_purchase import VideoCirclePurchase
from app.services.content_notifications import register_published_circle
from app.services.moderation import (
    award_circle_approval_rewards,
    lock_author_for_moderation,
)
from app.utils.callbacks import parse_bounded_int
from app.utils.telegram_ids import parse_telegram_id_list

logger = logging.getLogger(__name__)
router = Router(name="admin_preview")

PAGE_SIZE = 8
FILTERS = {
    "all": "Все публикации",
    "pending": "Ожидают модерации",
    "approved": "Опубликованные",
    "rejected": "Отклонённые",
    "complaints": "С жалобами",
}
STATUSES = {
    "pending": "⏳ Ожидает модерации",
    "approved": "✅ Опубликован",
    "rejected": "❌ Отклонён",
    "deleted": "🗑 Удалён из ленты",
}
ACTION_STATUS = {
    "approve": ("pending", "approved", True),
    "reject": ("pending", "rejected", True),
    "reject_reason": ("pending", "rejected", True),
    "resubmit": (("approved", "rejected"), "pending", False),
    "delete": (("pending", "approved", "rejected"), "deleted", True),
}


@dataclass(frozen=True)
class PreviewActionResult:
    circle: VideoCircle
    author: User | None
    creator_reward: int = 0
    inviter_telegram_id: int | None = None
    referral_reward: int = 0

    def __iter__(self):
        # Keep the existing two-value unpacking contract for callers/tests.
        yield self.circle
        yield self.author


@dataclass(frozen=True)
class PreviewCard:
    circle: VideoCircle
    author: User | None
    complaint_count: int
    purchase_count: int
    purchase_total: int
    creator_total: int


def _admin_ids() -> set[int]:
    return parse_telegram_id_list(os.getenv("ADMIN_IDS", ""))


def _is_admin(telegram_id: int) -> bool:
    return telegram_id in _admin_ids()


def _filter_clause(filter_key: str):
    if filter_key not in FILTERS:
        raise ValueError("Неизвестный фильтр")
    if filter_key == "all":
        return ()
    if filter_key == "complaints":
        return (
            exists().where(
                Complaint.videocircle_id == VideoCircle.id,
                Complaint.status == "open",
            ),
        )
    return (VideoCircle.status == filter_key,)


def _filter_query(filter_key: str):
    return select(VideoCircle).where(*_filter_clause(filter_key))


def _filter_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="Все публикации",
                callback_data="admin:preview:list:all:0",
                style=ButtonStyle.PRIMARY,
            ),
        ],
        [
            InlineKeyboardButton(
                text="Ожидают модерации",
                callback_data="admin:preview:list:pending:0",
            ),
            InlineKeyboardButton(
                text="Опубликованные",
                callback_data="admin:preview:list:approved:0",
            ),
        ],
        [
            InlineKeyboardButton(
                text="Отклонённые",
                callback_data="admin:preview:list:rejected:0",
            ),
            InlineKeyboardButton(
                text="С жалобами",
                callback_data="admin:preview:list:complaints:0",
            ),
        ],
        [InlineKeyboardButton(text="⬅️ В админ-панель", callback_data="admin:main")],
    ])


def _list_keyboard(
    circles: list[VideoCircle],
    *,
    filter_key: str,
    offset: int,
    total: int,
) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=(
                    f"{STATUSES.get(circle.status, circle.status)} · "
                    f"#{circle.id} · {circle.created_at:%d.%m.%Y}"
                ),
                callback_data=f"admin:preview:item:{filter_key}:{offset + index}:{offset}",
            )
        ]
        for index, circle in enumerate(circles)
    ]
    navigation = []
    if offset > 0:
        navigation.append(InlineKeyboardButton(
            text="⬅️ Назад",
            callback_data=f"admin:preview:list:{filter_key}:{max(0, offset - PAGE_SIZE)}",
        ))
    if offset + PAGE_SIZE < total:
        navigation.append(InlineKeyboardButton(
            text="Далее ➡️",
            callback_data=f"admin:preview:list:{filter_key}:{offset + PAGE_SIZE}",
        ))
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="Фильтры", callback_data="admin:preview:filters")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _item_keyboard(
    card: PreviewCard,
    *,
    filter_key: str,
    index: int,
    page_offset: int,
) -> InlineKeyboardMarkup:
    circle = card.circle
    rows = []
    if circle.status == "pending" and not circle.is_moderated:
        rows.append([
            InlineKeyboardButton(
                text="✅ Одобрить",
                callback_data=f"admin:preview:approve:{circle.id}:{filter_key}:{index}:{page_offset}",
                style=ButtonStyle.SUCCESS,
            ),
            InlineKeyboardButton(
                text="❌ Отклонить",
                callback_data=f"admin:preview:reject:{circle.id}:{filter_key}:{index}:{page_offset}",
                style=ButtonStyle.DANGER,
            ),
        ])
        rows.append([InlineKeyboardButton(
            text="❌ Отклонить с причиной",
            callback_data=f"admin:preview:reject_reason:{circle.id}:{filter_key}:{index}:{page_offset}",
            style=ButtonStyle.DANGER,
        )])
    elif circle.status in {"approved", "rejected"}:
        rows.append([InlineKeyboardButton(
            text="🔁 На повторную модерацию",
            callback_data=f"admin:preview:resubmit:{circle.id}:{filter_key}:{index}:{page_offset}",
            style=ButtonStyle.PRIMARY,
        )])

    if circle.status != "deleted":
        rows.append([InlineKeyboardButton(
            text="🗑 Удалить публикацию",
            callback_data=f"admin:preview:delete:{circle.id}:{filter_key}:{index}:{page_offset}",
            style=ButtonStyle.DANGER,
        )])
    if card.author:
        rows.append([InlineKeyboardButton(
            text="👤 Профиль автора",
            callback_data=f"admin:preview:author:{circle.id}:{filter_key}:{index}:{page_offset}",
        )])
    if card.complaint_count:
        rows.append([InlineKeyboardButton(
            text=f"⚠️ Жалобы ({card.complaint_count})",
            callback_data=(
                f"admin:preview:complaints:{circle.id}:{filter_key}:"
                f"{index}:{(index // PAGE_SIZE) * PAGE_SIZE}"
            ),
        )])

    navigation = []
    if index > 0:
        navigation.append(InlineKeyboardButton(
            text="⬅️ Предыдущая",
            callback_data=(
                f"admin:preview:item:{filter_key}:{index - 1}:"
                f"{((index - 1) // PAGE_SIZE) * PAGE_SIZE}"
            ),
        ))
    navigation.append(InlineKeyboardButton(
        text="К списку",
        callback_data=f"admin:preview:list:{filter_key}:{(index // PAGE_SIZE) * PAGE_SIZE}",
    ))
    navigation.append(InlineKeyboardButton(
        text="Следующая ➡️",
        callback_data=(
            f"admin:preview:item:{filter_key}:{index + 1}:"
            f"{((index + 1) // PAGE_SIZE) * PAGE_SIZE}"
        ),
    ))
    rows.append(navigation)
    rows.append([InlineKeyboardButton(text="Фильтры", callback_data="admin:preview:filters")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _confirmation_keyboard(
    circle_id: int,
    filter_key: str,
    index: int,
    page_offset: int,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="Да, удалить из ленты",
            callback_data=f"admin:preview:delete_confirm:{circle_id}:{filter_key}:{index}:{page_offset}",
            style=ButtonStyle.DANGER,
        )],
        [InlineKeyboardButton(
            text="Отмена",
            callback_data=f"admin:preview:delete_cancel:{circle_id}:{filter_key}:{index}:{page_offset}",
        )],
    ])


async def apply_preview_action(
    session,
    *,
    admin_telegram_id: int,
    circle_id: int,
    action: str,
    reason: str | None = None,
) -> PreviewActionResult:
    if not _is_admin(admin_telegram_id):
        raise ValueError("Нет доступа")
    if action not in ACTION_STATUS:
        raise ValueError("Неизвестное действие")
    author_id = await session.scalar(
        select(VideoCircle.author_id).where(VideoCircle.id == circle_id)
    )
    if author_id is None:
        raise ValueError("Публикация не найдена")
    author = await lock_author_for_moderation(session, author_id)
    if author is None:
        raise ValueError("Автор не найден")

    # Lock author/referrer rows before the circle. Bundle purchases lock the
    # same user rows first, so either the purchase finishes before moderation
    # or sees the publication's final moderated status.
    circle = await session.scalar(
        select(VideoCircle)
        .where(VideoCircle.id == circle_id)
        .with_for_update(of=VideoCircle)
        .execution_options(populate_existing=True)
    )
    if not circle or circle.author_id != author.id:
        raise ValueError("Публикация не найдена")
    expected, new_status, is_moderated = ACTION_STATUS[action]
    allowed_statuses = (expected,) if isinstance(expected, str) else expected
    if circle.status not in allowed_statuses:
        raise ValueError("Статус публикации уже изменён другим администратором")
    if action == "approve" and circle.is_moderated:
        raise ValueError("Публикация уже обработана")
    if action in {"reject", "reject_reason"} and circle.is_moderated:
        raise ValueError("Публикация уже обработана")
    if action == "resubmit" and not circle.is_moderated:
        raise ValueError("Публикация не проходила модерацию")

    creator_reward = 0
    inviter_telegram_id = None
    referral_reward = 0
    if action == "approve":
        (
            creator_reward,
            inviter_telegram_id,
            referral_reward,
        ) = await award_circle_approval_rewards(session, circle, author)
    circle.status = new_status
    circle.is_moderated = is_moderated
    if action == "approve":
        await register_published_circle(
            session,
            circle.id,
            source="community",
        )
    session.add(AdminActionLog(
        admin_telegram_id=admin_telegram_id,
        action=action,
        videocircle_id=circle.id,
        reason=reason,
    ))
    if action in {"reject", "reject_reason", "delete"}:
        await session.execute(
            update(Complaint)
            .where(
                Complaint.videocircle_id == circle.id,
                Complaint.status == "open",
            )
            .values(status="actioned")
        )
    await session.commit()
    return PreviewActionResult(
        circle=circle,
        author=author,
        creator_reward=creator_reward,
        inviter_telegram_id=inviter_telegram_id,
        referral_reward=referral_reward,
    )


async def _load_card(session, circle_id: int) -> PreviewCard | None:
    circle = await session.scalar(
        select(VideoCircle)
        .options(selectinload(VideoCircle.author))
        .where(VideoCircle.id == circle_id)
    )
    if not circle:
        return None
    complaint_count = await session.scalar(
        select(func.count(Complaint.id)).where(
            Complaint.videocircle_id == circle_id,
            Complaint.status == "open",
        )
    )
    purchase_count = await session.scalar(
        select(func.count(VideoCirclePurchase.id)).where(
            VideoCirclePurchase.videocircle_id == circle_id
        )
    )
    purchase_total = await session.scalar(
        select(func.coalesce(func.sum(VideoCirclePurchase.amount), 0)).where(
            VideoCirclePurchase.videocircle_id == circle_id
        )
    )
    creator_total = await session.scalar(
        select(func.coalesce(func.sum(VideoCirclePurchase.creator_amount), 0)).where(
            VideoCirclePurchase.videocircle_id == circle_id
        )
    )
    return PreviewCard(
        circle=circle,
        author=circle.author,
        complaint_count=complaint_count or 0,
        purchase_count=purchase_count or 0,
        purchase_total=purchase_total or 0,
        creator_total=creator_total or 0,
    )


def _status_text(circle: VideoCircle) -> str:
    return STATUSES.get(circle.status, escape(circle.status))


def _card_text(card: PreviewCard) -> str:
    circle = card.circle
    author = card.author
    username = f"@{escape(author.username)}" if author and author.username else "—"
    telegram_id = str(author.telegram_id) if author else "—"
    created_at = (
        circle.created_at.strftime("%d.%m.%Y %H:%M")
        if circle.created_at
        else "—"
    )
    description = escape(circle.description or "—")
    category = (
        f"{circle.category_record.emoji} {circle.category_record.name}".strip()
        if circle.category_record
        else "—"
    )
    text = (
        f"<b>Предпросмотр публикации #{circle.id}</b>\n"
        f"Автор: <code>{telegram_id}</code> · {username}\n"
        f"Создано: {created_at}\n"
        f"Описание: {description}\n"
        f"Категория: {escape(category)} · Просмотр: 1 CC\n"
        f"Статус: {_status_text(circle)}\n"
        f"Просмотры: {circle.views} · 👍 {circle.likes} · 👎 {circle.dislikes}\n"
        f"Жалобы: {card.complaint_count}"
    )
    if card.purchase_count:
        text += (
            f"\nПокупки: {card.purchase_count} · "
            f"оборот {card.purchase_total} CC · автору {card.creator_total} CC"
        )
    if not circle.file_id:
        text += "\n\n⚠️ У публикации нет сохранённого Telegram file_id."
    return text


async def _send_video_preview(bot, chat_id: int, file_id: str | None):
    if not file_id:
        return None, "У публикации нет сохранённого file_id."
    try:
        return await bot.send_video_note(
            chat_id=chat_id,
            video_note=file_id,
            protect_content=True,
        ), None
    except TelegramBadRequest:
        try:
            return await bot.send_video(
                chat_id=chat_id,
                video=file_id,
                protect_content=True,
            ), None
        except TelegramBadRequest:
            logger.warning("Telegram rejected video preview file_id in chat %s", chat_id)
            return None, "Telegram не принял сохранённый file_id для предпросмотра."


async def _delete_previous_video(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    previous_id = data.get("preview_video_message_id")
    previous_chat_id = data.get("preview_video_chat_id")
    if isinstance(previous_id, int) and isinstance(previous_chat_id, int):
        try:
            await callback.bot.delete_message(previous_chat_id, previous_id)
        except TelegramBadRequest:
            logger.info("Previous admin preview message was already unavailable")
    await state.update_data(
        preview_video_message_id=None,
        preview_video_chat_id=None,
    )


async def _show_filter_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.message.edit_text(
        "<b>👁 Предпросмотр кружков</b>\nВыберите фильтр публикаций:",
        reply_markup=_filter_menu_keyboard(),
    )
    await callback.answer()


async def _show_list(
    callback: CallbackQuery,
    state: FSMContext,
    filter_key: str,
    offset: int,
) -> None:
    if filter_key not in FILTERS or offset < 0:
        await callback.answer("Некорректный фильтр или страница", show_alert=True)
        return
    await _delete_previous_video(callback, state)
    async with AsyncSessionLocal() as session:
        total = await session.scalar(
            select(func.count(VideoCircle.id)).where(*_filter_clause(filter_key))
        )
        total = total or 0
        max_offset = ((total - 1) // PAGE_SIZE) * PAGE_SIZE if total else 0
        offset = min(offset, max_offset)
        circles = list((await session.scalars(
            _filter_query(filter_key)
            .options(selectinload(VideoCircle.author))
            .order_by(VideoCircle.created_at.desc(), VideoCircle.id.desc())
            .offset(offset)
            .limit(PAGE_SIZE)
        )).all())
    title = FILTERS[filter_key]
    text = (
        f"<b>👁 {escape(title)}</b>\n"
        f"Публикации: {total} · Страница {offset // PAGE_SIZE + 1}"
        if circles
        else f"<b>👁 {escape(title)}</b>\nПубликаций нет."
    )
    await callback.message.edit_text(
        text,
        reply_markup=_list_keyboard(
            circles,
            filter_key=filter_key,
            offset=offset,
            total=total,
        ),
    )
    await callback.answer()


async def _show_circle_card(
    callback: CallbackQuery,
    state: FSMContext,
    *,
    circle_id: int,
    filter_key: str,
    index: int,
    page_offset: int,
    send_video: bool = True,
) -> None:
    if filter_key not in FILTERS or circle_id <= 0 or index < 0 or page_offset < 0:
        await callback.answer("Некорректная публикация", show_alert=True)
        return
    await _delete_previous_video(callback, state)
    async with AsyncSessionLocal() as session:
        card = await _load_card(session, circle_id)
        if card:
            session.add(AdminActionLog(
                admin_telegram_id=callback.from_user.id,
                action="preview",
                videocircle_id=circle_id,
            ))
            await session.commit()
    if not card:
        await callback.answer("Публикация не найдена", show_alert=True)
        return

    video_message = None
    video_error = None
    if send_video:
        video_message, video_error = await _send_video_preview(
            callback.bot,
            callback.message.chat.id,
            card.circle.file_id,
        )
    text = _card_text(card)
    if video_error:
        text += f"\n\n⚠️ {escape(video_error)}"
    await callback.message.edit_text(
        text,
        reply_markup=_item_keyboard(
            card,
            filter_key=filter_key,
            index=index,
            page_offset=page_offset,
        ),
    )
    if video_message:
        await state.update_data(
            preview_video_message_id=video_message.message_id,
            preview_video_chat_id=callback.message.chat.id,
        )
    await callback.answer()


async def _show_author(
    callback: CallbackQuery,
    state: FSMContext,
    *,
    circle_id: int,
    filter_key: str,
    index: int,
    page_offset: int,
) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await _delete_previous_video(callback, state)
    async with AsyncSessionLocal() as session:
        card = await _load_card(session, circle_id)
        if not card or not card.author:
            await callback.answer("Автор не найден", show_alert=True)
            return
        session.add(AdminActionLog(
            admin_telegram_id=callback.from_user.id,
            action="author_profile",
            videocircle_id=circle_id,
        ))
        await session.commit()
    author = card.author
    text = (
        "<b>👤 Профиль автора</b>\n"
        f"Имя: {escape(author.full_name or '—')}\n"
        f"Username: {('@' + escape(author.username)) if author.username else '—'}\n"
        f"Telegram ID: <code>{author.telegram_id}</code>\n"
        f"Публикаций: {await _author_circle_count(author.id)}"
    )
    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="⬅️ К публикации",
                callback_data=(
                    f"admin:preview:item:{filter_key}:{index}:{page_offset}:{circle_id}"
                ),
            )
        ]]),
    )
    await callback.answer()


async def _show_complaints(
    callback: CallbackQuery,
    state: FSMContext,
    *,
    circle_id: int,
    filter_key: str,
    index: int,
    page_offset: int,
) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await _delete_previous_video(callback, state)
    async with AsyncSessionLocal() as session:
        card = await _load_card(session, circle_id)
        reports = list((await session.execute(
            select(Complaint, User)
            .join(User, User.id == Complaint.user_id)
            .where(
                Complaint.videocircle_id == circle_id,
                Complaint.status == "open",
            )
            .order_by(Complaint.created_at.desc(), Complaint.id.desc())
            .limit(20)
        )).all())
        if card:
            session.add(AdminActionLog(
                admin_telegram_id=callback.from_user.id,
                action="complaints_view",
                videocircle_id=circle_id,
            ))
            await session.commit()
    if not card:
        await callback.answer("Публикация не найдена", show_alert=True)
        return
    lines = []
    for complaint, reporter in reports:
        reporter_name = (
            f"@{escape(reporter.username)}"
            if reporter.username
            else escape(reporter.full_name or str(reporter.telegram_id))
        )
        report_date = complaint.created_at.strftime("%d.%m.%Y %H:%M")
        lines.append(
            f"• {report_date} · {reporter_name}: "
            f"{escape(complaint.reason or 'Причина не указана')}"
        )
    text = (
        f"<b>⚠️ Жалобы на публикацию #{circle_id}</b>\n"
        + ("\n".join(lines) if lines else "Открытых жалоб нет.")
    )
    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="⬅️ К публикации",
                callback_data=(
                    f"admin:preview:item:{filter_key}:{index}:"
                    f"{page_offset}:{circle_id}"
                ),
            )
        ]]),
    )
    await callback.answer()


async def _author_circle_count(author_id: int) -> int:
    async with AsyncSessionLocal() as session:
        return int(await session.scalar(
            select(func.count(VideoCircle.id)).where(VideoCircle.author_id == author_id)
        ) or 0)


async def _perform_action(
    callback: CallbackQuery,
    state: FSMContext,
    *,
    circle_id: int,
    action: str,
    filter_key: str,
    index: int,
    page_offset: int,
    reason: str | None = None,
) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return
    try:
        async with AsyncSessionLocal() as session:
            result = await apply_preview_action(
                session,
                admin_telegram_id=callback.from_user.id,
                circle_id=circle_id,
                action=action,
                reason=reason,
            )
            circle, author = result.circle, result.author
    except ValueError as error:
        await callback.answer(str(error), show_alert=True)
        return

    notification = None
    if author:
        if action == "approve":
            notification = (
                f"✅ Ваш кружок #{circle.id} одобрен и опубликован! Вам начислено "
                f"<b>{result.creator_reward} CC</b> на баланс."
                if result.creator_reward
                else f"✅ Ваш кружок #{circle.id} одобрен и опубликован."
            )
        elif action in {"reject", "reject_reason"}:
            notification = f"❌ Ваш кружок #{circle.id} отклонён."
            if reason:
                notification += f"\nПричина: {reason}"
        elif action == "resubmit":
            notification = f"🔁 Кружок #{circle.id} отправлен на повторную модерацию."
        else:
            notification = f"🗑 Публикация #{circle.id} удалена из ленты."

    await _show_circle_card(
        callback,
        state,
        circle_id=circle_id,
        filter_key=filter_key,
        index=index,
        page_offset=page_offset,
        send_video=False,
    )
    if author and notification:
        try:
            await callback.bot.send_message(author.telegram_id, notification)
        except TelegramForbiddenError:
            logger.info("Could not notify author %s about moderation", author.telegram_id)
    if result.inviter_telegram_id and result.referral_reward:
        try:
            await callback.bot.send_message(
                result.inviter_telegram_id,
                "🎉 Ваш приглашённый пользователь впервые опубликовал кружок. "
                f"Вам начислено <b>{result.referral_reward} CC</b>.",
            )
        except TelegramForbiddenError:
            logger.info(
                "Could not notify referrer %s about approval reward",
                result.inviter_telegram_id,
            )


async def handle_preview_callback(
    callback: CallbackQuery,
    state: FSMContext,
) -> bool:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Нет доступа", show_alert=True)
        return True
    data = callback.data or ""
    parts = data.split(":")
    current_state = await state.get_state()
    if current_state == AdminCircleDeleteConfirmation.waiting_for_confirmation.state:
        if not data.startswith("admin:preview:delete_confirm:"):
            await _delete_previous_video(callback, state)
            await state.clear()
    elif current_state == AdminCircleRejectReason.waiting_for_reason.state:
        if not data.startswith("admin:preview:reject_cancel:"):
            await _delete_previous_video(callback, state)
            await state.clear()
    if data == "admin:preview:filters":
        await _delete_previous_video(callback, state)
        await state.clear()
        await _show_filter_menu(callback, state)
        return True
    if len(parts) == 5 and parts[:3] == ["admin", "preview", "list"]:
        filter_key, offset_text = parts[3], parts[4]
        if filter_key not in FILTERS or parse_bounded_int(offset_text, minimum=0) is None:
            await callback.answer("Некорректная страница или фильтр", show_alert=True)
            return True
        await _show_list(callback, state, filter_key, int(offset_text))
        return True
    if len(parts) == 6 and parts[:3] == ["admin", "preview", "item"]:
        filter_key, index_text, page_text = parts[3:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        async with AsyncSessionLocal() as session:
            circle_id = await session.scalar(
                select(VideoCircle.id)
                .where(*_filter_clause(filter_key))
                .order_by(VideoCircle.created_at.desc(), VideoCircle.id.desc())
                .offset(int(index_text))
                .limit(1)
            )
        if not circle_id:
            await callback.answer("Больше нет публикаций в этом фильтре", show_alert=True)
            return True
        await _show_circle_card(
            callback,
            state,
            circle_id=circle_id,
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
        )
        return True
    if len(parts) == 7 and parts[:3] == ["admin", "preview", "item"]:
        filter_key, index_text, page_text, circle_text = parts[3:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        await _show_circle_card(
            callback,
            state,
            circle_id=int(circle_text),
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
            send_video=False,
        )
        return True

    if len(parts) == 7 and parts[:3] == ["admin", "preview", "author"]:
        circle_text, filter_key, index_text, page_text = parts[3:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректный автор", show_alert=True)
            return True
        await _show_author(
            callback,
            state,
            circle_id=int(circle_text),
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
        )
        return True

    if len(parts) == 7 and parts[:3] == ["admin", "preview", "complaints"]:
        circle_text, filter_key, index_text, page_text = parts[3:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        await _show_complaints(
            callback,
            state,
            circle_id=int(circle_text),
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
        )
        return True

    if len(parts) == 7 and parts[:3] == ["admin", "preview", "delete"]:
        circle_text, filter_key, index_text, page_text = parts[3:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        circle_id, index, page_offset = map(int, (circle_text, index_text, page_text))
        async with AsyncSessionLocal() as session:
            circle = await session.scalar(
                select(VideoCircle)
                .where(VideoCircle.id == circle_id)
            )
        if not circle or circle.status == "deleted":
            await callback.answer("Публикация уже удалена или не найдена", show_alert=True)
            return True
        await _delete_previous_video(callback, state)
        await state.set_data({
            "preview_delete_admin_id": callback.from_user.id,
            "preview_delete_circle_id": circle_id,
            "preview_delete_filter": filter_key,
            "preview_delete_index": index,
            "preview_delete_page": page_offset,
            "preview_delete_message_id": callback.message.message_id,
            "preview_delete_chat_id": callback.message.chat.id,
        })
        await state.set_state(AdminCircleDeleteConfirmation.waiting_for_confirmation)
        await callback.message.edit_text(
            f"⚠️ Удалить публикацию #{circle_id} из ленты?\n"
            "Запись и история покупок сохранятся, статус изменится на «Удалён из ленты».",
            reply_markup=_confirmation_keyboard(circle_id, filter_key, index, page_offset),
        )
        await callback.answer()
        return True

    if len(parts) == 7 and parts[:3] == ["admin", "preview", "delete_confirm"]:
        circle_text, filter_key, index_text, page_text = parts[3:]
        stored = await state.get_data()
        if (
            parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
            or stored.get("preview_delete_admin_id") != callback.from_user.id
            or stored.get("preview_delete_circle_id") != int(circle_text)
            or stored.get("preview_delete_filter") != filter_key
            or stored.get("preview_delete_index") != int(index_text)
            or stored.get("preview_delete_page") != int(page_text)
            or stored.get("preview_delete_message_id") != callback.message.message_id
            or stored.get("preview_delete_chat_id") != callback.message.chat.id
        ):
            await callback.answer("Подтверждение устарело. Откройте публикацию заново.", show_alert=True)
            return True
        await _delete_previous_video(callback, state)
        await state.clear()
        await _perform_action(
            callback,
            state,
            circle_id=int(circle_text),
            action="delete",
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
        )
        return True

    if len(parts) == 7 and parts[:3] == ["admin", "preview", "delete_cancel"]:
        circle_text, filter_key, index_text, page_text = parts[3:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        await _delete_previous_video(callback, state)
        await state.clear()
        await _show_circle_card(
            callback,
            state,
            circle_id=int(circle_text),
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
            send_video=False,
        )
        return True

    if len(parts) == 7 and parts[:3] == ["admin", "preview", "reject_cancel"]:
        _, _, _, circle_text, filter_key, index_text, page_text = parts
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        await _delete_previous_video(callback, state)
        await state.clear()
        await _show_circle_card(
            callback,
            state,
            circle_id=int(circle_text),
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
            send_video=False,
        )
        return True

    if len(parts) == 7 and parts[:3] == ["admin", "preview", "reject_reason"]:
        circle_text, filter_key, index_text, page_text = parts[3:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        current = await state.get_data()
        await state.update_data({
            **current,
            "preview_reject_admin_id": callback.from_user.id,
            "preview_reject_circle_id": int(circle_text),
            "preview_reject_filter": filter_key,
            "preview_reject_index": int(index_text),
            "preview_reject_page": int(page_text),
            "preview_reject_message_id": callback.message.message_id,
            "preview_reject_chat_id": callback.message.chat.id,
        })
        await state.set_state(AdminCircleRejectReason.waiting_for_reason)
        await callback.message.edit_text(
            f"Укажите причину отклонения публикации #{circle_text} "
            "(до 512 символов).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="Отмена",
                    callback_data=(
                        f"admin:preview:reject_cancel:{circle_text}:"
                        f"{filter_key}:{index_text}:{page_text}"
                    ),
                )
            ]]),
        )
        await callback.answer()
        return True

    if len(parts) == 7 and parts[:3] in (
        ["admin", "preview", "approve"],
        ["admin", "preview", "reject"],
        ["admin", "preview", "resubmit"],
    ):
        action, circle_text, filter_key, index_text, page_text = parts[2:]
        if (
            filter_key not in FILTERS
            or parse_bounded_int(circle_text, minimum=1) is None
            or parse_bounded_int(index_text, minimum=0) is None
            or parse_bounded_int(page_text, minimum=0) is None
        ):
            await callback.answer("Некорректная публикация", show_alert=True)
            return True
        await _perform_action(
            callback,
            state,
            circle_id=int(circle_text),
            action=action,
            filter_key=filter_key,
            index=int(index_text),
            page_offset=int(page_text),
        )
        return True

    await callback.answer("Некорректное действие предпросмотра", show_alert=True)
    return True


@router.message(AdminCircleRejectReason.waiting_for_reason, F.text)
async def receive_rejection_reason(message: Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    reason = (message.text or "").strip()
    if not reason or len(reason) > 512:
        await message.answer("Причина обязательна и должна быть не длиннее 512 символов.")
        return
    data = await state.get_data()
    if data.get("preview_reject_admin_id") != message.from_user.id:
        await state.clear()
        await message.answer("Сценарий отклонения устарел. Откройте публикацию заново.")
        return
    circle_id = data.get("preview_reject_circle_id")
    filter_key = data.get("preview_reject_filter")
    index = data.get("preview_reject_index")
    page_offset = data.get("preview_reject_page")
    if not all(isinstance(value, int) for value in (circle_id, index, page_offset)):
        await state.clear()
        await message.answer("Сценарий отклонения повреждён. Откройте публикацию заново.")
        return
    try:
        async with AsyncSessionLocal() as session:
            result = await apply_preview_action(
                session,
                admin_telegram_id=message.from_user.id,
                circle_id=circle_id,
                action="reject_reason",
                reason=reason,
            )
            circle, author = result.circle, result.author
    except ValueError as error:
        await state.clear()
        await message.answer(str(error))
        return
    preview_video_id = data.get("preview_video_message_id")
    preview_video_chat_id = data.get("preview_video_chat_id")
    chat_id = data.get("preview_reject_chat_id")
    message_id = data.get("preview_reject_message_id")
    await state.clear()
    await state.update_data(
        preview_video_message_id=preview_video_id,
        preview_video_chat_id=preview_video_chat_id,
    )
    if author:
        try:
            await message.bot.send_message(
                author.telegram_id,
                f"❌ Ваш кружок #{circle.id} отклонён.\nПричина: {reason}",
            )
        except TelegramForbiddenError:
            logger.info("Could not notify author %s about rejection", author.telegram_id)
    if isinstance(chat_id, int) and isinstance(message_id, int):
        async with AsyncSessionLocal() as session:
            card = await _load_card(session, circle_id)
        if card:
            await message.bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=_card_text(card),
                reply_markup=_item_keyboard(
                    card,
                    filter_key=filter_key,
                    index=index,
                    page_offset=page_offset,
                ),
            )
