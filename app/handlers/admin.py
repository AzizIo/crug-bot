import os
from aiogram import Router, F
from aiogram.enums import ButtonStyle
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

from app.db import AsyncSessionLocal
from app.models.user import User

router = Router(name="admin")


def _admin_ids() -> set[int]:
    raw = os.getenv("ADMIN_IDS", "")
    return {int(item.strip()) for item in raw.split(",") if item.strip().isdigit()}


@router.message(Command("admin"))
async def admin(message: Message):
    if message.from_user.id not in _admin_ids():
        await message.answer("⛔ Доступ запрещён.")
        return
    await message.answer(
        "<b>🛡 ADMIN CONSOLE</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Управление продуктом и контентом:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🧑 Пользователи", callback_data="admin:users", style=ButtonStyle.PRIMARY)],
            [InlineKeyboardButton(text="🎬 Модерация", callback_data="admin:moderation", style=ButtonStyle.PRIMARY)],
            [InlineKeyboardButton(text="📊 Аналитика", callback_data="admin:stats", style=ButtonStyle.PRIMARY)],
        ]),
    )


@router.callback_query(F.data.startswith("admin:"))
async def admin_callbacks(callback: CallbackQuery):
    if callback.from_user.id not in _admin_ids():
        await callback.answer("Нет доступа", show_alert=True)
        return

    async with AsyncSessionLocal() as session:
        if callback.data.startswith("admin:approve:") or callback.data.startswith("admin:reject:"):
            from app.models.videocircle import VideoCircle
            from sqlalchemy import select

            circle_id = int(callback.data.rsplit(":", 1)[1])
            circle = await session.scalar(select(VideoCircle).where(VideoCircle.id == circle_id))
            if not circle:
                await callback.answer("Кружок не найден", show_alert=True)
                return
            approve = callback.data.startswith("admin:approve:")
            circle.status = "approved" if approve else "rejected"
            circle.is_moderated = True
            await session.commit()

            author = await session.scalar(select(User).where(User.id == circle.author_id))
            if author:
                try:
                    await callback.bot.send_message(
                        author.telegram_id,
                        "✅ Кружок одобрен и опубликован!" if approve else "❌ Кружок отклонён модератором.",
                    )
                except Exception:
                    pass
            text = "✅ Кружок одобрен." if approve else "❌ Кружок отклонён."
            await callback.answer(text)

        elif callback.data == "admin:stats":
            from sqlalchemy import func, select
            from app.models.user import User
            from app.models.videocircle import VideoCircle
            users = await session.scalar(select(func.count()).select_from(User))
            circles = await session.scalar(select(func.count()).select_from(VideoCircle))
            pending = await session.scalar(select(func.count()).select_from(VideoCircle).where(VideoCircle.status == "pending"))
            text = (
                f"📊 <b>Аналитика</b>\n\n"
                f"👥 Пользователей: <b>{users or 0}</b>\n"
                f"🎬 Всего кружков: <b>{circles or 0}</b>\n"
                f"🧾 На модерации: <b>{pending or 0}</b>"
            )

        elif callback.data == "admin:moderation":
            from sqlalchemy import select
            from app.models.videocircle import VideoCircle
            pending = list((await session.scalars(
                select(VideoCircle).where(VideoCircle.status == "pending").order_by(VideoCircle.created_at.asc()).limit(10)
            )).all())
            if not pending:
                text = "✅ Нет кружков для модерации."
                await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")]]))
                await callback.answer()
                return
            text = f"🧾 <b>На модерации:</b> {len(pending)}"
            keyboard = []
            for circle in pending:
                keyboard.append([
                    InlineKeyboardButton(
                        text=f"✅ #{circle.id}",
                        callback_data=f"admin:approve:{circle.id}",
                        style=ButtonStyle.SUCCESS,
                    ),
                    InlineKeyboardButton(
                        text=f"❌ #{circle.id}",
                        callback_data=f"admin:reject:{circle.id}",
                        style=ButtonStyle.DANGER,
                    ),
                ])
            keyboard.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")])
            await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard))
            await callback.answer()
            return

        elif callback.data == "admin:users":
            from sqlalchemy import func, select
            from app.models.user import User
            total = await session.scalar(select(func.count()).select_from(User))
            blocked = await session.scalar(select(func.count()).select_from(User).where(User.is_blocked.is_(True)))
            users = list((await session.scalars(select(User).order_by(User.created_at.desc()).limit(10))).all())
            text = f"🧑 <b>Пользователи</b>\n\nВсего: <b>{total or 0}</b>\nЗаблокировано: <b>{blocked or 0}</b>"
            keyboard = []
            for user in users:
                state = "🔓 Разблокировать" if user.is_blocked else "🔒 Заблокировать"
                style = ButtonStyle.SUCCESS if user.is_blocked else ButtonStyle.DANGER
                keyboard.append([
                    InlineKeyboardButton(
                        text=f"{state} · {user.telegram_id}",
                        callback_data=f"admin:toggle_block:{user.id}",
                        style=style,
                    )
                ])
            keyboard.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:main")])
            await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard))
            await callback.answer()
            return

        elif callback.data.startswith("admin:toggle_block:"):
            user_id = int(callback.data.rsplit(":", 1)[1])
            target = await session.scalar(select(User).where(User.id == user_id))
            if not target:
                await callback.answer("Пользователь не найден", show_alert=True)
                return
            target.is_blocked = not target.is_blocked
            await session.commit()
            text = f"Пользователь <code>{target.telegram_id}</code> {'заблокирован' if target.is_blocked else 'разблокирован'}"

        elif callback.data == "admin:main":
            text = "🛡 <b>Панель администрирования</b>\n\nВыберите модуль:"

        else:
            text = "Неизвестный модуль."

    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🧑 Пользователи", callback_data="admin:users", style=ButtonStyle.PRIMARY)],
        [InlineKeyboardButton(text="🎬 Модерация", callback_data="admin:moderation", style=ButtonStyle.PRIMARY)],
        [InlineKeyboardButton(text="📊 Аналитика", callback_data="admin:stats", style=ButtonStyle.PRIMARY)],
    ]))
