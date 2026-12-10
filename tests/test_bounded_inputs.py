import pytest

from app.utils.callbacks import parse_bounded_int


@pytest.mark.parametrize(
    ("value", "minimum", "maximum", "expected"),
    [
        ("0", 0, 2_147_483_647, 0),
        ("2147483647", 0, 2_147_483_647, 2_147_483_647),
        ("2147483648", 0, 2_147_483_647, None),
        ("9223372036854775807", 1, 2**63 - 1, 2**63 - 1),
        ("9223372036854775808", 1, 2**63 - 1, None),
        ("9" * 4096, 1, 2**63 - 1, None),
        ("²", 0, 2_147_483_647, None),
        ("١", 0, 2_147_483_647, None),
        ("-1", 0, 2_147_483_647, None),
        ("", 0, 2_147_483_647, None),
    ],
)
def test_parse_bounded_int(value, minimum, maximum, expected):
    assert parse_bounded_int(value, minimum=minimum, maximum=maximum) == expected
