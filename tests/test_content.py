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
    _send_paid_preview,
    feed_keyboard,
    purchase_circle,
    show_feed,
    show_feed_from_keyboard,
)
from app.models.user import User
from app.models.videocircle import VideoCircle
from app.handlers.publish import (
    CONTENT_CATEGORIES,
    PublishCircle,
    PublishCustomPrice,
    _parse_metadata,
    _publish_keyboard,
    _publish_prompt,
    receive_custom_price,
    receive_video,
    select_price,
)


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

    async def answer_video_note(self, **kwargs):
        self.video_notes.append(kwargs)
        return SimpleNamespace(message_id=457)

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


class NavigationDatabase:
    def __init__(self, circles):
        self.viewer = SimpleNamespace(id=12, telegram_id=123, is_premium=False, balance=100)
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
            match = re.search(r"VALUES \((\d+), (\d+), 'feed'\)", query)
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


def _navigation_circle(circle_id, *, author_id=90):
    return SimpleNamespace(
        id=circle_id,
        author_id=author_id,
        file_id=f"file-{circle_id}",
        title=None,
        description=None,
        category="Разное",
        status="approved",
        is_moderated=True,
        is_paid=False,
        price=0,
        views=0,
        likes=0,
        dislikes=0,
        earnings=0,
    )


class PurchaseSession:
    def __init__(self, scalar_values):
        self.scalar_values = list(scalar_values)
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def scalar(self, _statement):
        return self.scalar_values.pop(0)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


def test_search_feed_filters_approved_content_and_uses_single_sql_candidate():
    session = QuerySession(total=3)

    circle, total, index = asyncio.run(
        _get_feed(
            session,
            "search",
            user_id=12,
            index=4,
            search_query="winter",
        )
    )

    assert circle is session.circle
    assert (total, index) == (1, 4)
    content_query = session.statements[0]
    assert "videocircles.status = 'approved'" in content_query
    assert "videocircles.is_moderated IS true" in content_query
    assert "users.is_blocked IS true" in content_query
    assert "videocircles.title ILIKE" in content_query
    assert "videocircles.description ILIKE" in content_query
    assert "LIMIT 1" in content_query
    assert "OFFSET" not in content_query


def test_category_feed_filters_category_and_excludes_unmoderated_items():
    session = QuerySession()

    asyncio.run(_get_feed(session, "category_animals", index=2))

    content_query = session.statements[0]
    assert "videocircles.category = 'Животные'" in content_query
    assert "videocircles.status = 'approved'" in content_query
    assert "videocircles.is_moderated IS true" in content_query
    assert "LIMIT 1" in content_query
    assert "OFFSET" not in content_query


def test_popular_feed_orders_in_database_and_keeps_navigation_modes():
    session = QuerySession()

    asyncio.run(_get_feed(session, "popular", index=0))
    query = session.statements[0]
    assert (
        "ORDER BY videocircles.views DESC, videocircles.likes DESC, "
        "videocircles.id DESC"
    ) in query

    callbacks = [
        button.callback_data
        for row in feed_keyboard(7, 0, mode="category_animals").inline_keyboard
        for button in row
    ]
    assert "feed:next:0:category_animals" in callbacks
    assert "feed:search" not in callbacks
    assert "feed:categories" not in callbacks
    assert all(len(value.encode("utf-8")) <= 64 for value in callbacks)


def test_random_feed_uses_indexed_random_key_and_excludes_ineligible_content(monkeypatch):
    session = QuerySession()
    values = iter([0.5, 0.25])
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: next(values))

    circle, total, index = asyncio.run(
        _get_feed(
            session,
            "new",
            user_id=12,
            exclude_ids=[7, 8],
        )
    )

    assert circle is session.circle
    assert (total, index) == (1, 0)
    query = session.statements[0]
    assert "videocircles.status = 'approved'" in query
    assert "videocircles.is_moderated IS true" in query
    assert "users.is_blocked IS true" in query
    assert "videocircles.author_id != 12" in query
    assert "view_records.user_id = 12" in query
    assert "videocircles.id NOT IN (7, 8)" in query
    assert "videocircles.random_key >= 0.25" in query
    assert "ORDER BY videocircles.random_key, videocircles.id" in query
    assert "ORDER BY random()" not in query
    assert "LIMIT 1" in query


def test_popular_feed_excludes_history_without_losing_popularity_sort():
    session = QuerySession()

    asyncio.run(
        _get_feed(
            session,
            "popular",
            user_id=12,
            exclude_ids=[7],
        )
    )

    query = session.statements[0]
    assert "view_records.user_id = 12" in query
    assert "videocircles.author_id != 12" in query
    assert "videocircles.id NOT IN (7)" in query
    assert (
        "ORDER BY videocircles.views DESC, videocircles.likes DESC, "
        "videocircles.id DESC"
    ) in query


def test_random_feed_empty_query_returns_none_and_explicit_refresh_bypasses_history(
    monkeypatch,
):
    empty_session = QuerySession()
    empty_session.circle = None
    values = iter([0.5, 0.25])
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: next(values))

    circle, total, _ = asyncio.run(
        _get_feed(empty_session, "new", user_id=12, exclude_ids=[])
    )

    assert circle is None
    assert total == 0
    assert "view_records.user_id = 12" in empty_session.statements[0]

    refresh_session = QuerySession()
    values = iter([0.5, 0.25])
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: next(values))
    asyncio.run(
        _get_feed(
            refresh_session,
            "new",
            user_id=12,
            exclude_ids=[],
            allow_seen=True,
        )
    )
    assert "view_records.user_id = 12" not in refresh_session.statements[0]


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
def test_feed_entry_with_only_viewed_publications_replays_video_without_reward(
    monkeypatch,
    is_admin,
    author_id,
):
    from app.handlers import feed as feed_handlers

    database = NavigationDatabase([_navigation_circle(10, author_id=author_id)])
    database.viewed.add(10)
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    monkeypatch.setenv("ADMIN_IDS", "123" if is_admin else "")
    state = FakeState()
    message = FakeMessage()

    asyncio.run(show_feed_from_keyboard(message, state))

    assert message.video_notes[-1]["video_note"] == "file-10"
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

    database = NavigationDatabase([_navigation_circle(10, author_id=12)])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    monkeypatch.setenv("ADMIN_IDS", "123")
    state = FakeState()
    message = FakeMessage()

    asyncio.run(show_feed_from_keyboard(message, state))

    assert message.video_notes[-1]["video_note"] == "file-10"


def test_explicit_feed_refresh_prefers_unseen_publications(monkeypatch):
    from app.handlers import feed as feed_handlers

    database = NavigationDatabase([
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    database.viewed.add(10)
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    state = FakeState()
    message = FakeMessage()

    async def record_unique_view(_session, _user, circle):
        if circle.id in database.viewed:
            return False
        database.viewed.add(circle.id)
        database.view_insert_count += 1
        return True

    monkeypatch.setattr(feed_handlers, "_record_unique_view", record_unique_view)

    asyncio.run(show_feed_from_keyboard(message, state))

    assert message.video_notes[-1]["video_note"] == "file-11"
    assert database.view_insert_count == 1
    assert database.viewed == {10, 11}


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


def test_exhausted_feed_offers_an_explicit_refresh_without_clearing_history():
    callbacks = [
        button.callback_data
        for row in _feed_exhausted_keyboard("popular").inline_keyboard
        for button in row
    ]
    assert "feed:refresh:popular" in callbacks
    assert "feed:popular" in callbacks


def test_favorite_open_uses_the_selected_publication_not_first_unseen(monkeypatch):
    from app.handlers import feed as feed_handlers

    database = NavigationDatabase([
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    state = FakeState()
    message = FakeMessage()

    async def record_unique_view(_session, _user, circle):
        database.viewed.add(circle.id)
        database.view_insert_count += 1
        return True

    monkeypatch.setattr(feed_handlers, "_record_unique_view", record_unique_view)

    shown = asyncio.run(
        _render_feed(
            message,
            123,
            "favorites",
            0,
            state=state,
            reset_session=True,
            requested_circle_id=11,
        )
    )

    assert shown
    assert message.video_notes[-1]["video_note"] == "file-11"
    assert state.data["feed_sequence"] == [11]
    assert state.data["feed_cursor"] == 0


def test_random_selection_has_no_duplicate_session_ids_and_navigation_returns_history(
    monkeypatch,
):
    from app.handlers import feed as feed_handlers

    database = NavigationDatabase([
        _navigation_circle(1, author_id=12),
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)
    rewards = []

    async def record_unique_view(_session, _user, circle):
        if circle.id in database.viewed:
            return False
        database.viewed.add(circle.id)
        database.view_insert_count += 1
        rewards.append(circle.id)
        return True

    monkeypatch.setattr(feed_handlers, "_record_unique_view", record_unique_view)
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
    assert message.video_notes[-1]["video_note"] == "file-10"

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
    assert message.video_notes[-1]["video_note"] == "file-11"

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
    assert message.video_notes[-1]["video_note"] == "file-10"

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
    assert message.video_notes[-1]["video_note"] == "file-11"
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

    assert database.viewed == {10, 11}
    assert database.view_insert_count == 2
    assert len(rewards) == 2
    assert len(message.video_notes) == 4
    assert message.deleted == []


def test_concurrent_next_requests_are_serialized_by_user_feed_lock(monkeypatch):
    from app.handlers import feed as feed_handlers

    database = NavigationDatabase([
        _navigation_circle(10),
        _navigation_circle(11),
    ])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)

    async def record_unique_view(_session, _user, circle):
        if circle.id in database.viewed:
            return False
        database.viewed.add(circle.id)
        database.view_insert_count += 1
        return True

    monkeypatch.setattr(feed_handlers, "_record_unique_view", record_unique_view)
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
    assert database.view_insert_count == 2


def test_explicit_refresh_can_start_new_cycle_without_deleting_view_records(monkeypatch):
    from app.handlers import feed as feed_handlers

    database = NavigationDatabase([_navigation_circle(10)])
    database.viewed.add(10)
    database.view_insert_count = 1
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", database.session)
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)

    async def record_unique_view(_session, _user, circle):
        if circle.id in database.viewed:
            return False
        database.viewed.add(circle.id)
        database.view_insert_count += 1
        return True

    monkeypatch.setattr(feed_handlers, "_record_unique_view", record_unique_view)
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

    assert state.data["feed_allow_seen"] is True
    assert message.video_notes[-1]["video_note"] == "file-10"
    assert database.viewed == {10}
    assert database.view_insert_count == 1
    assert state.data["feed_sequence"] == [10]


def test_publication_metadata_supports_optional_title_and_description():
    assert _parse_metadata("Подробности о кружке") == (None, "Подробности о кружке")
    assert _parse_metadata(
        "Заголовок: Зимний день\nОписание: Прогулка в парке"
    ) == ("Зимний день", "Прогулка в парке")
    assert _parse_metadata("x" * 513) is None


def test_publish_keyboard_offers_category_selection():
    keyboard = _publish_keyboard()
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert len(CONTENT_CATEGORIES) == 6
    assert "publish:category:animals" in callbacks
    assert all(len(value.encode("utf-8")) <= 64 for value in callbacks)
    assert "publish:price:free" in callbacks
    assert "publish:price:custom" in callbacks
    assert "комиссия платформы — 20%" in _publish_prompt("Разное", 500)
    assert "комиссия платформы" not in _publish_prompt("Разное", 0)


def test_receive_video_saves_selected_content_metadata(monkeypatch):
    from app.handlers import publish as publish_handlers

    saved_circles = []
    user = SimpleNamespace(id=12)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _query):
            return user

        def add(self, circle):
            saved_circles.append(circle)

        async def commit(self):
            return None

    class State:
        cleared = False

        async def get_data(self):
            return {
                "publish_title": "Зимний день",
                "publish_description": "Прогулка в парке",
                "publish_category": "Животные",
            }

        async def clear(self):
            self.cleared = True

    class Message:
        from_user = SimpleNamespace(id=123)
        video_note = SimpleNamespace(file_id="telegram-file-id")
        response = None

        async def answer(self, text, **kwargs):
            self.response = (text, kwargs)

    monkeypatch.setattr(publish_handlers, "AsyncSessionLocal", Session)
    state = State()
    message = Message()

    asyncio.run(publish_handlers.receive_video(message, state))

    assert len(saved_circles) == 1
    circle = saved_circles[0]
    assert (circle.title, circle.description, circle.category) == (
        "Зимний день",
        "Прогулка в парке",
        "Животные",
    )
    assert circle.status == "pending"
    assert not circle.is_moderated
    assert state.cleared


def test_receive_video_saves_paid_price_selected_by_author(monkeypatch):
    from app.handlers import publish as publish_handlers

    saved_circles = []
    user = SimpleNamespace(id=12)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _query):
            return user

        def add(self, circle):
            saved_circles.append(circle)

        async def commit(self):
            return None

    class State:
        async def get_data(self):
            return {
                "publish_category": "Юмор",
                "publish_is_paid": True,
                "publish_price": 375,
            }

        async def clear(self):
            return None

    class Message:
        from_user = SimpleNamespace(id=123)
        video_note = SimpleNamespace(file_id="telegram-file-id")

        async def answer(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(publish_handlers, "AsyncSessionLocal", Session)
    asyncio.run(publish_handlers.receive_video(Message(), State()))

    assert len(saved_circles) == 1
    assert saved_circles[0].is_paid
    assert saved_circles[0].price == 375
    assert saved_circles[0].status == "pending"


def test_publish_price_selection_and_custom_price_validation():
    from app.handlers import publish as publish_handlers

    class PromptMessage:
        edits = []

        async def edit_text(self, text, **kwargs):
            self.edits.append((text, kwargs))

        async def answer(self, *_args, **_kwargs):
            return SimpleNamespace(message_id=99)

    class Callback:
        data = "publish:price:500"
        message = PromptMessage()
        answers = []

        async def answer(self, *args, **_kwargs):
            self.answers.append(args)

    state = FakeState(
        {"publish_category": "Юмор"},
        PublishCircle.waiting_for_video.state,
    )
    callback = Callback()
    asyncio.run(select_price(callback, state))
    assert state.data["publish_is_paid"] is True
    assert state.data["publish_price"] == 500
    assert "500 Circles Coin" in callback.message.edits[-1][0]

    callback.data = "publish:price:custom"
    asyncio.run(select_price(callback, state))
    assert state.current_state == PublishCustomPrice.waiting_for_price.state

    class PriceMessage:
        text = "375"
        response = None

        async def answer(self, text, **kwargs):
            self.response = (text, kwargs)

    message = PriceMessage()
    asyncio.run(receive_custom_price(message, state))
    assert state.data["publish_is_paid"] is True
    assert state.data["publish_price"] == 375
    assert state.current_state == PublishCircle.waiting_for_video.state

    message.text = "0"
    asyncio.run(receive_custom_price(message, state))
    assert state.data["publish_price"] == 375
    assert "от 1" in message.response[0]


def _paid_circle(**overrides):
    values = {
        "id": 31,
        "author_id": 90,
        "file_id": "private-video-file-id",
        "title": "<Paid title>",
        "description": "Description & details",
        "category": "Музыка",
        "status": "approved",
        "is_moderated": True,
        "is_paid": True,
        "price": 250,
        "views": 10,
        "likes": 2,
        "dislikes": 0,
        "earnings": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_paid_preview_displays_escaped_metadata_and_never_sends_video():
    circle = _paid_circle()
    message = FakeMessage()
    state = FakeState()

    asyncio.run(
        _send_paid_preview(
            message,
            circle,
            index=2,
            mode="new",
            state=state,
            balance=100,
            charge_amount=1,
        )
    )

    assert not message.video_notes
    text, kwargs = message.texts[0]
    assert "&lt;Paid title&gt;" in text
    assert "Description &amp; details" in text
    assert "250 Circles Coin" in text
    callbacks = [
        button.callback_data
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    ]
    assert "purchase:31" in callbacks
    assert "complain:31:2" in callbacks
    assert state.data["feed_paywall_circle_id"] == 31


def test_render_feed_hides_paid_video_without_access_and_shows_it_with_access(monkeypatch):
    from app.handlers import feed as feed_handlers
    from app.services import economy

    user = SimpleNamespace(id=12, balance=100)
    circle = _paid_circle(author_id=99)
    feed_render_session = FeedRenderSession(user, circle)
    monkeypatch.setattr(
        feed_handlers,
        "AsyncSessionLocal",
        lambda: feed_render_session,
    )
    monkeypatch.setattr("app.handlers.feed.random.random", lambda: 0.5)

    message = FakeMessage()
    state = FakeState()
    monkeypatch.setattr(economy, "has_videocircle_access", lambda *_args: _async(False))
    rendered = asyncio.run(
        _render_feed(message, 123, "new", 0, state=state)
    )
    assert rendered
    assert not message.video_notes
    assert message.texts
    assert not any("INSERT INTO view_records" in sql for sql in feed_render_session.statements)

    message = FakeMessage()
    state = FakeState()
    feed_render_session = FeedRenderSession(user, circle)
    monkeypatch.setattr(
        feed_handlers,
        "AsyncSessionLocal",
        lambda: feed_render_session,
    )
    monkeypatch.setattr(economy, "has_videocircle_access", lambda *_args: _async(True))
    rendered = asyncio.run(
        _render_feed(message, 123, "new", 0, state=state)
    )
    assert rendered
    assert message.video_notes[0]["video_note"] == circle.file_id
    assert any("Списано за просмотр" in text and "Осталось" in text for text, _ in message.texts)
    assert any("INSERT INTO view_records" in sql for sql in feed_render_session.statements)


def test_unique_view_insert_only_rewards_and_increments_on_first_conflict_winner(monkeypatch):
    from app.services import economy

    user = SimpleNamespace(id=12)
    author = SimpleNamespace(id=90, balance=0, xp=99, level=1)
    circle = _paid_circle(
        author_id=author.id,
        views=4,
        earnings=7,
    )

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

    rewards = []

    async def award(*args, **kwargs):
        rewards.append((args, kwargs))

    monkeypatch.setattr(economy, "change_balance", award)
    session = AtomicViewSession()

    first = asyncio.run(_record_unique_view(session, user, circle))
    duplicate = asyncio.run(_record_unique_view(session, user, circle))

    assert first is True
    assert duplicate is False
    assert circle.views == 5
    assert circle.earnings == 7
    assert author.xp == 100
    assert author.level == 2
    assert len(rewards) == 1
    assert rewards[0][1]["idempotency_key"] == "view:31:12"
    inserts = [sql for sql in session.statements if "INSERT INTO view_records" in sql]
    assert len(inserts) == 2
    assert all("ON CONFLICT (user_id, videocircle_id) DO NOTHING" in sql for sql in inserts)
    assert sum("UPDATE videocircles" in sql for sql in session.statements) == 1


def test_free_circle_keeps_first_unique_view_reward_behavior(monkeypatch):
    from app.services import economy

    user = SimpleNamespace(id=12)
    author = SimpleNamespace(id=90, balance=0, xp=0, level=1)
    circle = _paid_circle(
        author_id=author.id,
        is_paid=False,
        price=0,
        views=0,
        earnings=0,
    )

    class InsertResult:
        def scalar_one_or_none(self):
            return 7

    class Session:
        statements = []

        async def execute(self, _statement):
            self.statements.append(str(_statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )))
            return InsertResult()

        async def scalar(self, _statement):
            return author

    rewards = []

    async def award(*args, **kwargs):
        rewards.append((args, kwargs))

    monkeypatch.setattr(economy, "change_balance", award)

    assert asyncio.run(_record_unique_view(Session(), user, circle))
    assert circle.views == 1
    assert any(
        "earnings=(videocircles.earnings + 1)" in statement
        for statement in Session.statements
    )
    assert author.xp == 1
    assert len(rewards) == 1


def test_author_self_view_does_not_increase_earnings_or_reward(monkeypatch):
    author = SimpleNamespace(id=90, balance=0, xp=12, level=1)
    circle = _paid_circle(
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


def _async(value):
    async def result(*_args, **_kwargs):
        return value

    return result()


def test_purchase_callback_charges_through_service_then_renders_video(monkeypatch):
    from app.handlers import feed as feed_handlers
    from app.services import economy

    buyer = SimpleNamespace(id=12, balance=500)
    circle = _paid_circle()
    session = PurchaseSession([buyer, circle, None, None])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", lambda: session)
    purchase_calls = []
    monkeypatch.setattr(
        economy,
        "has_videocircle_access",
        lambda *_args: _async(False),
    )

    async def purchase(_session, _buyer, circle_id):
        purchase_calls.append(circle_id)
        return SimpleNamespace(id=1), True

    monkeypatch.setattr(economy, "purchase_videocircle", purchase)
    state = FakeState({
        "feed_paywall_circle_id": circle.id,
        "feed_index": 0,
        "feed_mode": "new",
        "feed_details_message_id": 456,
    })

    class Callback:
        data = "purchase:31"
        from_user = SimpleNamespace(id=123)
        message = FakeMessage()
        answer_text = None
        answer_alert = None

        async def answer(self, text=None, show_alert=False):
            self.answer_text = text
            self.answer_alert = show_alert

    callback = Callback()
    asyncio.run(purchase_circle(callback, state))

    assert purchase_calls == [circle.id]
    assert session.committed
    assert callback.message.video_notes[0]["video_note"] == circle.file_id
    assert callback.message.deleted == []  # The preview stays in the chat after unlocking.
    assert callback.answer_text == "Доступ открыт"
    assert state.data["feed_paywall_circle_id"] is None


def test_purchase_callback_rejects_forged_ids_and_failed_purchase(monkeypatch):
    from app.handlers import feed as feed_handlers
    from app.services import economy

    calls = []

    class Callback:
        data = "purchase:31"
        from_user = SimpleNamespace(id=123)
        message = FakeMessage()
        answer_text = None
        answer_alert = False

        async def answer(self, text=None, show_alert=False):
            self.answer_text = text
            self.answer_alert = show_alert

    callback = Callback()
    state = FakeState({"feed_paywall_circle_id": 999})
    asyncio.run(purchase_circle(callback, state))
    assert callback.answer_alert
    assert not callback.message.video_notes

    buyer = SimpleNamespace(id=12, balance=0)
    circle = _paid_circle()
    session = PurchaseSession([buyer, circle, None])
    monkeypatch.setattr(feed_handlers, "AsyncSessionLocal", lambda: session)

    async def no_access(*_args):
        return False

    async def reject_purchase(*_args):
        calls.append("purchase")
        raise ValueError("Недостаточно Circles Coin")

    monkeypatch.setattr(economy, "has_videocircle_access", no_access)
    monkeypatch.setattr(economy, "purchase_videocircle", reject_purchase)
    callback = Callback()
    state = FakeState({"feed_paywall_circle_id": circle.id})
    asyncio.run(purchase_circle(callback, state))

    assert calls == ["purchase"]
    assert session.rolled_back
    assert not callback.message.video_notes
    assert callback.answer_alert
    assert callback.answer_text == "Недостаточно Circles Coin"
