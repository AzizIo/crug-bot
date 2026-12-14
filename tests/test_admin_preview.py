import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendVideoNote
from sqlalchemy.dialects import postgresql

from app.handlers import admin
from app.handlers import admin_preview as preview
from app.models.admin_action_log import AdminActionLog
from app.models.user import User
from app.models.videocircle import VideoCircle


class FakeState:
    def __init__(self, data=None, state=None):
        self.data = data or {}
        self.current_state = state

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, data=None, **kwargs):
        self.data.update(data or {})
        self.data.update(kwargs)

    async def set_data(self, data):
        self.data = dict(data)

    async def set_state(self, state):
        self.current_state = state

    async def get_state(self):
        return self.current_state

    async def clear(self):
        self.data = {}
        self.current_state = None


class PreviewDatabase:
    def __init__(self, circle, author=None):
        self.circle = circle
        self.author = author or SimpleNamespace(
            id=circle.author_id,
            telegram_id=55,
            referrer_id=None,
            balance=0,
        )
        self.lock = asyncio.Lock()
        self.logs = []


class FakeScalarResult(list):
    def all(self):
        return list(self)


class PreviewSession:
    def __init__(self, database):
        self.database = database
        self.locked = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        if self.locked:
            self.database.lock.release()

    async def scalar(self, statement):
        description = statement.column_descriptions[0]
        entity = description.get("entity")
        name = description.get("name")
        if entity is VideoCircle:
            if name == "id":
                return self.database.circle.id
            if name == "author_id":
                return self.database.circle.author_id
            if statement._for_update_arg is not None:
                await self.database.lock.acquire()
                self.locked = True
            return self.database.circle
        if entity is User:
            return self.database.author
        return 0

    async def execute(self, _statement):
        return SimpleNamespace(rowcount=0)

    def add(self, entry):
        self.database.logs.append(entry)

    async def commit(self):
        if self.locked:
            self.database.lock.release()
            self.locked = False

    async def scalars(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        rows = [self.database.author] if entity is User else [self.database.circle]
        return FakeScalarResult(rows)

    async def flush(self):
        return None


def _circle(*, circle_id=17, status="pending", moderated=False, file_id="stored-file"):
    circle = VideoCircle(
        id=circle_id,
        author_id=5,
        file_id=file_id,
        title="title",
        description="description",
        category_id=None,
        category_record=None,
        status=status,
        is_moderated=moderated,
        views=4,
        likes=3,
        dislikes=1,
        earnings=20,
        created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    circle.author = None
    return circle


def _callback(data, *, telegram_id=42, message_id=100, chat_id=900):
    message = SimpleNamespace(
        message_id=message_id,
        chat=SimpleNamespace(id=chat_id),
        edit_text=AsyncMock(),
    )
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=telegram_id),
        message=message,
        bot=SimpleNamespace(
            send_video_note=AsyncMock(return_value=SimpleNamespace(message_id=501)),
            send_video=AsyncMock(return_value=SimpleNamespace(message_id=502)),
            delete_message=AsyncMock(),
            send_message=AsyncMock(),
        ),
        answer=AsyncMock(),
    )


def _install_database(monkeypatch, database):
    monkeypatch.setattr(
        preview,
        "AsyncSessionLocal",
        lambda: PreviewSession(database),
    )


@pytest.mark.asyncio
async def test_preview_callbacks_reject_non_admin_without_database_access(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    monkeypatch.setattr(
        preview,
        "AsyncSessionLocal",
        lambda: pytest.fail("Unauthorized callback must not open a session"),
    )
    callback = _callback("admin:preview:list:all:0", telegram_id=77)

    assert await preview.handle_preview_callback(callback, FakeState())

    callback.answer.assert_awaited_once_with("Нет доступа", show_alert=True)


@pytest.mark.asyncio
async def test_preview_callbacks_reject_malformed_numeric_fields_without_database_access(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42,²,9223372036854775808")
    monkeypatch.setattr(
        preview,
        "AsyncSessionLocal",
        lambda: pytest.fail("Malformed preview callback must not open a session"),
    )

    for data in (
        "admin:preview:list:all:²",
        "admin:preview:list:all:2147483648",
        "admin:preview:list:unknown-filter:0",
        "admin:preview:item:all:²:0",
        "admin:preview:author:99999999999:all:0:0",
    ):
        callback = _callback(data)
        assert await preview.handle_preview_callback(callback, FakeState())
        callback.answer.assert_awaited_once_with(
            "Некорректная страница или фильтр" if ":list:" in data else (
                "Некорректный автор" if ":author:" in data else "Некорректная публикация"
            ),
            show_alert=True,
        )


@pytest.mark.asyncio
async def test_existing_admin_callback_dispatches_preview_actions(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    dispatch = AsyncMock()
    monkeypatch.setattr(admin, "handle_preview_callback", dispatch)
    callback = _callback("admin:preview:filters")
    state = FakeState()

    await admin.admin_callbacks(callback, state)

    dispatch.assert_awaited_once_with(callback, state)


@pytest.mark.asyncio
async def test_legacy_moderation_route_locks_publication_and_writes_same_audit_log(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    monkeypatch.setattr(
        "app.services.users.reward_referrer_for_first_publication",
        AsyncMock(return_value=False),
    )
    monkeypatch.setattr(
        admin,
        "award_circle_approval_rewards",
        AsyncMock(return_value=(0, None, 0)),
    )
    circle = _circle()

    author = SimpleNamespace(
        id=circle.author_id,
        telegram_id=55,
        referrer_id=None,
        balance=0,
    )

    class LegacySession:
        lock_statement = None
        logs = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, statement):
            description = statement.column_descriptions[0]
            entity = description.get("entity")
            name = description.get("name")
            if entity is VideoCircle and name == "author_id":
                return circle.author_id
            if entity is VideoCircle and statement._for_update_arg is not None:
                self.lock_statement = statement
                return circle
            if entity is User:
                return author
            return 0

        async def scalars(self, statement):
            entity = statement.column_descriptions[0].get("entity")
            return FakeScalarResult([author] if entity is User else [circle])

        def add(self, entry):
            self.logs.append(entry)

        async def execute(self, _statement):
            return SimpleNamespace(rowcount=0)

        async def commit(self):
            return None

    session = LegacySession()
    monkeypatch.setattr(admin, "AsyncSessionLocal", lambda: session)
    callback = _callback("admin:approve:17")
    callback.message.edit_reply_markup = AsyncMock()
    callback.message.answer = AsyncMock()

    await admin._moderate_pending_circle(callback, "17", approve=True)

    assert circle.status == "approved"
    assert session.lock_statement._for_update_arg is not None
    assert session.logs[0].action == "approve"
    assert session.logs[0].admin_telegram_id == 42


@pytest.mark.asyncio
async def test_video_preview_sends_saved_file_id_as_video_note_first():
    bot = SimpleNamespace(
        send_video_note=AsyncMock(return_value=SimpleNamespace(message_id=9)),
        send_video=AsyncMock(),
    )

    message, error = await preview._send_video_preview(bot, 900, "tg-file-id")

    assert message.message_id == 9
    assert error is None
    bot.send_video_note.assert_awaited_once_with(
        chat_id=900,
        video_note="tg-file-id",
        protect_content=True,
    )
    bot.send_video.assert_not_awaited()


@pytest.mark.asyncio
async def test_video_preview_falls_back_to_regular_video_on_bad_request():
    bot = SimpleNamespace(
        send_video_note=AsyncMock(side_effect=TelegramBadRequest(
            method=SendVideoNote(chat_id=900, video_note="tg-file-id"),
            message="Video note cannot be sent",
        )),
        send_video=AsyncMock(return_value=SimpleNamespace(message_id=10)),
    )

    message, error = await preview._send_video_preview(bot, 900, "tg-file-id")

    assert message.message_id == 10
    assert error is None
    bot.send_video.assert_awaited_once_with(
        chat_id=900,
        video="tg-file-id",
        protect_content=True,
    )


@pytest.mark.asyncio
async def test_video_preview_reports_missing_file_id_without_sending():
    bot = SimpleNamespace(
        send_video_note=AsyncMock(),
        send_video=AsyncMock(),
    )

    message, error = await preview._send_video_preview(bot, 900, None)

    assert message is None
    assert "нет сохранённого file_id" in error
    bot.send_video_note.assert_not_awaited()
    bot.send_video.assert_not_awaited()


@pytest.mark.asyncio
async def test_opening_publication_sends_video_and_edits_existing_admin_card(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    database = PreviewDatabase(_circle())
    _install_database(monkeypatch, database)
    callback = _callback("admin:preview:item:all:0:0")
    state = FakeState()

    await preview.handle_preview_callback(callback, state)

    callback.bot.send_video_note.assert_awaited_once_with(
        chat_id=900,
        video_note="stored-file",
        protect_content=True,
    )
    callback.message.edit_text.assert_awaited_once()
    card_text = callback.message.edit_text.await_args.args[0]
    assert "Предпросмотр публикации #17" in card_text
    assert "Категория: — · Просмотр: 1 CC" in card_text
    assert state.data["preview_video_message_id"] == 501
    assert database.logs[0].action == "preview"


def test_preview_card_shows_missing_file_id_instead_of_fake_video():
    circle = _circle(file_id="")
    card = preview.PreviewCard(
        circle=circle,
        author=None,
        complaint_count=0,
        purchase_count=0,
        purchase_total=0,
        creator_total=0,
    )

    assert "нет сохранённого Telegram file_id" in preview._card_text(card)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "expected_status", "reason"),
    [
        ("approve", "approved", None),
        ("reject", "rejected", None),
        ("reject_reason", "rejected", "Недостаточно контекста"),
    ],
)
async def test_moderation_action_is_transactional_and_logged(
    monkeypatch,
    action,
    expected_status,
    reason,
):
    monkeypatch.setenv("ADMIN_IDS", "42")
    monkeypatch.setattr(
        preview,
        "award_circle_approval_rewards",
        AsyncMock(return_value=(0, None, 0)),
    )
    circle = _circle()
    database = PreviewDatabase(circle)
    session = PreviewSession(database)

    changed_circle, author = await preview.apply_preview_action(
        session,
        admin_telegram_id=42,
        circle_id=circle.id,
        action=action,
        reason=reason,
    )

    assert changed_circle.status == expected_status
    assert changed_circle.is_moderated
    assert author.id == 5
    assert len(database.logs) == 1
    log_entry = database.logs[0]
    assert isinstance(log_entry, AdminActionLog)
    assert log_entry.admin_telegram_id == 42
    assert log_entry.action == action
    assert log_entry.videocircle_id == circle.id
    assert log_entry.reason == reason
    assert session.locked is False


@pytest.mark.asyncio
async def test_approval_is_rejected_if_publication_was_already_processed(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    database = PreviewDatabase(_circle(status="approved", moderated=True))
    session = PreviewSession(database)

    with pytest.raises(ValueError, match="Статус публикации"):
        await preview.apply_preview_action(
            session,
            admin_telegram_id=42,
            circle_id=17,
            action="approve",
        )

    assert database.logs == []
    assert database.circle.status == "approved"


@pytest.mark.asyncio
async def test_processed_publication_can_be_sent_back_to_moderation(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    database = PreviewDatabase(_circle(status="rejected", moderated=True))

    circle, _ = await preview.apply_preview_action(
        PreviewSession(database),
        admin_telegram_id=42,
        circle_id=17,
        action="resubmit",
    )

    assert circle.status == "pending"
    assert not circle.is_moderated
    assert database.logs[0].action == "resubmit"


@pytest.mark.asyncio
async def test_reason_message_handler_saves_reason_and_refreshes_card(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    database = PreviewDatabase(_circle())
    _install_database(monkeypatch, database)
    state = FakeState(
        {
            "preview_reject_admin_id": 42,
            "preview_reject_circle_id": 17,
            "preview_reject_filter": "pending",
            "preview_reject_index": 0,
            "preview_reject_page": 0,
            "preview_reject_chat_id": 900,
            "preview_reject_message_id": 100,
        },
        state=preview.AdminCircleRejectReason.waiting_for_reason.state,
    )
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="Нужно уточнить содержание",
        bot=SimpleNamespace(
            send_message=AsyncMock(),
            edit_message_text=AsyncMock(),
        ),
        answer=AsyncMock(),
    )

    await preview.receive_rejection_reason(message, state)

    assert database.circle.status == "rejected"
    assert database.logs[0].reason == "Нужно уточнить содержание"
    message.bot.edit_message_text.assert_awaited_once()
    assert state.current_state is None


@pytest.mark.asyncio
async def test_two_admin_actions_serialize_and_only_one_decision_succeeds(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42,43")
    monkeypatch.setattr(
        preview,
        "award_circle_approval_rewards",
        AsyncMock(return_value=(0, None, 0)),
    )
    database = PreviewDatabase(_circle())

    async def decide(admin_id, action):
        session = PreviewSession(database)
        try:
            await preview.apply_preview_action(
                session,
                admin_telegram_id=admin_id,
                circle_id=17,
                action=action,
            )
            return "applied"
        except ValueError:
            return "stale"

    results = await asyncio.gather(decide(42, "approve"), decide(43, "reject"))

    assert sorted(results) == ["applied", "stale"]
    assert database.circle.status in {"approved", "rejected"}
    assert len(database.logs) == 1


@pytest.mark.asyncio
async def test_delete_requires_message_bound_confirmation_and_preserves_audit(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    database = PreviewDatabase(_circle(status="approved", moderated=True))
    _install_database(monkeypatch, database)
    state = FakeState()
    callback = _callback(
        "admin:preview:delete:17:all:0:0",
    )

    await preview.handle_preview_callback(callback, state)

    callback.message.edit_text.assert_awaited_once()
    assert "Удалить публикацию #17" in callback.message.edit_text.await_args.args[0]
    assert state.current_state == preview.AdminCircleDeleteConfirmation.waiting_for_confirmation.state

    callback.data = "admin:preview:delete_confirm:17:all:0:0"
    await preview.handle_preview_callback(callback, state)

    assert database.circle.status == "deleted"
    assert database.circle.is_moderated
    assert any(log.action == "delete" for log in database.logs)
    assert state.current_state is None


@pytest.mark.asyncio
async def test_forged_delete_confirmation_without_saved_context_does_not_mutate(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    database = PreviewDatabase(_circle(status="approved", moderated=True))
    _install_database(monkeypatch, database)
    callback = _callback("admin:preview:delete_confirm:17:all:0:0")

    await preview.handle_preview_callback(callback, FakeState())

    assert database.circle.status == "approved"
    assert database.logs == []
    callback.answer.assert_awaited_once()


def test_preview_filters_and_pagination_use_expected_query_and_offsets():
    pending_query = preview._filter_query("pending").compile(
        dialect=postgresql.dialect()
    )
    assert pending_query.params["status_1"] == "pending"
    complaint_query = preview._filter_query("complaints").compile(
        dialect=postgresql.dialect()
    )
    assert complaint_query.params["status_1"] == "open"
    assert "EXISTS" in str(complaint_query)

    circles = [
        _circle(circle_id=number)
        for number in range(10, 18)
    ]
    keyboard = preview._list_keyboard(
        circles,
        filter_key="all",
        offset=8,
        total=20,
    )
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "admin:preview:list:all:0" in callbacks
    assert "admin:preview:list:all:16" in callbacks
    assert "admin:preview:item:all:8:8" in callbacks
    assert "admin:preview:item:all:15:8" in callbacks


def test_preview_section_is_wired_into_moderation_group():
    from app.handlers.admin import _admin_group_keyboard

    callbacks = [
        button.callback_data
        for row in _admin_group_keyboard("moderation").inline_keyboard
        for button in row
    ]
    assert "admin:preview:filters" in callbacks



@pytest.mark.asyncio
async def test_preview_approval_returns_the_same_creator_and_referral_rewards(
    monkeypatch,
):
    monkeypatch.setenv("ADMIN_IDS", "42")
    author = SimpleNamespace(id=5, telegram_id=55, referrer_id=7)
    circle = _circle()
    database = PreviewDatabase(circle, author)
    _install_database(monkeypatch, database)
    award = AsyncMock(return_value=(6, 77, 3))
    monkeypatch.setattr(preview, "award_circle_approval_rewards", award)

    result = await preview.apply_preview_action(
        PreviewSession(database),
        admin_telegram_id=42,
        circle_id=17,
        action="approve",
    )

    assert result.circle.status == "approved"
    assert result.creator_reward == 6
    assert result.inviter_telegram_id == 77
    assert result.referral_reward == 3
    award.assert_awaited_once()
