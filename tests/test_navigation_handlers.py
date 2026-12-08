from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import feed, premium
from app.utils.ui import BALANCE_BUTTON_TEXT, FEED_BUTTON_TEXT, main_menu


@pytest.mark.asyncio
async def test_visible_feed_menu_button_is_handled(monkeypatch):
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
    )
    state = object()
    render_feed = AsyncMock(return_value=True)
    monkeypatch.setattr(feed, "_render_feed", render_feed)

    await feed.show_feed_from_keyboard(message, state)

    menu_labels = {
        button.text
        for row in main_menu().keyboard
        for button in row
    }
    assert FEED_BUTTON_TEXT in menu_labels
    assert FEED_BUTTON_TEXT in feed.FEED_BUTTON_LABELS
    render_feed.assert_awaited_once_with(
        message,
        123,
        "new",
        0,
        state=state,
        reset_session=True,
        allow_seen=True,
    )


@pytest.mark.asyncio
async def test_visible_balance_menu_button_opens_balance(monkeypatch):
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=123),
        answer=AsyncMock(),
    )
    state = object()
    monkeypatch.setattr(
        "app.handlers.feed.clear_feed_messages",
        AsyncMock(),
    )
    monkeypatch.setattr(
        premium,
        "_load_balance",
        AsyncMock(return_value=(2500, [])),
    )

    await premium.balance_from_keyboard(message, state)

    menu_labels = {
        button.text
        for row in main_menu().keyboard
        for button in row
    }
    assert BALANCE_BUTTON_TEXT in menu_labels
    message.answer.assert_awaited_once()
    text = message.answer.await_args.args[0]
    assert "2.5K Circles Coin" in text
    assert "Операций пока нет." in text


def test_balance_history_escapes_transaction_descriptions():
    transaction = SimpleNamespace(
        amount=-1200,
        description="<script>",
        type="purchase",
    )

    text = premium._balance_text(0, [transaction])

    assert "−1.2K CC" in text
    assert "&lt;script&gt;" in text
    assert "<script>" not in text
