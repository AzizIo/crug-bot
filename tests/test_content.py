import asyncio
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.handlers.feed import (
    _get_feed,
    _feed_exhausted_keyboard,
    _feed_browse_keyboard,
    _random_feed_candidate,
    _record_unique_view,
    _render_feed,
    feed_keyboard,
    reject_legacy_circle_purchase,
    show_feed,
    show_feed_from_keyboard,
)
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.handlers.publish import (
    PublishCircle,
    _category_keyboard,
    _parse_metadata,
    confirm_publication,
    receive_video,
    select_category,
)
from app.models.content_category import ContentCategory


class QuerySession:
    def __init__(self, total=3, circle=None):
        self.total = total
        self.circle = circle or SimpleNamespace(id=7)
        self.statements = []

    async def scalar(self, statement):
        sql = str(statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        ))
        self.statements.append(sql)
        return self.circle


class FakeState:
    def __init__(self, data=None, state=None):
        self.data = dict(data or {})
        self.current_state = state

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_state(self):
        return self.current_state

    async def set_state(self, state):
        self.current_state = getattr(state, "state", state)

    async def clear(self):
        self.data.clear()
        self.current_state = None


class FakeMessage:
    def __init__(self):
        self.texts = []
        self.video_notes = []
        self.deleted = []
        self.message_id = 456
        self.chat = SimpleNamespace(id=789)
        self.from_user = SimpleNamespace(id=123)
        self.bot = self

    async def answer(self, text, **kwargs):
        self.texts.append((text, kwargs))
        return SimpleNamespace(message_id=456)

    async def answer_video_note(self, video_note=None, **kwargs):
        if video_note is not None:
            kwargs["video_note"] = video_note
        self.video_notes.append(kwargs)
        return SimpleNamespace(message_id=457)

    async def edit_text(self, text, **kwargs):
        self.texts.append((text, kwargs))

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))


class FeedRenderSession:
    def __init__(self, user, circle):
        self.user = user
        self.circle = circle
        self.statements = []
        self.transactions = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def add(self, item):
        self.transactions.append(item)

    async def flush(self):
        return None

    async def scalar(self, statement):
        sql = str(statement)
        if "count(" in sql.lower():
            return 1
        if "FROM videocircles" in sql:
            return self.circle
        if "FROM users" in sql:
            return self.user
        return None

    async def execute(self, statement):
        self.statements.append(str(statement))
        return SimpleNamespace(scalar_one_or_none=lambda: None)

    async def commit(self):
        return None

    async def rollback(self):
        return None


class NavigationDatabase:
    def __init__(self, circles):
        self.viewer = SimpleNamespace(id=12, telegram_id=123, is_premium=False, balance=100, xp=0, level=1)
        self.author = SimpleNamespace(id=90, balance=0, xp=0, level=1)
        self.circles = circles
        self.viewed = set()
        self.lock = asyncio.Lock()
        self.view_insert_count = 0

    def session(self):
        return NavigationSession(self)


class NavigationSession:
    def __init__(self, database):
        self.database = database
        self.locked = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        if self.locked:
            self.database.lock.release()

    async def scalar(self, statement):
        entity = statement.column_descriptions[0].get("entity")
        query = str(statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        ))
        if entity is User:
            if "users.telegram_id" in query:
                return self.database.viewer
            user_id = re.search(r"users\.id = (\d+)", query)
            if user_id and int(user_id.group(1)) == self.database.viewer.id:
                return self.database.viewer
            return self.database.author
        if entity is VideoCircle:
            specific = re.search(r"videocircles\.id = (\d+)", query)
            if specific:
                return next(
                    (
                        circle for circle in self.database.circles
                        if circle.id == int(specific.group(1))
                        and circle.status == "approved"
                        and circle.is_moderated
                    ),
                    None,
                )
            excluded = set()
            excluded_match = re.search(r"videocircles\.id NOT IN \(([^)]+)\)", query)
            if excluded_match:
                excluded = {int(value) for value in excluded_match.group(1).split(",")}
            skip_viewed = "view_records.user_id" in query
            exclude_own = "videocircles.author_id !=" in query
            return next(
                (
                    circle for circle in self.database.circles
                    if circle.id not in excluded
                    and circle.status == "approved"
                    and circle.is_moderated
                    and (
                        not exclude_own
                        or circle.author_id != self.database.viewer.id
                    )
                    and (not skip_viewed or circle.id not in self.database.viewed)
                ),
                None,
            )
        return None

    async def execute(self, statement):
        query = str(statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        ))
        if "pg_advisory_xact_lock" in query:
            await self.database.lock.acquire()
            self.locked = True
            return SimpleNamespace(scalar_one_or_none=lambda: None)
        if query.startswith("INSERT INTO view_records"):
            match = re.search(r"VALUES \((\d+), (\d+), '([^']+)'\)", query)
            if match:
                circle_id = int(match.group(2))
                if circle_id in self.database.viewed:
                    return SimpleNamespace(scalar_one_or_none=lambda: None)
                self.database.viewed.add(circle_id)
                self.database.view_insert_count += 1
                return SimpleNamespace(
                    scalar_one_or_none=lambda: self.database.view_insert_count
                )
        return SimpleNamespace(scalar_one_or_none=lambda: None)

    def add(self, item):
        self.database.transactions = getattr(self.database, "transactions", [])
        self.database.transactions.append(item)

    async def flush(self):
        return None

    async def commit(self):
        if self.locked:
            self.database.lock.release()
            self.locked = False

    def add(self, item):
        return None

    async def flush(self):
        return None


def _mock_feed_access(monkeypatch, feed_handlers):
    async def has_access(_session, _user, _circle_id):
        return True

    async def record_view(_session, _user, _circle):
        return True

    monkeypatch.setattr(feed_handlers, "has_videocircle_access", has_access)
    monkeypatch.setattr(
        feed_handlers,
        "lock_user_balances",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(feed_handlers, "_record_unique_view", record_view)


def _navigation_circle(circle_id, *, author_id=90):
    return SimpleNamespace(
        id=circle_id,
        author_id=author_id,
        file_id=f"file-{circle_id}",
        title=None,
        description=None,
        category_id=None,
        category_record=None,
        status="approved",
        is_moderated=True,
        views=0,
        likes=0,
        dislikes=0,
        earnings=0,
    )


def test_removed_search_mode_is_rejected():
    session = QuerySession(total=3)

    circle, total, index = asyncio.run(
        _get_feed(
            session,
            "search",
            user_id=12,
            index=4,
        )
    )

    assert circle is None
    assert (total, index) == (0, 0)
    assert session.statements == []


def test_removed_popular_mode_is_rejected():
    session = QuerySession()
    circle, total, index = asyncio.run(_get_feed(session, "popular", 12, exclude_ids=[7]))
    assert circle is None
    assert (total, index) == (0, 0)
    assert session.statements == []


def test_random_feed_always_excludes_previously_seen_circles(monkeypatch):
    session = QuerySession()
    values = iter([0.5, 0.25])
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: next(values))

    asyncio.run(_get_feed(session, "new", user_id=12, exclude_ids=[]))

    query = session.statements[0]
    assert "view_records.user_id = 12" in query
    assert "transactions.user_id = 12" in query


def test_admin_feed_does_not_exclude_admin_authored_publications(monkeypatch):
    session = QuerySession()
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)

    asyncio.run(
        _get_feed(session, "new", user_id=12, is_admin=True)
    )

    query = session.statements[0]
    assert "videocircles.author_id !=" not in query


@pytest.mark.parametrize(
    ("is_admin", "author_id"),
    [(False, 90), (True, 12)],
)
def test_feed_entry_never_replays_previously_viewed_publications(
    monkeypatch,
    is_admin,
    author_id,
):
    from app.handlers import feed as feed_handlers

    _mock_feed_access(monkeypatch, feed_handlers)
    database = NavigationDatabase([_navigation_circle(10, author_id=author_id)])
    database.viewed.add(10)
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    monkeypatch.setenv("ADMIN_IDS", "123" if is_admin else "")
    state = FakeState()
    message = FakeMessage()

    asyncio.run(show_feed_from_keyboard(message, state))

    assert not message.video_notes
    assert message.texts
    assert database.view_insert_count == 0
    assert database.viewed == {10}


def test_feed_keyboard_is_minimal_without_category_or_search_choices():
    callbacks = [
        button.callback_data
        for row in feed_keyboard(10, 0).inline_keyboard
        for button in row
    ]
    browse_callbacks = [
        button.callback_data
        for row in _feed_browse_keyboard().inline_keyboard
        for button in row
    ]
    assert "feed:categories" not in callbacks + browse_callbacks
    assert "feed:search" not in callbacks + browse_callbacks
    assert "rate:like:10:0" in callbacks
    assert "rate:dislike:10:0" in callbacks


def test_admin_can_watch_own_bulk_uploaded_publication(monkeypatch):
    from app.handlers import feed as feed_handlers

    _mock_feed_access(monkeypatch, feed_handlers)
    database = NavigationDatabase([_navigation_circle(10, author_id=12)])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    monkeypatch.setenv("ADMIN_IDS", "123")
    state = FakeState()
    message = FakeMessage()

    asyncio.run(show_feed_from_keyboard(message, state))

    assert len(message.video_notes) == 1
    assert "feed:next:0:new" in [
        button.callback_data
        for row in message.video_notes[-1]["reply_markup"].inline_keyboard
        for button in row
    ]


def test_explicit_feed_refresh_prefers_unseen_publications(monkeypatch):
    from app.handlers import feed as feed_handlers

    _mock_feed_access(monkeypatch, feed_handlers)
    database = NavigationDatabase([
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    database.viewed.add(10)
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    state = FakeState()
    message = FakeMessage()

    asyncio.run(show_feed_from_keyboard(message, state))

    assert len(message.video_notes) == 1
    assert state.data["feed_pending_circle_id"] is None
    assert database.view_insert_count == 0
    assert database.viewed == {10}


def test_random_key_selection_wraps_around_when_seek_has_no_later_candidate(
    monkeypatch,
):
    circle = SimpleNamespace(id=8)

    class WrapSession:
        def __init__(self):
            self.statements = []
            self.results = [None, circle]

        async def scalar(self, statement):
            self.statements.append(str(statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )))
            return self.results.pop(0)

    session = WrapSession()
    values = iter([0.5, 0.9])
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: next(values))

    selected = asyncio.run(_random_feed_candidate(session, []))

    assert selected is circle
    assert "videocircles.random_key >= 0.9" in session.statements[0]
    assert "videocircles.random_key < 0.9" in session.statements[1]


def test_random_and_fresh_popularity_boosts_are_bounded(monkeypatch):
    newest = [SimpleNamespace(id=index, views=0, likes=0) for index in range(24)]
    popular = [SimpleNamespace(id=index, views=10000, likes=500) for index in range(32)]

    class PoolSession:
        def __init__(self, pool):
            self.pool = pool
            self.query = None

        async def scalars(self, statement):
            self.query = str(statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            ))
            return SimpleNamespace(all=lambda: self.pool)

    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.05)
    popular_session = PoolSession(popular)
    selected_popular = asyncio.run(_random_feed_candidate(popular_session, []))
    assert selected_popular in popular
    assert "LIMIT 32" in popular_session.query
    assert "ORDER BY videocircles.views DESC" in popular_session.query

    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.20)
    fresh_session = PoolSession(newest)
    selected_fresh = asyncio.run(_random_feed_candidate(fresh_session, []))
    assert selected_fresh in newest
    assert "LIMIT 24" in fresh_session.query
    assert "ORDER BY videocircles.created_at DESC" in fresh_session.query


def test_exhausted_feed_offers_random_refresh_without_clearing_history():
    callbacks = [
        button.callback_data
        for row in _feed_exhausted_keyboard("new").inline_keyboard
        for button in row
    ]
    assert "feed:refresh:new" in callbacks
    assert "feed:popular" not in callbacks


def test_removed_favorite_mode_is_not_rendered(monkeypatch):
    from app.handlers import feed as feed_handlers

    _mock_feed_access(monkeypatch, feed_handlers)
    database = NavigationDatabase([
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    state = FakeState()
    message = FakeMessage()

    asyncio.run(show_feed_from_keyboard(message, state))

    assert len(message.video_notes) == 1
    assert state.data["feed_pending_circle_id"] is None
    assert "feed:favorites" not in [
        button.callback_data
        for row in message.video_notes[-1]["reply_markup"].inline_keyboard
        for button in row
    ]


def test_random_selection_has_no_duplicate_session_ids_and_navigation_returns_history(
    monkeypatch,
):
    from app.handlers import feed as feed_handlers

    _mock_feed_access(monkeypatch, feed_handlers)
    database = NavigationDatabase([
        _navigation_circle(1, author_id=12),
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    state = FakeState()
    message = FakeMessage()

    assert asyncio.run(
        _render_feed(
            message,
            123,
            "new",
            0,
            state=state,
            reset_session=True,
        )
    )
    assert state.data["feed_sequence"] == [10]
    assert state.data["feed_pending_circle_id"] is None
    assert len(message.video_notes) == 1

    assert asyncio.run(
        _render_feed(
            message,
            123,
            "new",
            0,
            state=state,
            navigation_action="next",
            delete_current=True,
        )
    )
    assert state.data["feed_sequence"] == [10, 11]
    assert state.data["feed_pending_circle_id"] is None
    assert len(message.video_notes) == 2

    assert asyncio.run(
        _render_feed(
            message,
            123,
            "new",
            1,
            state=state,
            navigation_action="prev",
            delete_current=True,
        )
    )
    assert state.data["feed_sequence"] == [10, 11]
    assert state.data["feed_cursor"] == 0
    assert state.data["feed_pending_circle_id"] is None
    assert len(message.video_notes) == 3

    assert asyncio.run(
        _render_feed(
            message,
            123,
            "new",
            0,
            state=state,
            navigation_action="next",
            delete_current=True,
        )
    )
    assert state.data["feed_cursor"] == 1
    assert state.data["feed_pending_circle_id"] is None
    assert len(message.video_notes) == 4
    assert not asyncio.run(
        _render_feed(
            message,
            123,
            "new",
            1,
            state=state,
            navigation_action="next",
            delete_current=True,
        )
    )

    assert database.viewed == set()
    assert database.view_insert_count == 0
    assert len(message.video_notes) == 4


def test_concurrent_next_requests_are_serialized_by_user_feed_lock(monkeypatch):
    from app.handlers import feed as feed_handlers

    _mock_feed_access(monkeypatch, feed_handlers)
    database = NavigationDatabase([
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)

    state = FakeState()
    message = FakeMessage()

    async def run():
        await _render_feed(
            message,
            123,
            "new",
            0,
            state=state,
            reset_session=True,
        )
        return await asyncio.gather(
            _render_feed(
                message,
                123,
                "new",
                0,
                state=state,
                navigation_action="next",
                delete_current=True,
            ),
            _render_feed(
                message,
                123,
                "new",
                0,
                state=state,
                navigation_action="next",
                delete_current=True,
            ),
        )

    results = asyncio.run(run())

    assert sorted(results) == [False, True]
    assert state.data["feed_sequence"] == [10, 11]
    assert state.data["feed_pending_circle_id"] is None
    assert database.view_insert_count == 0


def test_explicit_refresh_can_start_new_cycle_without_deleting_view_records(monkeypatch):
    from app.handlers import feed as feed_handlers

    database = NavigationDatabase([_navigation_circle(10)])
    database.viewed.add(10)
    database.view_insert_count = 1
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)

    state = FakeState({
        "feed_mode": "new",
        "feed_sequence": [10],
        "feed_cursor": 0,
    })
    message = FakeMessage()

    callback = SimpleNamespace(
        data="feed:refresh:new",
        message=message,
        from_user=SimpleNamespace(id=123),
        answer=AsyncMock(),
    )
    asyncio.run(show_feed(callback, state))

    assert "feed_allow_seen" not in state.data
    assert not message.video_notes
    assert message.texts
    assert database.viewed == {10}
    assert database.view_insert_count == 1
    assert state.data["feed_sequence"] == []


def test_publication_metadata_supports_optional_title_and_description():
    assert _parse_metadata("Подробности о кружке") == (None, "Подробности о кружке")
    assert _parse_metadata(
        "Заголовок: Зимний день\nОписание: Прогулка в парке"
    ) == ("Зимний день", "Прогулка в парке")
    assert _parse_metadata("x" * 513) is None


def test_category_keyboard_shows_no_category_only_when_categories_are_absent():
    categories = [
        ContentCategory(id=14, name="Космос", emoji="🚀", sort_order=0, is_active=True),
    ]
    keyboard = _category_keyboard(categories, 0, 1)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert "publish:category:14" in callbacks
    assert "publish:category:none" not in callbacks
    assert all("publish:price:" not in value for value in callbacks)
    assert all(len(value.encode("utf-8")) <= 64 for value in callbacks)

    empty_keyboard = _category_keyboard([], 0, 0, allow_none=True)
    empty_callbacks = [
        button.callback_data
        for row in empty_keyboard.inline_keyboard
        for button in row
    ]
    assert empty_callbacks == [
        "publish:category:none",
        "feed:new",
        "menu",
    ]


def test_select_category_rejects_no_category_when_active_category_exists(monkeypatch):
    from app.handlers import publish as publish_handlers

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return 14

    class Callback:
        data = "publish:category:none"
        from_user = SimpleNamespace(id=123)
        message = FakeMessage()
        answer = AsyncMock()

    state = FakeState(state=PublishCircle.waiting_for_category.state)
    monkeypatch.setattr(publish_handlers, "AsyncSessionLocal", Session)
    callback = Callback()
    asyncio.run(select_category(callback, state))

    callback.answer.assert_awaited_once_with(
        "Выберите активную категорию из списка.",
        show_alert=True,
    )
    assert state.current_state == PublishCircle.waiting_for_category.state


def test_select_category_reads_the_current_active_category_from_database(monkeypatch):
    from app.handlers import publish as publish_handlers

    category = ContentCategory(id=14, name="Космос", is_active=True)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return category

    class Callback:
        data = "publish:category:14"
        from_user = SimpleNamespace(id=123)
        message = FakeMessage()
        answer = AsyncMock()

    state = FakeState(state=PublishCircle.waiting_for_category.state)
    monkeypatch.setattr(publish_handlers, "AsyncSessionLocal", Session)
    callback = Callback()
    asyncio.run(select_category(callback, state))

    assert state.data["publish_category_id"] == 14
    assert state.current_state == PublishCircle.waiting_for_metadata.state
    assert any("Просмотр — <b>1 CC</b>. Premium — безлимит." in text for text, _ in callback.message.texts)


def test_receive_video_only_previews_and_waits_for_confirmation():
    state = FakeState(
        {
            "publish_owner_id": 123,
            "publish_title": "Зимний день",
            "publish_description": "Прогулка в парке",
            "publish_category_id": 14,
            "publish_category_name": "Космос",
        },
        PublishCircle.waiting_for_video.state,
    )
    message = FakeMessage()
    message.video_note = SimpleNamespace(file_id="telegram-file-id")
    asyncio.run(receive_video(message, state))

    assert state.data["publish_file_id"] == "telegram-file-id"
    assert state.current_state == PublishCircle.confirming.state
    assert any("1 CC" in text for text, _ in message.texts)
    assert any("Космос" in text for text, _ in message.texts)
    assert message.video_notes == [{"video_note": "telegram-file-id"}]


def test_confirmation_creates_pending_circle_without_per_circle_price(monkeypatch):
    from app.handlers import publish as publish_handlers

    saved_circles = []
    user = User(id=12, telegram_id=123)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return user

        def add(self, circle):
            saved_circles.append(circle)

        async def flush(self):
            saved_circles[-1].id = 77

        async def commit(self):
            return None


    class Callback:
        from_user = SimpleNamespace(id=123)
        bot = SimpleNamespace(send_message=AsyncMock())
        message = SimpleNamespace(edit_text=AsyncMock())
        answer = AsyncMock()

    async def ensure_profile(*_args):
        return None

    monkeypatch.setattr(publish_handlers, "AsyncSessionLocal", Session)
    monkeypatch.setattr(publish_handlers, "get_or_create_profile", ensure_profile)
    state = FakeState(
        {
            "publish_owner_id": 123,
            "publish_file_id": "file",
            "publish_title": "Заголовок",
            "publish_description": "Описание",
            "publish_category_id": None,
        },
        PublishCircle.confirming.state,
    )
    asyncio.run(confirm_publication(Callback(), state))

    assert len(saved_circles) == 1
    assert saved_circles[0].category_id is None
    assert saved_circles[0].status == "pending"
    assert saved_circles[0].is_moderated is False
    assert not hasattr(saved_circles[0], "price")
    assert not hasattr(saved_circles[0], "is_paid")
    assert state.current_state is None


def test_confirmation_reprompts_when_selected_category_was_disabled(monkeypatch):
    from app.handlers import publish as publish_handlers

    user = User(id=12, telegram_id=123)
    active_category = ContentCategory(
        id=15,
        name="Science",
        emoji="🔭",
        is_active=True,
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, statement):
            if statement.column_descriptions[0].get("entity") is User:
                return user
            return None

        async def scalars(self, _statement):
            return SimpleNamespace(all=lambda: [active_category])

    class Callback:
        from_user = SimpleNamespace(id=123)
        message = FakeMessage()
        answer = AsyncMock()

    monkeypatch.setattr(publish_handlers, "AsyncSessionLocal", Session)
    state = FakeState(
        {
            "publish_owner_id": 123,
            "publish_file_id": "file",
            "publish_category_id": 14,
        },
        PublishCircle.confirming.state,
    )
    callback = Callback()

    asyncio.run(confirm_publication(callback, state))

    assert state.current_state == PublishCircle.waiting_for_category.state
    _, kwargs = callback.message.texts[-1]
    callbacks = [
        button.callback_data
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert "publish:category:15" in callbacks
    assert "publish:category:none" not in callbacks


def _feed_circle(**overrides):
    values = {
        "id": 31,
        "author_id": 90,
        "file_id": "private-video-file-id",
        "title": "<Circle title>",
        "description": "Description & details",
        "category_record": SimpleNamespace(name="Музыка", emoji="🎵"),
        "status": "approved",
        "is_moderated": True,
        "views": 10,
        "likes": 2,
        "dislikes": 0,
        "earnings": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_feed_preview_shows_one_coin_cost_before_video_and_has_open_button():
    from app.handlers.feed import _send_feed_preview

    circle = _feed_circle()
    message = FakeMessage()
    state = FakeState()

    asyncio.run(
        _send_feed_preview(
            message,
            circle,
            index=2,
            mode="new",
            state=state,
            has_access=False,
            balance=100,
        )
    )

    assert not message.video_notes
    text, kwargs = message.texts[0]
    assert "&lt;Circle title&gt;" in text
    assert "Description &amp; details" in text
    assert "Просмотр — 1 CC. Premium — безлимит." in text
    callbacks = [
        button.callback_data
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert "feed:open:31" in callbacks
    assert "complain:31:2" in callbacks
    assert state.data["feed_pending_circle_id"] == 31


def test_render_feed_charges_and_delivers_video_without_description(monkeypatch):
    from app.handlers import feed as feed_handlers

    user = SimpleNamespace(id=12, balance=100, is_premium=False, premium_until=None)
    circle = _feed_circle(author_id=99)
    feed_render_session = FeedRenderSession(user, circle)
    access_order = []

    async def lock_balances(_session, _user_ids):
        access_order.append("lock")
        return []

    async def check_access(_session, _user, _circle_id):
        access_order.append("access")
        return False

    monkeypatch.setattr(
        feed_handlers,
        "AsyncSessionLocal",
        lambda: feed_render_session,
    )
    monkeypatch.setattr(feed_handlers, "has_videocircle_access", check_access)
    monkeypatch.setattr(feed_handlers, "lock_user_balances", lock_balances)
    monkeypatch.setattr(
        feed_handlers,
        "_record_unique_view",
        AsyncMock(return_value=True),
    )

    async def charge(_session, target_user, _circle_id):
        target_user.balance -= 1
        return 1, target_user.balance

    charge_mock = AsyncMock(side_effect=charge)
    monkeypatch.setattr(feed_handlers, "charge_feed_view", charge_mock)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)

    message = FakeMessage()
    state = FakeState()
    rendered = asyncio.run(
        _render_feed(message, 123, "new", 0, state=state)
    )
    assert rendered
    assert len(message.video_notes) == 1
    delivered_text = "\n".join(text for text, _ in message.texts)
    assert "Circle title" not in delivered_text
    assert "Description & details" not in delivered_text
    assert "1 CC" in delivered_text
    assert access_order == ["lock", "access"]
    charge_mock.assert_awaited_once()
    assert user.balance == 99
    assert state.data["feed_pending_circle_id"] is None


def test_render_feed_does_not_send_or_record_video_without_enough_balance(monkeypatch):
    from app.handlers import feed as feed_handlers

    user = SimpleNamespace(id=12, balance=0, is_premium=False, premium_until=None)
    circle = _feed_circle(author_id=99)
    session = FeedRenderSession(user, circle)
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(
        feed_handlers,
        "has_videocircle_access",
        AsyncMock(return_value=False),
    )
    monkeypatch.setattr(
        feed_handlers,
        "lock_user_balances",
        AsyncMock(return_value=[]),
    )
    record_view = AsyncMock(return_value=True)
    monkeypatch.setattr(feed_handlers, "_record_unique_view", record_view)

    async def reject_charge(*_args):
        raise ValueError("Недостаточно Circles Coin")

    monkeypatch.setattr(
        feed_handlers,
        "charge_feed_view",
        AsyncMock(side_effect=reject_charge),
    )
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    message = FakeMessage()

    asyncio.run(
        _render_feed(
            message,
            123,
            "new",
            0,
            state=FakeState(),
        )
    )

    assert not message.video_notes
    assert "Недостаточно CC" in message.texts[-1][0]
    callbacks = [
        button.callback_data
        for row in message.texts[-1][1]["reply_markup"].inline_keyboard
        for button in row
    ]
    assert "daily" in callbacks
    assert "coins" in callbacks
    record_view.assert_not_awaited()


@pytest.mark.parametrize("insufficient", [False, True])
def test_open_feed_circle_charges_before_sending_video(monkeypatch, insufficient):
    from app.handlers import feed as feed_handlers

    user = SimpleNamespace(
        id=12,
        balance=0 if insufficient else 10,
        is_premium=False,
        premium_until=None,
    )
    author = SimpleNamespace(id=90, balance=0)
    circle = _feed_circle(author_id=author.id)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, statement):
            entity = statement.column_descriptions[0].get("entity")
            if entity is User:
                criteria = statement._where_criteria
                if any("telegram_id" in str(item) for item in criteria):
                    return user
                return author
            if entity is VideoCircle:
                return circle
            return None

        async def execute(self, _statement):
            return None

        async def commit(self):
            return None

        async def rollback(self):
            return None

    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", Session)
    monkeypatch.setattr(feed_handlers, "has_videocircle_access", AsyncMock(return_value=False))
    monkeypatch.setattr(
        feed_handlers,
        "lock_user_balances",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(feed_handlers, "_record_unique_view", AsyncMock(return_value=True))
    monkeypatch.setattr(feed_handlers, "clear_feed_messages", AsyncMock())
    render_card = AsyncMock()
    monkeypatch.setattr(feed_handlers, "_send_circle_card", render_card)

    async def charge(_session, _user, _circle_id):
        if insufficient:
            raise ValueError("Недостаточно Circles Coin")
        user.balance -= 1
        return 1, user.balance

    monkeypatch.setattr(feed_handlers, "charge_feed_view", charge)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        message=FakeMessage(),
        answer=AsyncMock(),
    )
    state = FakeState({
        "feed_pending_circle_id": circle.id,
        "feed_pending_has_access": False,
        "feed_index": 0,
        "feed_mode": "new",
    })

    asyncio.run(feed_handlers.open_feed_circle(callback, state, circle.id))

    if insufficient:
        render_card.assert_not_awaited()
        callback.answer.assert_awaited_once()
        assert callback.answer.await_args.kwargs["show_alert"] is True
        assert "Недостаточно CC" in callback.message.texts[-1][0]
        callbacks = [
            button.callback_data
            for row in callback.message.texts[-1][1]["reply_markup"].inline_keyboard
            for button in row
        ]
        assert "daily" in callbacks
        assert "coins" in callbacks
        assert user.balance == 0
    else:
        render_card.assert_awaited_once()
        assert user.balance == 9


def test_unique_view_insert_is_idempotent_without_creator_reward(monkeypatch):
    from unittest.mock import AsyncMock
    from app.services import economy

    user = SimpleNamespace(id=12)
    author = SimpleNamespace(id=90, balance=0, xp=99, level=1)
    circle = _feed_circle(author_id=author.id, views=4, earnings=7)

    class InsertResult:
        def __init__(self, value):
            self.value = value

        def scalar_one_or_none(self):
            return self.value

    class AtomicViewSession:
        def __init__(self):
            self.insert_results = [41, None]
            self.statements = []

        async def execute(self, statement):
            sql = str(statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            ))
            self.statements.append(sql)
            if "INSERT INTO view_records" in sql:
                return InsertResult(self.insert_results.pop(0))
            return InsertResult(None)

        async def scalar(self, _statement):
            return author

    award = AsyncMock()
    monkeypatch.setattr(economy, "change_balance", award)
    session = AtomicViewSession()

    first = asyncio.run(_record_unique_view(session, user, circle))
    duplicate = asyncio.run(_record_unique_view(session, user, circle))

    assert first is True
    assert duplicate is False
    assert circle.views == 5
    assert circle.earnings == 7
    assert author.xp == 99  # XP is updated by SQL, not by mutating the stale ORM object.
    assert author.level == 1
    award.assert_not_awaited()
    xp_updates = [sql for sql in session.statements if "UPDATE users" in sql]
    assert len(xp_updates) == 1
    assert "users.xp + 1" in xp_updates[0]
    assert "CASE WHEN" in xp_updates[0]
    inserts = [sql for sql in session.statements if "INSERT INTO view_records" in sql]
    assert len(inserts) == 2
    assert all("ON CONFLICT (user_id, videocircle_id) DO NOTHING" in sql for sql in inserts)
    assert sum("UPDATE videocircles" in sql for sql in session.statements) == 1
    assert all("earnings=" not in sql for sql in session.statements)


def test_circle_unique_view_does_not_credit_author(monkeypatch):
    from unittest.mock import AsyncMock
    from app.services import economy

    user = SimpleNamespace(id=12)
    author = SimpleNamespace(id=90, balance=0, xp=0, level=1)
    circle = _feed_circle(author_id=author.id, views=0, earnings=0)

    class InsertResult:
        def scalar_one_or_none(self):
            return 7

    class Session:
        statements = []

        async def execute(self, statement):
            self.statements.append(str(statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )))
            return InsertResult()

        async def scalar(self, _statement):
            return author

    award = AsyncMock()
    monkeypatch.setattr(economy, "change_balance", award)

    assert asyncio.run(_record_unique_view(Session(), user, circle))
    assert circle.views == 1
    assert author.xp == 0  # Atomic SQL update does not mutate this detached test object.
    award.assert_not_awaited()
    xp_updates = [statement for statement in Session.statements if "UPDATE users" in statement]
    assert len(xp_updates) == 1
    assert "users.xp + 1" in xp_updates[0]
    assert "CASE WHEN" in xp_updates[0]
    assert any("views=(videocircles.views + 1)" in statement for statement in Session.statements)
    assert all("earnings=" not in statement for statement in Session.statements)


def test_author_self_view_does_not_increase_earnings_or_reward(monkeypatch):
    author = SimpleNamespace(id=90, balance=0, xp=12, level=1)
    circle = _feed_circle(
        author_id=author.id,
        views=3,
        earnings=4,
    )

    class InsertResult:
        def scalar_one_or_none(self):
            return 8

    class Session:
        async def execute(self, _statement):
            return InsertResult()

        async def scalar(self, _statement):
            pytest.fail("Self views must not load or reward an author separately")

    import pytest

    monkeypatch.setattr(
        "app.services.economy.change_balance",
        lambda *_args, **_kwargs: pytest.fail("Self views must not grant coins"),
    )

    assert asyncio.run(_record_unique_view(Session(), author, circle))
    assert circle.views == 4
    assert circle.earnings == 4
    assert author.balance == 0
    assert author.xp == 12


def test_legacy_circle_purchase_callback_is_rejected():
    class Callback:
        data = "purchase:31"
        answer = AsyncMock()
        answer_text = None
        answer_alert = False

        async def answer(self, text=None, show_alert=False):
            self.answer_text = text
            self.answer_alert = show_alert

    callback = Callback()
    asyncio.run(reject_legacy_circle_purchase(callback))
    assert callback.answer_alert
    assert "1 CC" in callback.answer_text
