from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import marketplace


class ContactSession:
    def __init__(self, values):
        self.values = list(values)
        self.scalar_calls = 0

    async def scalar(self, _statement):
        self.scalar_calls += 1
        return self.values.pop(0)


def _profile(*, hidden=False, contact_enabled=False):
    return SimpleNamespace(
        moderation_status="approved",
        has_approved_version=True,
        is_hidden=hidden,
        allow_contact_purchase=contact_enabled,
    )


@pytest.mark.asyncio
async def test_existing_contact_purchase_stays_available_when_new_purchases_are_disabled(
    monkeypatch,
):
    monkeypatch.setenv("ADMIN_IDS", "9000")
    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(
        id=2,
        telegram_id=2000,
        is_blocked=False,
        is_anonymous=False,
        referrer_id=None,
    )
    existing = SimpleNamespace(username="saved_username", amount=10)
    session = ContactSession([_profile(contact_enabled=False), existing])

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)

    purchase, username, created = await marketplace.purchase_contact(
        session,
        buyer,
        author.id,
    )

    assert purchase is existing
    assert username == "saved_username"
    assert created is False
    assert session.scalar_calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_blocked", "is_anonymous", "is_hidden", "admin_ids"),
    [
        (True, False, False, ""),
        (False, True, False, ""),
        (False, False, True, ""),
        (False, False, False, "2000"),
    ],
)
async def test_old_contact_purchase_cannot_bypass_author_privacy(
    monkeypatch,
    is_blocked,
    is_anonymous,
    is_hidden,
    admin_ids,
):
    monkeypatch.setenv("ADMIN_IDS", admin_ids)
    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(
        id=2,
        telegram_id=2000,
        is_blocked=is_blocked,
        is_anonymous=is_anonymous,
        referrer_id=None,
    )
    session = ContactSession([_profile(hidden=is_hidden, contact_enabled=True)])

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)
    change_balance = AsyncMock()
    monkeypatch.setattr(marketplace, "change_balance", change_balance)

    with pytest.raises(ValueError, match="Автор скрыл Telegram-контакт"):
        await marketplace.purchase_contact(session, buyer, author.id)

    assert session.scalar_calls == 1
    change_balance.assert_not_awaited()
