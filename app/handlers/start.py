from html import escape

from aiogram import F, Router, types
from aiogram.filters import CommandStart

from app.db import AsyncSessionLocal
from app.services.users import get_or_create_user
from app.services.economy import daily_reward
from app.utils.ui import LOGO, NAME, back_menu, main_menu, more_menu

router = Router(name="start")


WELCOME = (
    f"<b>{LOGO}  {NAME.upper()}</b>\n"
    "<i>Ваша новая лента ярких моментов</i>\n\n"
    "<b>Смотрите.</b> Открывайте крутые видеокружки.\n"
    "<b>Создавайте.</b> Публикуйте свои истории.\n"
    "<b>Развивайтесь.</b> Получайте награды за популярность.\n\n"
    "Выберите раздел ниже 👇"
)


@router.message(CommandStart())
async def cmd_start(message: types.Message):
    referrer_id = None
    if message.text and " " in message.text:
        try:
            referrer_id = int(message.text.split(maxsplit=1)[1].removeprefix("ref_"))
        except (ValueError, IndexError):
            pass

    async with AsyncSessionLocal() as session:
        user = await get_or_create_user(session, message.from_user, referrer_id)
        await session.commit()

    await message.answer(WELCOME, reply_markup=main_menu(user.is_premium))


@router.callback_query(F.data == "menu")
async def open_menu(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
    await callback.message.edit_text(WELCOME, reply_markup=main_menu(bool(user and user.is_premium)))
    await callback.answer()


@router.callback_query(F.data == "more")
async def open_more(callback: types.CallbackQuery):
    await callback.message.edit_text(
        "<b>✨ ЕЩЁ В CIRCLE NOVA</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Подборки, категории и приглашения — выберите нужный раздел:",
        reply_markup=more_menu(),
    )
    await callback.answer()


@router.callback_query(F.data == "profile")
async def profile(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select, func
        from app.models.user import User
        from app.models.videocircle import VideoCircle
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        published = await session.scalar(select(func.count()).select_from(VideoCircle).where(VideoCircle.author_id == user.id))
        views = await session.scalar(select(func.coalesce(func.sum(VideoCircle.views), 0)).where(VideoCircle.author_id == user.id))

    from app.utils.ui import format_number, progress_bar

    premium = "💎 ACTIVE" if user.is_premium else "○ Стандарт"
    xp_needed = user.level * 100
    text = (
        f"<b>◉ ЛИЧНЫЙ ПРОФИЛЬ</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"<b>{escape(user.full_name or 'Автор Circle Nova')}</b>"
        f"{' · @' + escape(user.username) if user.username else ''}\n"
        f"{premium}\n\n"
        f"💰 <b>{format_number(user.balance)}</b>  CC\n"
        f"⭐ Уровень <b>{user.level}</b>  ·  XP {format_number(user.xp)}/{xp_needed}\n"
        f"{progress_bar(min(user.xp, xp_needed), xp_needed)}\n\n"
        f"🎬 Кружков  <b>{format_number(published or 0)}</b>\n"
        f"👁 Просмотров  <b>{format_number(views or 0)}</b>\n"
        f"🔥 Серия  <b>{user.daily_streak} дн.</b>"
    )
    await callback.message.edit_text(text, reply_markup=back_menu())
    await callback.answer()


@router.callback_query(F.data == "daily")
async def claim_daily(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        try:
            reward, streak = await daily_reward(session, user)
            await session.commit()
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return

    await callback.message.edit_text(
        f"<b>🎁 ЕЖЕДНЕВНЫЙ БОНУС</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"<b>+{reward}</b> Circles Coin получено\n"
        f"🔥 Серия: <b>{streak} дн.</b>\n\n"
        f"<i>Возвращайтесь завтра — награда станет больше.</i>",
        reply_markup=back_menu(),
    )
    await callback.answer()


@router.callback_query(F.data == "referral")
async def referral(callback: types.CallbackQuery):
    bot_username = (await callback.bot.get_me()).username
    link = f"https://t.me/{bot_username}?start=ref_{callback.from_user.id}"
    await callback.message.edit_text(
        "<b>🔗 ПРИГЛАСИ ДРУГА</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "<b>Ваш бонус:</b> 25 CC за друга\n"
        "<b>Бонус друга:</b> 10 CC при входе\n\n"
        "Поделитесь персональной ссылкой:\n"
        f"<code>{link}</code>\n\n"
        "<i>Один раз за каждого нового пользователя.</i>",
        reply_markup=back_menu(),
    )
    await callback.answer()
