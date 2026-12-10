def parse_bounded_int(
    value: str | None,
    *,
    minimum: int = 0,
    maximum: int = 2_147_483_647,
) -> int | None:
    """Parse an ASCII decimal value with a strict, caller-defined range."""
    if (
        not isinstance(value, str)
        or not value
        or not isinstance(minimum, int)
        or isinstance(minimum, bool)
        or not isinstance(maximum, int)
        or isinstance(maximum, bool)
        or maximum < minimum
        or not value.isascii()
        or not value.isdecimal()
        or len(value) > len(str(maximum))
    ):
        return None
    parsed = int(value)
    return parsed if minimum <= parsed <= maximum else None
