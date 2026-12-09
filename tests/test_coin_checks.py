import pytest

from app.handlers.coin_checks import _parse_positive_int


@pytest.mark.parametrize(
    ("value", "maximum", "expected"),
    [
        ("5", 1_000_000, 5),
        (" 500 ", 1_000_000, 500),
        ("1", 1, 1),
        ("0", 1_000_000, None),
        ("-1", 1_000_000, None),
        ("1.5", 1_000_000, None),
        ("５", 1_000_000, None),
        ("1000001", 1_000_000, None),
        ("", 1_000_000, None),
        (None, 1_000_000, None),
    ],
)
def test_parse_coin_check_positive_integer(value, maximum, expected):
    assert _parse_positive_int(value, maximum) == expected
