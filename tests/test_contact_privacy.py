from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import marketplace



@pytest.mark.asyncio
@pytest.mark.parametrize("created", [True, False])
async def test_successful_contact_purchase_reveals_author_username_and_link(monkeypatch, created):
    from app.handlers import profiles

    buyer = SimpleNamespace(
        id=1,
        telegram_id=1001,
        balance=70,
        is_blocked=False,
        is_anonymous=False,
    )
    author = SimpleNamespace(
        id=2,
        telegram_id=2002,
        username="public_author",
        is_blocked=False,
        is_anonymous=False,
    )
    purchase = SimpleNamespace(amount=30)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def __init__(self):
            self.values = [buyer, author]

        async def scalar(self, _statement):
            return self.values.pop(0)

        async def commit(self):
            return None

        async def rollback(self):
            return None

    monkeypatch.setenv("ADMIN_IDS", "")
    monkeypatch.setattr(profiles, "AsyncSessionLocal", Session)
    purchase_contact = AsyncMock(return_value=(purchase, "public_author", created))
    monkeypatch.setattr(profiles, "purchase_contact", purchase_contact)

    message = SimpleNamespace(answer=AsyncMock())
    callback = SimpleNamespace(
        data="contact_buy:2",
        from_user=SimpleNamespace(id=1001),
        message=message,
        answer=AsyncMock(),
    )

    await profiles.buy_contact(callback)

    purchase_contact.assert_awaited_once()
    text = message.answer.await_args.args[0]
    assert "@public_author" in text
    assert "https://t.me/public_author" in text
    if created:
        assert "Списано: <b>30</b> CC" in text
        assert "70" in text
    else:
        assert "Повторное списание не требуется" in text
        assert "Списано:" not in text
    callback.answer.assert_awaited_once_with("Контакт открыт")


class ContactSession:
    def __init__(self, values):
        self.values = list(values)
        self.scalar_calls = 0
        self.added = []

    def add(self, value):
        self.added.append(value)

    async def flush(self):
        return None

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
        username="current_username",
        is_blocked=False,
        is_anonymous=False,
        referrer_id=None,
    )
    existing = SimpleNamespace(username="old_username", amount=10)
    session = ContactSession([_profile(hidden=True, contact_enabled=False), existing])

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)

    purchase, username, created = await marketplace.purchase_contact(
        session,
        buyer,
        author.id,
    )

    assert purchase is existing
    assert username == "current_username"
    assert existing.username == "current_username"
    assert created is False
    assert session.scalar_calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_blocked", "admin_ids"),
    [
        (True, ""),
        (False, "2000"),
    ],
)
async def test_contact_purchase_rejects_blocked_and_admin_authors(
    monkeypatch,
    is_blocked,
    admin_ids,
):
    monkeypatch.setenv("ADMIN_IDS", admin_ids)
    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(
        id=2,
        telegram_id=2000,
        is_blocked=is_blocked,
        is_anonymous=False,
        username="public_author",
        referrer_id=None,
    )
    session = ContactSession([_profile(hidden=True, contact_enabled=True)])

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)
    change_balance = AsyncMock()
    monkeypatch.setattr(marketplace, "change_balance", change_balance)

    with pytest.raises(ValueError, match="Контакт этого автора недоступен для покупки"):
        await marketplace.purchase_contact(session, buyer, author.id)

    assert session.scalar_calls == 1
    change_balance.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("is_anonymous", "is_hidden"), [(False, True), (True, False), (True, True)])
async def test_contact_sale_is_independent_from_profile_visibility_and_feed_anonymity(
    monkeypatch,
    is_anonymous,
    is_hidden,
):
    monkeypatch.setenv("ADMIN_IDS", "")
    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(
        id=2,
        telegram_id=2000,
        username="public_author",
        is_blocked=False,
        is_anonymous=is_anonymous,
        referrer_id=None,
    )
    profile = _profile(hidden=is_hidden, contact_enabled=True)
    session = ContactSession([profile, None, None])

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)
    change_balance = AsyncMock()
    monkeypatch.setattr(marketplace, "change_balance", change_balance)

    purchase, username, created = await marketplace.purchase_contact(
        session, buyer, author.id
    )

    assert created is True
    assert username == "public_author"
    assert purchase.username == "public_author"
    change_balance.assert_awaited_once()


@pytest.mark.asyncio
async def test_new_contact_purchase_is_rejected_when_author_opted_out(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "")
    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(
        id=2,
        telegram_id=2000,
        username="public_author",
        is_blocked=False,
        is_anonymous=False,
        referrer_id=None,
    )
    session = ContactSession([_profile(hidden=True, contact_enabled=False), None])

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)
    change_balance = AsyncMock()
    monkeypatch.setattr(marketplace, "change_balance", change_balance)

    with pytest.raises(ValueError, match="Автор запретил платное раскрытие контакта"):
        await marketplace.purchase_contact(session, buyer, author.id)

    assert session.scalar_calls == 2
    change_balance.assert_not_awaited()


def test_contact_price_is_fixed_at_30_cc(monkeypatch):
    monkeypatch.setenv("CONTACT_MINIMUM_CC", "10")

    assert marketplace.contact_minimum_cc() == 30


@pytest.mark.asyncio
async def test_contact_purchase_does_not_require_buyer_creator_profile(monkeypatch):
    monkeypatch.delenv("CONTACT_MINIMUM_CC", raising=False)
    monkeypatch.setenv("ADMIN_IDS", "")

    buyer = SimpleNamespace(id=1, balance=100)
    author = SimpleNamespace(
        id=2,
        telegram_id=2000,
        username="public_author",
        is_blocked=False,
        is_anonymous=False,
    )

    class Session:
        def __init__(self):
            self.values = [_profile(contact_enabled=True), None, None]
            self.added = []
            self.scalar_calls = 0

        async def scalar(self, _statement):
            self.scalar_calls += 1
            return self.values.pop(0)

        def add(self, value):
            self.added.append(value)

        async def flush(self):
            return None

    session = Session()

    async def lock_users(_session, *_ids):
        return {buyer.id: buyer, author.id: author}

    change_balance = AsyncMock()
    monkeypatch.setattr(marketplace, "_lock_marketplace_users", lock_users)
    monkeypatch.setattr(marketplace, "change_balance", change_balance)

    purchase, username, created = await marketplace.purchase_contact(
        session,
        buyer,
        author.id,
    )

    assert created is True
    assert username == "public_author"
    assert purchase.amount == 30
    assert purchase.buyer_id == buyer.id
    assert purchase.author_id == author.id
    assert session.scalar_calls == 3  # author profile + prior purchase + idempotency key
    change_balance.assert_awaited_once()
    assert change_balance.await_args.args[2] == -30
