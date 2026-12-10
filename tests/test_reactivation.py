from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.handlers.start import _notification_settings_view
from app.models.user import User
from app.services import reactivation


def _callback_values(markup):
    return [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]


def test_reactivation_notification_setting_can_be_disabled_and_reenabled():
    user = User(id=1, telegram_id=123, disable_reactivation=False)

    text, markup = _notification_settings_view(user)

    assert "Напоминания о возвращении: <b>включены</b>" in text
    assert "notifications:reactivation:disable" in _callback_values(markup)

    user.disable_reactivation = True
    text, markup = _notification_settings_view(user)

    assert "Напоминания о возвращении: <b>отключены</b>" in text
    assert "notifications:reactivation:enable" in _callback_values(markup)


def test_reactivation_message_has_direct_opt_out_button():
    callbacks = _callback_values(reactivation.reactivation_keyboard())

    assert "notifications:reactivation:disable" in callbacks


@pytest.mark.asyncio
async def test_scheduler_checks_reactivation_preference_before_claim_and_send(monkeypatch):
    candidate = SimpleNamespace(id=7, reactivation_claimed_at=None)
    selected_user = SimpleNamespace(id=7, telegram_id=7007)
    captured_sql = []

    class Rows:
        def all(self):
            return [candidate]

    class FakeSession:
        def __init__(self, stage):
            self.stage = stage

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalars(self, statement):
            captured_sql.append(
                str(statement.compile(dialect=postgresql.dialect()))
            )
            return Rows()

        async def scalar(self, statement):
            captured_sql.append(
                str(statement.compile(dialect=postgresql.dialect()))
            )
            return selected_user

        async def execute(self, _statement):
            return SimpleNamespace(rowcount=1)

        async def commit(self):
            return None

    sessions = [
        FakeSession("claim"),
        FakeSession("recheck"),
        FakeSession("finish"),
    ]
    monkeypatch.setattr(reactivation, "AsyncSessionLocal", lambda: sessions.pop(0))
    monkeypatch.setattr(
        reactivation,
        "get_reactivation_config",
        lambda: reactivation.ReactivationConfig(
            enabled=True,
            inactive_hours=24,
            repeat_hours=24,
            interval_seconds=3600,
            batch_size=100,
        ),
    )
    bot = SimpleNamespace(send_message=AsyncMock())
    now = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)

    stats = await reactivation.send_due_reactivation_notifications(
        bot,
        now=now,
    )

    assert stats == {"claimed": 1, "delivered": 1, "blocked": 0, "failed": 0}
    assert bot.send_message.await_count == 1
    assert "users.disable_reactivation IS false" in captured_sql[0]
    assert "users.disable_reactivation IS false" in captured_sql[1]
