import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.handlers import categories_admin


class FakeState:
    def __init__(self):
        self.clear = AsyncMock()
        self.set_state = AsyncMock()
        self.update_data = AsyncMock()


def _callback(data, telegram_id):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=telegram_id),
        message=SimpleNamespace(
            edit_text=AsyncMock(),
            answer=AsyncMock(),
        ),
        answer=AsyncMock(),
    )


def test_category_admin_menu_exposes_requested_operations():
    callbacks = {
        button.callback_data
        for row in categories_admin._main_keyboard().inline_keyboard
        for button in row
    }

    assert callbacks == {
        "admin:categories:create",
        "admin:categories:list",
        "admin:categories:edit",
        "admin:categories:order",
        "admin:categories:toggle",
        "admin:categories:delete",
        "admin:categories:stats",
        "admin:main",
    }


def test_category_admin_callbacks_reject_non_admin_before_database_access(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")

    def fail_if_database_is_opened():
        raise AssertionError("database must not be accessed")

    monkeypatch.setattr(categories_admin, "AsyncSessionLocal", fail_if_database_is_opened)

    for data, handler, needs_state in (
        ("admin:categories", categories_admin.category_admin_callback, True),
        ("admin:categories:delete:10", categories_admin.category_admin_select, True),
        ("admin:categories:edit-name:10", categories_admin.begin_category_edit, True),
        ("admin:categories:delete-confirm:10", categories_admin.confirm_category_delete, False),
    ):
        callback = _callback(data, 77)
        if needs_state:
            asyncio.run(handler(callback, FakeState()))
        else:
            asyncio.run(handler(callback))
        callback.answer.assert_awaited_once_with("Нет доступа", show_alert=True)


def test_category_creation_messages_recheck_admin_permission(monkeypatch):
    from app.handlers.categories_admin import receive_category_name

    monkeypatch.setenv("ADMIN_IDS", "42")
    state = FakeState()
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=77),
        text="Unauthorized category",
        answer=AsyncMock(),
    )

    asyncio.run(receive_category_name(message, state))

    state.clear.assert_awaited_once()
    message.answer.assert_awaited_once_with("⛔ Доступ запрещён.")
