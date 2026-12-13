import logging
import os
from html import escape
from urllib.parse import quote

from aiogram import Bot, F, Router, types
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from sqlalchemy import select

from app.db import AsyncSessionLocal
from app.models.profile_support import AdvertisingTask
from app.models.user import User
from app.services.users import configured_reward, get_or_create_user
from app.services.economy import daily_reward, premium_is_active
from app.services.coin_checks import redeem_coin_check
from app.services.sponsors import (
    SponsorCheckUnavailable,
    check_sponsor_membership,
    is_sponsor_member,
    sponsor_keyboard,
)
from app.utils.ui import LOGO, NAME, main_menu
from app.utils.telegram_ids import parse_telegram_id_list

router = Router(name="start")
logger = logging.getLogger(__name__)


def _daily_keyboard(*, ads_disabled: bool = False) -> types.InlineKeyboardMarkup:
    settings_button = types.InlineKeyboardButton(
        text=(
            "✅ Включить рекламные задания"
            if ads_disabled
            else "🚫 Отключить рекламные задания"
        ),
        callback_data="ads:enable" if ads_disabled else "ads:disable",
    )
    return types.InlineKeyboardMarkup(inline_keyboard=[
        [types.InlineKeyboardButton(text="📢 Рекламные задания", callback_data="ads:list")],
        [settings_button],
        [types.InlineKeyboardButton(text="🔔 Настройки уведомлений", callback_data="notifications:settings")],
        [types.InlineKeyboardButton(text="◀️ Назад в ленту", callback_data="feed:new")],
        [types.InlineKeyboardButton(text="⌂ Главное меню", callback_data="menu")],
    ])


def _notification_settings_view(user: User) -> tuple[str, types.InlineKeyboardMarkup]:
    ads_disabled = bool(user.disable_ads)
    new_circles_disabled = bool(user.disable_new_circle_notifications)
    rows = [
        [types.InlineKeyboardButton(
            text="✅ Включить рекламные задания" if ads_disabled else "🚫 Отключить рекламные задания",
            callback_data="ads:enable" if ads_disabled else "ads:disable",
        )],
        [types.InlineKeyboardButton(
            text=(
                "✅ Включить уведомления о новых кружках"
                if new_circles_disabled
                else "🔕 Отключить уведомления о новых кружках"
            ),
            callback_data=(
                "notifications:new_circles:enable"
                if new_circles_disabled
                else "notifications:new_circles:disable"
            ),
        )],
        [types.InlineKeyboardButton(text="⌂ Главное меню", callback_data="menu")],
    ]
    text = (
        "<b>🔔 НАСТРОЙКИ УВЕДОМЛЕНИЙ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "📣 <b>Рекламные задания</b>\n"
        f"Статус: <b>{'отключены' if ads_disabled else 'включены'}</b>\n\n"
        "🎬 <b>Новые кружки</b>\n"
        f"Статус: <b>{'отключены' if new_circles_disabled else 'включены'}</b>\n\n"
        "🔔 <b>Напоминания о возвращении</b>\n"
        "Статус: <b>включены</b>\n"
        "━━━━━━━━━━━━━━━━━━"
    )
    return text, types.InlineKeyboardMarkup(inline_keyboard=rows)


def _welcome_text(is_premium: bool = False) -> str:
    start_bonus = configured_reward("START_BONUS_CC", 3)
    viewing = "безлимит с Premium" if is_premium else "1 CC за кружок"
    return (
        f"<b>{LOGO} {NAME.upper()}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🎬 <b>Кружки</b> · 👥 <b>Авторы</b> · 🎁 <b>Коллекции</b>\n\n"
        "✨ <b>СМОТРИ И ОТКРЫВАЙ НОВОЕ</b>\n"
        f"🎬 Просмотр — {viewing}.\n"
        "💎 Premium — безлимитные просмотры.\n"
        f"🎁 Стартовый бонус: <b>+{start_bonus} CC</b>.\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "Выберите раздел в меню ниже."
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


async def _referral_content(bot: Bot, telegram_id: int) -> tuple[str, types.InlineKeyboardMarkup]:
    bot_username = (await bot.get_me()).username
    if not bot_username:
        raise RuntimeError("Telegram bot username is unavailable")
    link = f"https://t.me/{bot_username}?start=ref_{telegram_id}"
    inviter_reward = configured_reward("REFERRAL_BONUS_CC", 3)
    friend_reward = configured_reward("REFERRAL_WELCOME_BONUS_CC", 2)
    start_bonus = configured_reward("START_BONUS_CC", 3)
    share_url = (
        "https://t.me/share/url?"
        f"url={quote(link, safe='')}"
        f"&text={quote('Присоединяйся к KRUGIO — смотри кружки, открывай авторов и публикуй свои!', safe='')}"
    )
    return (
        "<b>🔗 ПРИГЛАШАЙ ДРУЗЕЙ В KRUGIO</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "🎁 <b>ТВОЯ НАГРАДА</b>\n"
        f"+{inviter_reward} CC после первой одобренной публикации друга.\n\n"
        "🎉 <b>НАГРАДА ДРУГА</b>\n"
        f"+{start_bonus + friend_reward} CC сразу после регистрации.\n\n"
        "📎 <b>ТВОЯ ПЕРСОНАЛЬНАЯ ССЫЛКА</b>\n"
        f"<code>{link}</code>",
        types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(text="📤 Поделиться ссылкой", url=share_url)],
            [types.InlineKeyboardButton(text="◀️ Назад в меню", callback_data="menu")],
        ]),
    )


async def _notify_admins_new_user(bot: Bot, telegram_user) -> None:
    """Notify configured admins once, only after a new user is committed."""
    admin_ids = parse_telegram_id_list(os.getenv("ADMIN_IDS", ""))
    if not admin_ids:
        return

    display_name = escape((telegram_user.full_name or "").strip() or "Не указано")
    username = (
        f"@{escape(telegram_user.username)}"
        if telegram_user.username
        else "не указан"
    )
    notification = (
        "🆕 <b>Новый пользователь запустил KRUGIO</b>\n\n"
        f"👤 Имя: <a href=\"tg://user?id={telegram_user.id}\">{display_name}</a>\n"
        f"🔗 Username: <b>{username}</b>\n"
        f"🆔 Telegram ID: <code>{telegram_user.id}</code>"
    )
    for admin_id in sorted(admin_ids):
        try:
            await bot.send_message(admin_id, notification, parse_mode="HTML")
        except TelegramAPIError:
            logger.warning(
                "Could not notify admin %s about new Telegram user %s",
                admin_id,
                telegram_user.id,
                exc_info=True,
            )


@router.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await _clear_feed(message, state)
    parts = message.text.split(maxsplit=1) if message.text else []
    payload = parts[1] if len(parts) > 1 else None
    referrer_id = _parse_referrer_id(payload)
    coin_check_code = payload.removeprefix("check_") if payload and payload.startswith("check_") else None
    if hasattr(state, "update_data"):
        await state.update_data(pending_coin_check=coin_check_code)

    async with AsyncSessionLocal() as session:
        user, is_new_user = await get_or_create_user(
            session,
            message.from_user,
            referrer_id,
            return_created=True,
        )
        inviter_telegram_id = None
        if is_new_user and user.referrer_id:
            inviter_telegram_id = await session.scalar(
                select(User.telegram_id).where(User.id == user.referrer_id)
            )
        premium_active = premium_is_active(user)
        await session.commit()

    if is_new_user:
        await _notify_admins_new_user(message.bot, message.from_user)

    if inviter_telegram_id:
        friend_bonus = configured_reward("START_BONUS_CC", 3) + configured_reward(
            "REFERRAL_WELCOME_BONUS_CC",
            2,
        )
        inviter_bonus = configured_reward("REFERRAL_BONUS_CC", 3)
        if inviter_bonus:
            notification = (
                "🎉 Друг зарегистрировался по вашей ссылке.\n"
                f"Ему начислено {friend_bonus} CC. Ваши {inviter_bonus} CC — после первой одобренной публикации."
            )
        else:
            notification = (
                f"🎉 Друг зарегистрировался по вашей ссылке и получил {friend_bonus} CC."
            )
        try:
            await message.bot.send_message(inviter_telegram_id, notification)
        except TelegramAPIError:
            logger.warning(
                "Could not notify inviter %s about referral registration",
                inviter_telegram_id,
                exc_info=True,
            )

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
            "<b>🔒 ПОДПИСКА НА СПОНСОРОВ</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Чтобы пользоваться ботом, подпишитесь на каналы спонсоров.\n\n"
            "✅ После подписки нажмите «Проверить подписку».",
            reply_markup=sponsor_keyboard(sponsors),
        )
        return

    if coin_check_code:
        result_text = await _redeem_coin_check(message.bot, message.from_user.id, coin_check_code, state)
        if result_text:
            await message.answer(result_text)

    await message.answer(_welcome_text(premium_active), reply_markup=main_menu(premium_active))




async def _redeem_coin_check(bot: Bot, telegram_id: int, code: str, state: FSMContext) -> str | None:
    await state.update_data(pending_coin_check=None)
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            return "Не удалось найти ваш профиль. Отправьте /start ещё раз."
        try:
            amount = await redeem_coin_check(session, user, code)
        except ValueError as exc:
            await session.rollback()
            return f"🎟 {exc}"
        await session.commit()
    return (
        "<b>🎉 ЧЕК АКТИВИРОВАН!</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"💰 Вам начислено: <b>+{amount} CC</b>\n"
        "⏳ Монеты действуют 2 часа. После этого неиспользованный остаток сгорит."
    )


@router.callback_query(F.data.startswith("sponsor:reward:check:"))
async def check_sponsor_subscription_reward(callback: types.CallbackQuery):
    raw_id = (callback.data or "").rsplit(":", 1)[-1]
    if not raw_id.isascii() or not raw_id.isdecimal():
        await callback.answer("Некорректный спонсор", show_alert=True)
        return
    sponsor_id = int(raw_id)
    if not 0 < sponsor_id <= 2_147_483_647:
        await callback.answer("Некорректный спонсор", show_alert=True)
        return

    async with AsyncSessionLocal() as session:
        from app.models.sponsor import SponsorChannel
        sponsor = await session.scalar(
            select(SponsorChannel).where(SponsorChannel.id == sponsor_id)
        )
        if sponsor is None:
            await callback.answer("Канал спонсора больше недоступен", show_alert=True)
            return
        chat_id = sponsor.chat_id

    try:
        member = await callback.bot.get_chat_member(
            chat_id=chat_id,
            user_id=callback.from_user.id,
        )
    except TelegramAPIError:
        await callback.answer(
            "Не удалось проверить подписку. Попробуйте позже.",
            show_alert=True,
        )
        return

    if not is_sponsor_member(member):
        await callback.answer(
            "Подписка пока не найдена. Подпишитесь на канал и проверьте снова.",
            show_alert=True,
        )
        return

    async with AsyncSessionLocal() as session:
        from app.services.sponsor_notifications import award_sponsor_subscription_reward
        try:
            created = await award_sponsor_subscription_reward(
                session,
                telegram_id=callback.from_user.id,
                sponsor_channel_id=sponsor_id,
            )
            await session.commit()
        except ValueError as exc:
            await session.rollback()
            await callback.answer(str(exc), show_alert=True)
            return

    if created:
        await callback.answer("Начислено +1 CC за подписку!", show_alert=True)
    else:
        await callback.answer("Награда за этот канал уже получена", show_alert=True)


@router.callback_query(F.data == "sponsors:check")
async def check_required_sponsors(callback: types.CallbackQuery, state: FSMContext):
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
            "<b>🔒 ПОДПИСКА ЕЩЁ НЕ ПОДТВЕРЖДЕНА</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "Подпишитесь на все каналы спонсоров и проверьте ещё раз.",
            reply_markup=sponsor_keyboard(sponsors),
        )
        return

    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        premium_active = premium_is_active(user) if user else False
        await session.commit()
    await callback.message.edit_text("✅ Подписка подтверждена.")
    pending = (await state.get_data()).get("pending_coin_check")
    if pending:
        result_text = await _redeem_coin_check(callback.bot, callback.from_user.id, pending, state)
        if result_text:
            await callback.bot.send_message(callback.from_user.id, result_text)
    await callback.bot.send_message(
        callback.from_user.id,
        _welcome_text(premium_active),
        reply_markup=main_menu(premium_active),
    )
    await callback.answer()


@router.callback_query(F.data == "menu")
async def open_menu(callback: types.CallbackQuery, state: FSMContext):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        premium_active = premium_is_active(user) if user else False
        await session.commit()
    await _clear_feed(callback.message, state, delete_current=True)
    await callback.bot.send_message(
        callback.from_user.id,
        _welcome_text(premium_active),
        reply_markup=main_menu(premium_active),
    )
    await callback.answer()


@router.callback_query(F.data == "more")
async def removed_more_callback(callback: types.CallbackQuery):
    await callback.answer("Дополнительный раздел удалён", show_alert=True)


@router.message(F.text.in_({"☰ Ещё", "✨ Ещё", "Ещё"}))
async def removed_more_message(message: types.Message):
    await message.answer("Дополнительный раздел удалён")


async def _claim_daily(telegram_id: int) -> tuple[int, int, bool]:
    async with AsyncSessionLocal() as session:
        from sqlalchemy import select
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not user:
            raise LookupError("Сначала откройте /start")
        reward, streak = await daily_reward(session, user)
        ads_disabled = user.disable_ads
        await session.commit()
        return reward, streak, ads_disabled


def _daily_text(reward: int, streak: int, *, ads_disabled: bool = False) -> str:
    return (
        "<b>🎁 ЕЖЕДНЕВНЫЙ БОНУС</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"✨ <b>+{reward} CC</b> уже начислено\n\n"
        "🔥 <b>Ваша серия входов</b>\n"
        f"{streak} дн. подряд\n\n"
        "📣 <b>Рекламные задания</b>\n"
        f"{'отключены' if ads_disabled else 'включены'}"
    )


@router.callback_query(F.data == "notifications:settings")
async def show_notification_settings(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        text, keyboard = _notification_settings_view(user)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


@router.message(F.text.func(lambda value: isinstance(value, str) and value.strip() == "🔔 Уведомления"))
async def show_notification_settings_message(message: types.Message):
    # This is a standalone menu action; do not make it depend on deleting old feed messages.
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == message.from_user.id)
        )
        if not user:
            await message.answer("Сначала откройте /start")
            return
        text, keyboard = _notification_settings_view(user)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("notifications:new_circles:"))
async def set_new_circle_notifications(callback: types.CallbackQuery):
    action = (callback.data or "").rsplit(":", 1)[-1]
    if action not in {"enable", "disable"}:
        await callback.answer("Неизвестная настройка", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User)
            .where(User.telegram_id == callback.from_user.id)
            .with_for_update()
        )
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        user.disable_new_circle_notifications = action == "disable"
        text, keyboard = _notification_settings_view(user)
        await session.commit()
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer(
        "Уведомления о новых кружках включены"
        if action == "enable"
        else "Уведомления о новых кружках отключены"
    )


@router.callback_query(F.data.startswith("notifications:reactivation:"))
async def set_reactivation_notifications(callback: types.CallbackQuery):
    action = (callback.data or "").rsplit(":", 1)[-1]
    if action == "disable":
        await callback.answer("Напоминания всегда включены.", show_alert=True)
        return
    if action != "enable":
        await callback.answer("Неизвестная настройка", show_alert=True)
        return
    async with AsyncSessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.telegram_id == callback.from_user.id)
        )
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        user.disable_reactivation = False
        text, keyboard = _notification_settings_view(user)
        await session.commit()
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer("Напоминания всегда включены")


@router.callback_query(F.data == "daily")
async def claim_daily(callback: types.CallbackQuery):
    try:
        reward, streak, ads_disabled = await _claim_daily(callback.from_user.id)
    except (ValueError, LookupError) as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.message.edit_text(
        _daily_text(reward, streak, ads_disabled=ads_disabled),
        reply_markup=_daily_keyboard(ads_disabled=ads_disabled),
    )
    await callback.answer()


@router.message(F.text.in_({"🎁 Бонусы", "🎁 Бонус", "Бонусы", "Бонус"}))
async def claim_daily_from_keyboard(message: types.Message, state: FSMContext):
    await _clear_feed(message, state)
    try:
        reward, streak, ads_disabled = await _claim_daily(message.from_user.id)
    except (ValueError, LookupError) as exc:
        await message.answer(str(exc))
        return
    await message.answer(
        _daily_text(reward, streak, ads_disabled=ads_disabled),
        reply_markup=_daily_keyboard(ads_disabled=ads_disabled),
    )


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
    await callback.message.edit_text(
        "<b>🚫 Отключить рекламные задания?</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Награды за задания перестанут быть доступны.\n"
        "💡 Настройку можно включить обратно в любой момент.",
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
            [types.InlineKeyboardButton(
                text="🚫 Да, отключить",
                callback_data="ads:disable:confirm",
            )],
            [types.InlineKeyboardButton(text="↩️ Отмена", callback_data="daily")],
        ]),
    )
    await callback.answer()


@router.callback_query(F.data == "ads:disable:confirm")
async def confirm_disable_ads(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        from app.services.retention import set_advertising_enabled
        await set_advertising_enabled(session, user, False)
        await session.commit()
    await callback.message.edit_text(
        "🚫 <b>Рекламные задания отключены</b>\n"
        "Их можно снова включить в любой момент.",
        reply_markup=_daily_keyboard(ads_disabled=True),
    )
    await callback.answer("Настройка сохранена")


@router.callback_query(F.data == "ads:enable")
async def enable_ads(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        from app.services.retention import set_advertising_enabled
        await set_advertising_enabled(session, user, True)
        await session.commit()
    await callback.message.edit_text(
        "🎉 <b>Рекламные задания включены</b>\n"
        "Теперь можно получать CC за доступные задания.",
        reply_markup=_daily_keyboard(),
    )
    await callback.answer("Настройка сохранена")


@router.callback_query(F.data == "ads:list")
async def list_ad_tasks(callback: types.CallbackQuery):
    async with AsyncSessionLocal() as session:
        from app.models.user import User

        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        if user.disable_ads:
            await callback.message.edit_text(
                "<b>📣 Рекламные задания отключены</b>\n"
                "Включите их, чтобы получать CC за доступные задания.",
                reply_markup=types.InlineKeyboardMarkup(inline_keyboard=[
                    [types.InlineKeyboardButton(
                        text="✅ Включить задания",
                        callback_data="ads:enable",
                    )],
                    [types.InlineKeyboardButton(text="◀️ Назад", callback_data="daily")],
                ]),
            )
            await callback.answer()
            return
        tasks = list((await session.scalars(
            select(AdvertisingTask)
            .where(
                AdvertisingTask.is_active.is_(True),
                AdvertisingTask.channel_id.is_not(None),
                AdvertisingTask.reward_kind == "cc",
                AdvertisingTask.reward_amount > 0,
            )
            .order_by(AdvertisingTask.id.asc())
        )).all())

    rows = []
    for task in tasks:
        rows.append([types.InlineKeyboardButton(
            text=f"📢 {task.title[:50]} · {task.reward_amount} CC",
            url=task.url,
        )])
        rows.append([types.InlineKeyboardButton(
            text=f"✅ Проверить · {task.title[:40]}",
            callback_data=f"ads:checkid:{task.id}",
        )])
    rows.extend([
        [types.InlineKeyboardButton(text="🚫 Отключить задания", callback_data="ads:disable")],
        [types.InlineKeyboardButton(text="◀️ Назад", callback_data="daily")],
    ])
    await callback.message.edit_text(
        "<b>📢 РЕКЛАМНЫЕ ЗАДАНИЯ</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        + (
            "1. Выберите задание.\n"
            "2. Подпишитесь на указанный канал.\n"
            "3. Нажмите «Проверить» и получите награду. "
            if tasks
            else "⏳ Сейчас активных заданий нет. Загляните позже."
        ),
        reply_markup=types.InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("ads:check:"))
async def check_ad_task(callback: types.CallbackQuery):
    code = callback.data.rsplit(":", 1)[1]
    await _check_ad_task(callback, code=code)


@router.callback_query(F.data.startswith("ads:checkid:"))
async def check_ad_task_by_id(callback: types.CallbackQuery):
    raw_id = callback.data.rsplit(":", 1)[1]
    if not raw_id.isascii() or not raw_id.isdecimal():
        await callback.answer("Некорректное задание", show_alert=True)
        return
    task_id = int(raw_id)
    if not 0 < task_id <= 2_147_483_647:
        await callback.answer("Некорректное задание", show_alert=True)
        return
    await _check_ad_task(callback, task_id=task_id)


async def _check_ad_task(
    callback: types.CallbackQuery,
    *,
    code: str | None = None,
    task_id: int | None = None,
) -> None:
    task_filter = (
        AdvertisingTask.id == task_id
        if task_id is not None
        else AdvertisingTask.code == code
    )
    async with AsyncSessionLocal() as session:
        from app.models.user import User

        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        task = await session.scalar(select(AdvertisingTask).where(
            task_filter,
            AdvertisingTask.is_active.is_(True),
        ))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        if user.disable_ads:
            await callback.answer("Рекламные задания отключены", show_alert=True)
            return
        if not task or not task.channel_id:
            await callback.answer("Задание недоступно для проверки", show_alert=True)
            return
        channel_id = task.channel_id
        task_code = task.code

    try:
        member = await callback.bot.get_chat_member(
            chat_id=channel_id,
            user_id=callback.from_user.id,
        )
    except TelegramAPIError:
        await callback.answer(
            "Не удалось проверить подписку. Попробуйте позже.",
            show_alert=True,
        )
        return
    subscribed = member.status in {
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.CREATOR,
    } or bool(getattr(member, "is_member", False))
    if not subscribed:
        await callback.answer("Сначала подпишитесь на канал задания", show_alert=True)
        return

    async with AsyncSessionLocal() as session:
        from app.models.user import User
        user = await session.scalar(select(User).where(User.telegram_id == callback.from_user.id))
        if not user:
            await callback.answer("Сначала откройте /start", show_alert=True)
            return
        from app.services.retention import complete_advertising_task
        try:
            task, created = await complete_advertising_task(
                session,
                user,
                task_code,
                membership_verified=True,
            )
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
    text, keyboard = await _referral_content(callback.bot, callback.from_user.id)
    await callback.message.edit_text(text, reply_markup=keyboard)
    await callback.answer()


@router.message(F.text.in_({"🔗 Пригласить друга", "Пригласить друга"}))
async def referral_from_menu(message: types.Message, state: FSMContext):
    await _clear_feed(message, state, delete_current=False)
    text, keyboard = await _referral_content(message.bot, message.from_user.id)
    await message.answer(text, reply_markup=keyboard)
