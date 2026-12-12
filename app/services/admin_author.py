import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.platform_text_setting import PlatformTextSetting


ADMIN_CIRCLE_AUTHOR_SETTING_KEY = "admin_circle_author_username"
TELEGRAM_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{5,32}$")


def normalize_admin_circle_author_username(value: str | None) -> str | None:
    """Normalize an optional Telegram username and reject links or malformed values."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Отправьте Telegram username текстом.")
    username = value.strip()
    if not username:
        return None
    if username.startswith("@"):
        username = username[1:]
    if not TELEGRAM_USERNAME_RE.fullmatch(username):
        raise ValueError(
            "Введите корректный Telegram username: 5–32 символа, "
            "латинские буквы, цифры и подчёркивание. Например: @creator_name."
        )
    return username


async def get_admin_circle_author_username(session: AsyncSession) -> str | None:
    setting = await session.scalar(
        select(PlatformTextSetting).where(
            PlatformTextSetting.setting_key == ADMIN_CIRCLE_AUTHOR_SETTING_KEY
        )
    )
    if setting is None:
        return None
    setting_value = getattr(setting, "setting_value", None)
    if not isinstance(setting_value, str):
        return None
    try:
        return normalize_admin_circle_author_username(setting_value)
    except ValueError:
        # A corrupt legacy value must never be exposed as a Telegram link.
        return None


async def set_admin_circle_author_username(
    session: AsyncSession,
    username: str,
    admin_telegram_id: int,
) -> str:
    normalized = normalize_admin_circle_author_username(username)
    if normalized is None:
        raise ValueError("Username автора админских кружков нельзя удалить: контакт должен оставаться доступен.")
    setting = await session.scalar(
        select(PlatformTextSetting)
        .where(PlatformTextSetting.setting_key == ADMIN_CIRCLE_AUTHOR_SETTING_KEY)
        .with_for_update()
    )
    if setting is None:
        setting = PlatformTextSetting(
            setting_key=ADMIN_CIRCLE_AUTHOR_SETTING_KEY,
            setting_value=normalized,
            updated_by_telegram_id=admin_telegram_id,
        )
        session.add(setting)
    else:
        setting.setting_value = normalized
        setting.updated_by_telegram_id = admin_telegram_id
    return normalized
