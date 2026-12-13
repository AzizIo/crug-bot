from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.platform_setting import PlatformSetting

# Current shop packs. Their coin amount and Stars price can both be edited by an admin.
COIN_PACKS: dict[str, int] = {
    "starter": 25,
    "standard": 50,
    "popular": 100,
    "value": 250,
    "mega": 500,
}

# Keep the old product IDs valid for invoices that were created before the shop update.
LEGACY_COIN_PACKS: dict[str, int] = {
    "small": 1_000,
    "medium": 5_500,
    "large": 12_000,
}

DEFAULT_STAR_PRICES: dict[str, int] = {
    "coins:small": 100,
    "coins:medium": 500,
    "coins:large": 1_000,
    "coins:starter": 50,
    "coins:standard": 100,
    "coins:popular": 180,
    "coins:value": 400,
    "coins:mega": 750,
    "premium:month": 500,
    "premium:year": 4_000,
}

STAR_PRICE_LABELS: dict[str, str] = {
    "coins:small": "1 000 CC · старый пакет",
    "coins:medium": "5 500 CC · старый пакет",
    "coins:large": "12 000 CC · старый пакет",
    "coins:starter": "Стартовый пакет",
    "coins:standard": "Пакет 50 CC",
    "coins:popular": "Пакет 100 CC",
    "coins:value": "Выгодный пакет 250 CC",
    "coins:mega": "Максимальный пакет 500 CC",
    "premium:month": "Premium · 1 месяц",
    "premium:year": "Premium · 1 год",
}

MAX_STAR_PRICE = 1_000_000
MAX_COIN_PACK_AMOUNT = MAX_STAR_PRICE // 2
CUSTOM_COINS_STARS_RATE = 2

# Only these subscription terms may be purchased now. The legacy annual
# price remains in DEFAULT_STAR_PRICES solely to validate already-issued invoices.
PURCHASABLE_PREMIUM_PERIODS = ("month",)


def coin_pack_amount_from_token(pack_token: str) -> int | None:
    """Resolve the coin amount from a payment payload product token."""
    parts = pack_token.split(":")
    if len(parts) == 1:
        return COIN_PACKS.get(pack_token, LEGACY_COIN_PACKS.get(pack_token))
    if len(parts) != 2:
        return None

    pack_id, amount_text = parts
    if pack_id != "custom" and pack_id not in COIN_PACKS:
        return None
    if not amount_text.isascii() or not amount_text.isdecimal():
        return None
    amount = int(amount_text)
    if not 1 <= amount <= MAX_COIN_PACK_AMOUNT:
        return None
    return amount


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
    if setting_key not in DEFAULT_STAR_PRICES or setting_key == "premium:year":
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


async def get_coin_pack_amounts(session: AsyncSession) -> dict[str, int]:
    result = dict(COIN_PACKS)
    setting_keys = [f"coins_amount:{pack_id}" for pack_id in COIN_PACKS]
    rows = await session.scalars(
        select(PlatformSetting).where(PlatformSetting.setting_key.in_(setting_keys))
    )
    for setting in rows:
        pack_id = setting.setting_key.removeprefix("coins_amount:")
        if pack_id in result:
            result[pack_id] = setting.setting_value
    return result


async def set_coin_pack_amount(
    session: AsyncSession,
    pack_id: str,
    value: int,
    admin_telegram_id: int,
) -> None:
    if pack_id not in COIN_PACKS:
        raise ValueError("Неизвестный пакет CC")
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 1 <= value <= MAX_COIN_PACK_AMOUNT
    ):
        raise ValueError(
            f"Количество CC должно быть от 1 до {MAX_COIN_PACK_AMOUNT}"
        )

    statement = pg_insert(PlatformSetting).values(
        setting_key=f"coins_amount:{pack_id}",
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
