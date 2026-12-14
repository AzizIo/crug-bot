from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql

from app.handlers import bundles
from app.services.bundles import MAX_BUNDLE_PRICE, validate_bundle_price


class FakeSession:
    def __init__(self, values):
        self.values = list(values)
        self.statements = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def scalar(self, statement):
        self.statements.append(statement)
        return self.values.pop(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("circle_id", "available_circle", "expected_available"),
    [
        (12, SimpleNamespace(id=12), True),
        (12, None, False),
        (None, None, False),
    ],
)
async def test_open_purchased_item_requires_original_circle_to_remain_approved(
    monkeypatch,
    circle_id,
    available_circle,
    expected_available,
):
    buyer = SimpleNamespace(id=1)
    purchase = SimpleNamespace(id=55, buyer_id=1, author_id=2)
    item = SimpleNamespace(
        videocircle_id=circle_id,
        file_id="telegram-file-id",
        title="Saved title",
        description="Saved description",
    )
    values = [buyer, purchase, item]
    if circle_id is not None:
        values.append(available_circle)
    session = FakeSession(values)
    monkeypatch.setattr(bundles, "AsyncSessionLocal", lambda: session)

    callback = SimpleNamespace(
        data="author_bundle:open-item:55:0",
        from_user=SimpleNamespace(id=123),
        message=SimpleNamespace(
            answer_video_note=AsyncMock(),
            answer=AsyncMock(),
        ),
        answer=AsyncMock(),
    )

    await bundles.open_purchased_item(callback)

    if circle_id is not None:
        circle_query = next(
            statement for statement in session.statements
            if "videocircles" in str(statement).lower()
        )
        sql = str(
            circle_query.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        assert "videocircles.status = 'approved'" in sql
        assert "videocircles.is_moderated IS true" in sql
        assert "users.is_blocked IS true" in sql

    if expected_available:
        callback.message.answer_video_note.assert_awaited_once_with(
            "telegram-file-id",
            protect_content=True,
        )
        callback.message.answer.assert_awaited_once()
        callback.answer.assert_awaited_once_with()
    else:
        callback.message.answer_video_note.assert_not_awaited()
        callback.message.answer.assert_not_awaited()
        callback.answer.assert_awaited_once_with(
            "Этот кружок больше недоступен после проверки модерацией.",
            show_alert=True,
        )



@pytest.mark.asyncio
async def test_owned_bundle_screen_does_not_promise_disabled_creator_payouts(monkeypatch):
    from app.handlers import bundles

    user = SimpleNamespace(id=1)
    bundle = SimpleNamespace(id=5, price=25, is_active=True)

    class Session:
        scalar_calls = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return user if self.scalar_calls == 1 else 0

        async def commit(self):
            return None

    async def get_bundle(_session, _author_id):
        return bundle, [SimpleNamespace(id=10)]

    monkeypatch.setattr(bundles, "AsyncSessionLocal", Session)
    monkeypatch.setattr(bundles, "get_or_create_full_author_bundle", get_bundle)
    message = SimpleNamespace(answer=AsyncMock())

    await bundles._show_owned_bundle(message, telegram_id=123)

    text = message.answer.await_args.args[0]
    assert "автору начисляется 40%" in text.lower()
    assert "отдельном балансе stars" in text.lower()
    assert "вывод stars — вручную после заявки" in text.lower()
    assert "выплаты авторам за наборы сейчас отключены" not in text.lower()
    assert "просмотр кружка стоит 2 cc" in text.lower()



@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, 0),
        (2_147_483_647, 2_147_483_647),
        (-1, None),
        (2_147_483_648, None),
        (True, None),
        (1.5, None),
    ],
)
def test_bundle_price_matches_profile_integer_range(value, expected):
    if expected is None:
        with pytest.raises(ValueError):
            validate_bundle_price(value)
    else:
        assert validate_bundle_price(value) == expected

    assert MAX_BUNDLE_PRICE == 2_147_483_647


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", 1),
        ("2147483647", 2_147_483_647),
        ("0", None),
        ("2147483648", None),
        ("²", None),
        ("1" * 11, None),
    ],
)
def test_bundle_database_ids_are_bounded(value, expected):
    assert bundles._id(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0", 0),
        ("2147483647", 2_147_483_647),
        ("2147483648", None),
        ("²", None),
        ("1" * 11, None),
    ],
)
def test_bundle_offsets_are_bounded(value, expected):
    assert bundles._offset(value) == expected



@pytest.mark.asyncio
async def test_public_bundle_route_rejects_oversized_offset_before_database_access(monkeypatch):
    def fail_if_database_is_opened():
        pytest.fail("Invalid offset must be rejected before database access")

    monkeypatch.setattr(bundles, "AsyncSessionLocal", fail_if_database_is_opened)
    callback = SimpleNamespace(
        data="author_bundle:public:123:2147483648",
        answer=AsyncMock(),
    )

    await bundles.show_public_bundles(callback)

    callback.answer.assert_awaited_once_with("Автор не найден", show_alert=True)


@pytest.mark.asyncio
async def test_bundle_purchase_history_rejects_oversized_page_before_database_access(monkeypatch):
    def fail_if_database_is_opened():
        pytest.fail("Invalid page must be rejected before database access")

    monkeypatch.setattr(bundles, "AsyncSessionLocal", fail_if_database_is_opened)
    callback = SimpleNamespace(
        data="author_bundle:purchases:page:2147483648",
        answer=AsyncMock(),
    )

    await bundles.show_bundle_purchases_page(callback)

    callback.answer.assert_awaited_once_with("Некорректная страница", show_alert=True)
