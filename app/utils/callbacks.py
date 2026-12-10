def parse_bounded_int(
    value: str | None,
    *,
    minimum: int = 0,
    maximum: int = 2_147_483_647,
) -> int | None:
    """Parse an ASCII decimal callback field with an explicit range bound."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 10
        or not value.isascii()
        or not value.isdecimal()
    ):
        return None
    parsed = int(value)
    return parsed if minimum <= parsed <= maximum else None
