TELEGRAM_ID_MAX = 9_223_372_036_854_775_807


def parse_telegram_id_list(raw: str | None) -> set[int]:
    """Parse comma-separated positive Telegram IDs without accepting malformed Unicode digits."""
    if not isinstance(raw, str) or not raw:
        return set()

    result: set[int] = set()
    for item in raw.split(','):
        value = item.strip()
        if (
            not value
            or len(value) > 19
            or not value.isascii()
            or not value.isdecimal()
        ):
            continue
        telegram_id = int(value)
        if 0 < telegram_id <= TELEGRAM_ID_MAX:
            result.add(telegram_id)
    return result
