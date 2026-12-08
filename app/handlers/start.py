from html import escape

from aiogram import F, Router, types
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.services.users import configured_reward, get_or_create_user
from app.services.economy import daily_reward
from app.services.sponsors import (
    SponsorCheckUnavailable,
    check_sponsor_membership,
    sponsor_keyboard,
)
from app.utils.ui import LOGO, NAME, back_menu, main_menu

router = Router(name="start")


WELCOME = (
    f"<b>{LOGO}  {NAME.upper()}</b>\n"
    "<i>Ваша новая лента ярких моментов</i>\n\n"
    "<b>Смотрите.</b> Открывайте крутые видеокружки.\n"
    "<b>Создавайте.</b> Публикуйте свои истории.\n"
    "<b>Развивайтесь.</b> Получайте награды за популярность.\n\n"
    "Выберите раздел ниже ➡️"
)


def _parse_referrer_id(parameter: str | None) -> int | None:
    if not parameter or not parameter.startswith("ref_"):
        return None
    value = parameter.removeprefix("ref_")
    if not 1 <= len(value) <= 19 or not value.isascii() or not value.isdecimal():
        return None
    referrer_id = int(value)
    if not 0 < referrer_id <= 9_223_372_036_854_775_807:
        return None
    return referrer_id


@router.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await _clear_feed(message, state)
    parts = message.text.split(maxsplit=1) if message.text else []
    referrer_id = _parse_referrer_id(parts[1] if len(parts) > 1 else None)

    async with AsyncSessionLocal() as session:
        user = await get_or_create_user(session, message.from_user, referrer_id)
        await session.commit()

    try:
        is_subscribed, sponsors = await check_sponsor_membership(
            message.bot,
            message.from_user.id,
            force=True,
        )
    except SponsorCheckUnavailable:
        await message.answer(
            "Не удалось проверить подписку. Попробуйте позже или сообщите администратору."
        )
        return
    if not is_subscribed:
        await message.answer(
            "Чтобы пользоваться ботом, подпишитесь на каналы спонсоров и нажмите «Проверить подписку».",
            reply_markup=sponsor_keyboard(sponsors),
        )
        return

    await message.answer(WELCOME, reply_markup=main_menu(user.is_premium))


@router.callback_query(F.data == "sponsors:check")
async def check_required_sponsors(callback: types.CallbackQuery):
    try:
        is_subscribed, sponsors = await check_sponsor_membership(
            callback.bot,
            callback.from_user.id,
            force=True,
        )
    except SponsorCheckUnavailable:
        await callback.answer(
            "Не удалось проверить. Бот должен быть администратором каналов.",
            show_alert=True,
        )
        return
    if not is_subscribed:
        await callback.answer("Подписка пока не найдена", show_alert=True)
        await callback.message.edit_text(
            "Подпишитесь на все каналы спонсоров и проверьте ещё раз.",
            reply_markup=sponsor_keyboard(sponsors),
        )
        return

    async with AsyncSessionLocal() as session:
        from app.models.user import User

        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
    await callback.message.edit_text("✅ Подписка подтверждена.")
    await callback.bot.send_message(
        callback.from_user.id,
        WELCOME,
        reply_markup=main_menu(bool(user and user.is_premium)),
    )
    await callback.answer()


@router.callback_query(F.data == "menu")
async def open_menu(callback: types.CallbackQuery, state: FSMContext):
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
    await _clear_feed(callback.message, state, delete_current=True)
    await callback.bot.send_message(
        callback.from_user.id,
        WELCOME,
        reply_markup=main_menu(bool(user and user.is_premium)),
    )
    await callback.answer()


@router.callback_query(F.data == "more")
async def removed_more_callback(callback: types.CallbackQuery):
    await callback.answer("Дополнительный раздел удалён", show_alert=True)


@router.message(F.text.in_({"☰ Ещё", "✨ Ещё", "Ещё"}))
async def removed_more_message(message: types.Message):
    await message.answer("Дополнительный раздел удалён")


async def _profile_text(telegram_id: int) -> str | None:
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select, func
        from app.models.user import User
        from app.models.videocircle import VideoCircle
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            return None
        published = await session.scalar(select(func.count()).select_from(VideoCircle).where(VideoCircle.author_id == user.id))
        views = await session.scalar(select(func.coalesce(func.sum(VideoCircle.views), 0)).where(VideoCircle.author_id == user.id))

    from app.utils.ui import format_number, progress_bar

    premium = "💎 ACTIVE" if user.is_premium else "○ Стандарт"
    xp_needed = user.level * 100
    text = (
        f"<b>👤 ЛИЧНЫЙ ПРОФИЛЬ</b>\n"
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

    return text


@router.callback_query(F.data == "profile")
async def removed_profile_callback(callback: types.CallbackQuery):
    await callback.answer("Профиль доступен в разделе «Мой профиль»", show_alert=True)


@router.message(F.text.in_({"👤 Профиль", "Профиль"}))
async def profile_from_keyboard(message: types.Message, state: FSMContext):
    await _clear_feed(message, state)
    text = await _profile_text(message.from_user.id)
    if text is None:
        await message.answer("Сначала откройте /start")
        return
    await message.answer(text)


async def _claim_daily(telegram_id: int) -> tuple[int, int]:
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            raise LookupError("Сначала откройте /start")
        reward, streak = await daily_reward(session, user)
        await session.commit()
        return reward, streak


def _daily_text(reward: int, streak: int) -> str:
    return (
        f"<b>🎁 ЕЖЕДНЕВНЫЙ БОНУС</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"<b>+{reward}</b> Circles Coin получено\n"
        f"🔥 Серия: <b>{streak} дн.</b>\n\n"
        f"<i>Возвращайтесь завтра — награда станет больше.</i>"
    )


@router.callback_query(F.data == "daily")
async def claim_daily(callback: types.CallbackQuery):
    try:
        reward, streak = await _claim_daily(callback.from_user.id)
    except (ValueError, LookupError) as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.message.edit_text(
        _daily_text(reward, streak),
        reply_markup=back_menu(),
    )
    await callback.answer()


@router.message(F.text.in_({"🎁 Бонусы", "🎁 Бонус", "Бонусы", "Бонус"}))
async def claim_daily_from_keyboard(message: types.Message, state: FSMContext):
    await _clear_feed(message, state)
    try:
        reward, streak = await _claim_daily(message.from_user.id)
    except (ValueError, LookupError) as exc:
        await message.answer(str(exc))
        return
    await message.answer(_daily_text(reward, streak))


async def _clear_feed(
    message: types.Message,
    state: FSMContext,
    *,
    delete_current: bool = False,
) -> None:
    from app.handlers.feed import clear_feed_messages

    await clear_feed_messages(message, state, delete_current=delete_current)


@router.callback_query(F.data == "ads:disable")
async def disable_ads(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        from app.services.retention import disable_advertising_forever
        await disable_advertising_forever(session, user)
        await session.commit()
    await callback.answer("Рекламные задания отключены навсегда", show_alert=True)


@router.callback_query(F.data.startswith("ads:check:"))
async def check_ad_task(callback: types.CallbackQuery):
    code = callback.data.rsplit(":", 1)[1]
    async with AsyncSessionLocal() as session:
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        from app.services.retention import complete_advertising_task
        try:
            task, created = await complete_advertising_task(session, user, code)
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return
    if not created:
        await callback.answer("Награда за это задание уже получена", show_alert=True)
        return
    await callback.answer(f"Начислено {task.reward_amount} CC", show_alert=True)


@router.callback_query(F.data == "referral")
async def referral(callback: types.CallbackQuery):
    bot_username = (await callback.bot.get_me()).username
    link = f"https://t.me/{bot_username}?start=ref_{callback.from_user.id}"
    inviter_reward = configured_reward("REFERRAL_BONUS_CC", 25)
    friend_reward = configured_reward("REFERRAL_WELCOME_BONUS_CC", 10)
    start_bonus = configured_reward("START_BONUS_CC", 100)
    await callback.message.edit_text(
        "<b>🔗 ПРИГЛАСИ ДРУГА</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"<b>Ваш бонус:</b> {inviter_reward} CC за друга\n"
        f"<b>Бонус друга:</b> {start_bonus + friend_reward} CC при входе\n\n"
        "Поделитесь персональной ссылкой:\n"
        f"<code>{link}</code>\n\n"
        "<i>Один раз за каждого нового пользователя.</i>",
        reply_markup=back_menu(),
    )
    await callback.answer()
