from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.dialects import postgresql

from app.services import reactivation


def _clear_reactivation_env(monkeypatch):
    for key in (
        "REACTIVATION_ENABLED",
        "REACTIVATION_INACTIVE_HOURS",
        "REACTIVATION_REPEAT_MIN_SECONDS",
        "REACTIVATION_REPEAT_MAX_SECONDS",
        "REACTIVATION_CHECK_INTERVAL_SECONDS",
        "REACTIVATION_BATCH_SIZE",
    ):
        monkeypatch.delenv(key, raising=False)


def test_reactivation_defaults_to_random_thirty_minutes_to_five_hours(monkeypatch):
    _clear_reactivation_env(monkeypatch)

    config = reactivation.get_reactivation_config()

    assert config.min_repeat_seconds == 30 * 60
    assert config.max_repeat_seconds == 5 * 60 * 60
    assert config.interval_seconds == 60


@pytest.mark.parametrize("seconds", [1800, 1801, 9000, 17999, 18000])
def test_next_reactivation_timestamp_stays_within_requested_window(monkeypatch, seconds):
    _clear_reactivation_env(monkeypatch)
    config = reactivation.get_reactivation_config()
    now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

    scheduled = reactivation.next_reactivation_at(
        now,
        config,
        random_seconds=seconds,
    )

    assert scheduled == now + timedelta(seconds=seconds)


@pytest.mark.parametrize("seconds", [1799, 18001, -1, 0])
def test_next_reactivation_rejects_out_of_range_delay(monkeypatch, seconds):
    _clear_reactivation_env(monkeypatch)
    config = reactivation.get_reactivation_config()
    now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

    with pytest.raises(ValueError, match="outside the configured range"):
        reactivation.next_reactivation_at(now, config, random_seconds=seconds)


def test_random_reactivation_delay_is_selected_for_each_successful_send(monkeypatch):
    _clear_reactivation_env(monkeypatch)
    config = reactivation.get_reactivation_config()
    values = iter([1800, 18000])
    monkeypatch.setattr(
        reactivation.random,
        "randint",
        lambda minimum, maximum: next(values),
    )
    now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

    first = reactivation.next_reactivation_at(now, config)
    second = reactivation.next_reactivation_at(now, config)

    assert first == now + timedelta(minutes=30)
    assert second == now + timedelta(hours=5)


def test_reactivation_eligibility_respects_opt_out_and_persisted_next_time(monkeypatch):
    _clear_reactivation_env(monkeypatch)
    config = reactivation.get_reactivation_config()
    now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

    statement = reactivation.reactivation_eligibility_filter(now, config)
    sql = str(statement.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    ))

    assert "users.is_blocked IS false" in sql
    assert "users.disable_reactivation IS false" in sql
    assert "users.next_reactivation_at IS NULL" in sql
    assert "users.next_reactivation_at <=" in sql
    assert "users.last_activity_at <=" in sql


def test_legacy_hourly_polling_setting_cannot_delay_random_reminders(monkeypatch):
    _clear_reactivation_env(monkeypatch)
    monkeypatch.setenv("REACTIVATION_CHECK_INTERVAL_SECONDS", "3600")

    config = reactivation.get_reactivation_config()

    assert config.interval_seconds == 60


def test_reactivation_minimum_cannot_exceed_maximum(monkeypatch):
    _clear_reactivation_env(monkeypatch)
    monkeypatch.setenv("REACTIVATION_REPEAT_MIN_SECONDS", "14400")
    monkeypatch.setenv("REACTIVATION_REPEAT_MAX_SECONDS", "3600")

    with pytest.raises(ValueError, match="cannot exceed"):
        reactivation.get_reactivation_config()
