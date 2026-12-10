from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import bundles


class FakeSession:
    def __init__(self, values):
        self.values = list(values)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def scalar(self, _statement):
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

    if expected_available:
        callback.message.answer_video_note.assert_awaited_once_with("telegram-file-id")
        callback.message.answer.assert_awaited_once()
        callback.answer.assert_awaited_once_with()
    else:
        callback.message.answer_video_note.assert_not_awaited()
        callback.message.answer.assert_not_awaited()
        callback.answer.assert_awaited_once_with(
            "Этот кружок больше недоступен после проверки модерацией.",
            show_alert=True,
        )
