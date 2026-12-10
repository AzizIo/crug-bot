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
        ("admin:categories:page:edit:20", categories_admin.category_admin_page, False),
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


def test_category_selection_and_stats_pages_have_bounded_navigation():
    categories = [
        SimpleNamespace(
            id=category_id,
            emoji="",
            name=f"Category {category_id}",
            is_active=True,
        )
        for category_id in range(1, categories_admin.PAGE_SIZE + 1)
    ]

    selection = categories_admin._selection_keyboard(
        categories,
        "delete",
        offset=0,
        total=categories_admin.PAGE_SIZE + 3,
    )
    callbacks = [
        button.callback_data
        for row in selection.inline_keyboard
        for button in row
    ]
    assert f"admin:categories:page:delete:{categories_admin.PAGE_SIZE}" in callbacks
    assert len(selection.inline_keyboard) <= categories_admin.PAGE_SIZE + 2
    assert all(len(value.encode("utf-8")) <= 64 for value in callbacks)

    last_page = categories_admin._page_keyboard(
        "stats",
        offset=categories_admin.PAGE_SIZE,
        total=categories_admin.PAGE_SIZE + 3,
    )
    page_callbacks = [
        button.callback_data
        for row in last_page.inline_keyboard
        for button in row
    ]
    assert "admin:categories:page:stats:0" in page_callbacks
    assert (
        f"admin:categories:page:stats:{categories_admin.PAGE_SIZE * 2}"
        not in page_callbacks
    )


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



def test_category_admin_id_parser_rejects_malformed_and_out_of_range_ids(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42,900000001,²,٢,9223372036854775808,-1")
    assert categories_admin._is_admin(42)
    assert categories_admin._is_admin(900000001)
    assert not categories_admin._is_admin(2)
