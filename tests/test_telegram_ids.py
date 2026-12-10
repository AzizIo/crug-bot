import pytest

from app.utils.telegram_ids import parse_telegram_id_list


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, set()),
        ("", set()),
        ("42, 900000001", {42, 900000001}),
        ("42,²,900000001", {42, 900000001}),
        ("42,٢,900000001", {42, 900000001}),
        ("9223372036854775807", {9_223_372_036_854_775_807}),
        ("9223372036854775808", set()),
        ("0,-1,,  ", set()),
        ("9" * 20, set()),
    ],
)
def test_parse_telegram_id_list(raw, expected):
    assert parse_telegram_id_list(raw) == expected



def test_admin_notification_recipients_use_safe_id_parser(monkeypatch):
    from app.services.admin_notifications import configured_admin_ids

    monkeypatch.setenv("ADMIN_IDS", "42,²,900000001,9223372036854775808")
    assert configured_admin_ids() == (42, 900000001)
