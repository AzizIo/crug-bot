from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.platform_setting import PlatformSetting

COIN_PACKS: dict[str, int] = {
    "small": 1_000,
    "medium": 5_500,
    "large": 12_000,
}

DEFAULT_STAR_PRICES: dict[str, int] = {
    "coins:small": 100,
    "coins:medium": 500,
    "coins:large": 1_000,
    "premium:month": 500,
    "premium:year": 4_000,
}

STAR_PRICE_LABELS: dict[str, str] = {
    "coins:small": "1 000 CC",
    "coins:medium": "5 500 CC",
    "coins:large": "12 000 CC",
    "premium:month": "Premium · 1 месяц",
    "premium:year": "Premium · 1 год",
}

MAX_STAR_PRICE = 1_000_000


async def get_star_prices(session: AsyncSession) -> dict[str, int]:
    result = dict(DEFAULT_STAR_PRICES)
    rows = await session.scalars(
        select(PlatformSetting).where(
            PlatformSetting.setting_key.in_(DEFAULT_STAR_PRICES)
        )
    )
    for setting in rows:
        result[setting.setting_key] = setting.setting_value
    return result


async def set_star_price(
    session: AsyncSession,
    setting_key: str,
    value: int,
    admin_telegram_id: int,
) -> None:
    if setting_key not in DEFAULT_STAR_PRICES:
        raise ValueError("Неизвестный товар")
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 1 <= value <= MAX_STAR_PRICE
    ):
        raise ValueError(f"Цена должна быть от 1 до {MAX_STAR_PRICE} Stars")

    statement = pg_insert(PlatformSetting).values(
        setting_key=setting_key,
        setting_value=value,
        updated_by_telegram_id=admin_telegram_id,
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[PlatformSetting.setting_key],
            set_={
                "setting_value": value,
                "updated_by_telegram_id": admin_telegram_id,
                "updated_at": func.now(),
            },
        )
    )
