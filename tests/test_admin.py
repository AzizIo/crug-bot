from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.handlers import admin
from app.handlers.states import AdminBalanceChange
from app.models.payment import Payment
from app.models.user import User
from app.models.videocircle import VideoCircle


class FakeState:
    def __init__(self, data):
        self.data = data
        self.state = AdminBalanceChange.waiting_for_reason

    async def get_data(self):
        return self.data

    async def clear(self):
        self.data = {}

    async def set_state(self, state):
        self.state = state


class FakeSession:
    def __init__(self, user, payment=None):
        self.user = user
        self.payment = payment
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def scalar(self, statement):
        model = statement.column_descriptions[0]["entity"]
        if model is Payment:
            return self.payment
        if model is User:
            return self.user
        return None

    async def commit(self):
        self.committed = True


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("12345", ("telegram_id", 12345)),
        ("@Nova_User", ("username", "nova_user")),
        ("Nova_User", ("username", "nova_user")),
        ("", None),
        ("0", None),
        ("999999999999999999999999", None),
        ("two words", None),
    ],
)
def test_parse_admin_user_query(query, expected):
    assert admin._parse_admin_user_query(query) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", 1),
        (" 250 ", 250),
        ("0", None),
        ("1000001", 1_000_001),
        ("9223372036854775807", 9_223_372_036_854_775_807),
        ("9223372036854775808", None),
        ("9" * 20, None),
        ("-1", None),
        ("1.5", None),
    ],
)
def test_parse_balance_amount(value, expected):
    assert admin._parse_balance_amount(value) == expected


@pytest.mark.parametrize(
    ("value", "allow_zero", "expected"),
    [
        ("1", False, 1),
        ("0", False, None),
        ("0", True, 0),
        ("00025", True, 25),
        ("2147483647", False, 2_147_483_647),
        ("2147483648", False, None),
        ("99999999999", False, None),
        ("²", False, None),
        ("٢", False, None),
        ("", False, None),
        (" 1", False, None),
        ("+1", False, None),
    ],
)
def test_parse_admin_callback_int(value, allow_zero, expected):
    assert admin._parse_admin_callback_int(value, allow_zero=allow_zero) == expected


def test_admin_ids_ignore_malformed_environment_values(monkeypatch):
    monkeypatch.setenv(
        "ADMIN_IDS",
        "42,900000001,²,9223372036854775808,-1,,",
    )
    assert admin._admin_ids() == {42, 900000001}


@pytest.mark.asyncio
async def test_admin_bulk_done_finalizes_one_campaign_for_the_import_batch(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    finalize = AsyncMock(return_value=(901, 100))
    monkeypatch.setattr(admin, "_finalize_admin_circle_import", finalize)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        data="admin:bulk_done",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    state = FakeState({})

    await admin.admin_callbacks(callback, state)

    finalize.assert_awaited_once_with()
    assert state.data == {}
    text_arg = callback.message.edit_text.await_args.args[0]
    assert "одна рассылка" in text_arg
    assert "100 кружков" in text_arg
    assert "1 бесплатный просмотр" in text_arg
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_admin_star_pricing_hides_annual_premium_and_rejects_annual_override(monkeypatch):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    from app.services.star_pricing import DEFAULT_STAR_PRICES, COIN_PACKS

    monkeypatch.setattr(admin, "AsyncSessionLocal", Session)
    monkeypatch.setattr(admin, "get_star_prices", AsyncMock(return_value=DEFAULT_STAR_PRICES))
    monkeypatch.setattr(admin, "get_coin_pack_amounts", AsyncMock(return_value=COIN_PACKS))
    callback = SimpleNamespace(
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )

    await admin._show_star_pricing(callback)

    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    callbacks = [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]
    assert "admin:star_price:premium_month" in callbacks
    assert "admin:star_price:premium_year" not in callbacks

    monkeypatch.setenv("ADMIN_IDS", "42")
    forged = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        data="admin:star_price:premium_year",
        message=SimpleNamespace(edit_text=AsyncMock()),
        answer=AsyncMock(),
    )
    await admin.admin_callbacks(forged, FakeState({}))
    forged.answer.assert_awaited_once_with(
        "Этот тариф больше недоступен",
        show_alert=True,
    )


@pytest.mark.asyncio
async def test_admin_balance_change_uses_reasoned_ledger_entry(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    target = User(id=9, telegram_id=9009, balance=100)
    session = FakeSession(target)
    monkeypatch.setattr(admin, "AsyncSessionLocal", lambda: session)
    calls = []

    async def apply_balance_change(
        db_session, user, amount, kind, description, **kwargs
    ):
        calls.append((db_session, user, amount, kind, description, kwargs))
        user.balance += amount
        return SimpleNamespace(id=77)

    monkeypatch.setattr(admin, "change_balance", apply_balance_change)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        chat=SimpleNamespace(id=1),
        message_id=1,
        text="Manual refund correction",
        answer=AsyncMock(),
    )
    state = FakeState({
        "target_user_id": 9,
        "amount": 50,
        "direction": "remove",
    })

    await admin.receive_admin_balance_reason(message, state)

    assert calls == [(
        session,
        target,
        -50,
        "admin_adjustment",
        "Администратор 42; причина: Manual refund correction",
        {
            "idempotency_key": "admin-adjustment:42:1:1",
        },
    )]
    assert target.balance == 50
    assert session.committed
    assert state.data == {}
    message.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_star_pricing_callback_is_denied_to_non_admins(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=7),
        data="admin:star_pricing",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    monkeypatch.setattr(
        admin,
        "AsyncSessionLocal",
        lambda: pytest.fail("Unauthorized callback must not access the database"),
    )

    await admin.admin_callbacks(callback, FakeState({}))

    callback.answer.assert_awaited_once_with("Нет доступа", show_alert=True)
    callback.message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_referral_reward_notification_confirms_balance_credit():
    bot = SimpleNamespace(send_message=AsyncMock())

    await admin._notify_referral_reward(bot, 123, 25)

    bot.send_message.assert_awaited_once_with(
        123,
        "🎁 Ваш друг опубликовал первый одобренный кружок. "
        "Вам начислено <b>25 CC</b> за приглашение!",
    )


@pytest.mark.asyncio
async def test_admin_balance_change_requires_nonempty_reason(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="   ",
        answer=AsyncMock(),
    )
    state = FakeState({
        "target_user_id": 9,
        "amount": 50,
        "direction": "add",
    })
    monkeypatch.setattr(
        admin,
        "change_balance",
        AsyncMock(side_effect=AssertionError("balance must not change")),
    )

    await admin.receive_admin_balance_reason(message, state)

    assert state.state == AdminBalanceChange.waiting_for_reason
    assert state.data["target_user_id"] == 9
    message.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_admin_stars_refund_rechecks_admin_and_calls_helper_for_owned_payment(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    target = User(id=9, telegram_id=9009, balance=100)
    payment = Payment(
        id=11,
        user_id=9,
        telegram_charge_id="charge-11",
        stars=100,
        kind="currency_pack",
        payload="coins:small",
        status="completed",
    )
    session = FakeSession(target, payment)
    monkeypatch.setattr(admin, "AsyncSessionLocal", lambda: session)
    helper = AsyncMock(return_value=True)
    monkeypatch.setattr("app.handlers.premium.refund_telegram_payment", helper)
    bot = SimpleNamespace()
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        bot=bot,
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )

    await admin._confirm_admin_payment_refund(callback, "9", "11")

    helper.assert_awaited_once_with(bot, session, target, "charge-11")
    callback.message.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_admin_stars_refund_rejects_payment_owned_by_another_user(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    target = User(id=9, telegram_id=9009, balance=100)
    payment = Payment(
        id=11,
        user_id=88,
        telegram_charge_id="charge-11",
        stars=100,
        kind="premium",
        payload="premium:month",
        status="completed",
    )
    session = FakeSession(target, payment)
    monkeypatch.setattr(admin, "AsyncSessionLocal", lambda: session)
    helper = AsyncMock(return_value=True)
    monkeypatch.setattr("app.handlers.premium.refund_telegram_payment", helper)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        bot=SimpleNamespace(),
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )

    await admin._confirm_admin_payment_refund(callback, "9", "11")

    helper.assert_not_awaited()
    callback.answer.assert_awaited_once()
    callback.message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_stars_refund_rejects_non_admin_without_lookup(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    session_factory = lambda: pytest.fail("Unauthorized callback must not open a session")
    monkeypatch.setattr(admin, "AsyncSessionLocal", session_factory)
    helper = AsyncMock(return_value=True)
    monkeypatch.setattr("app.handlers.premium.refund_telegram_payment", helper)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=99),
        bot=SimpleNamespace(),
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )

    await admin._confirm_admin_payment_refund(callback, "9", "11")

    helper.assert_not_awaited()
    callback.answer.assert_awaited_once()
    callback.message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_stars_refund_helper_refreshes_locked_payment_before_api_call():
    from app.handlers.premium import refund_telegram_payment

    target = User(id=9, telegram_id=9009, balance=100)
    payment = Payment(
        id=11,
        user_id=9,
        telegram_charge_id="charge-11",
        stars=100,
        kind="currency_pack",
        payload="coins:small",
        status="refunded",
    )

    class CapturingSession(FakeSession):
        payment_lock_statement = None

        async def scalar(self, statement):
            if statement.column_descriptions[0]["entity"] is Payment:
                self.payment_lock_statement = statement
            return await super().scalar(statement)

        async def scalars(self, _statement):
            # lock_user_balances() uses the plural result API for its FOR UPDATE
            # user-row query; keep this fake aligned with the real AsyncSession.
            return [target]

    session = CapturingSession(target, payment)
    bot = SimpleNamespace(refund_star_payment=AsyncMock())

    assert not await refund_telegram_payment(bot, session, target, "charge-11")
    assert bot.refund_star_payment.await_count == 0
    assert session.payment_lock_statement is not None
    assert session.payment_lock_statement.get_execution_options().get(
        "populate_existing"
    ) is True


def test_stars_refund_reconciliation_keyboard_requires_an_explicit_outcome():
    from app.handlers.admin import _admin_refund_reconciliation_keyboard

    keyboard = _admin_refund_reconciliation_keyboard(9, 11)
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "admin:refund_reconcile:9:11:confirmed" in callbacks
    assert "admin:refund_reconcile:9:11:not_refunded" in callbacks


@pytest.mark.asyncio
async def test_stars_refund_reconciliation_rechecks_admin_before_database_access(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    monkeypatch.setattr(
        admin,
        "AsyncSessionLocal",
        lambda: pytest.fail("Unauthorized callback must not open a session"),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=99),
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )

    await admin._reconcile_admin_payment_refund(
        callback,
        "9",
        "11",
        "confirmed",
    )

    callback.answer.assert_awaited_once_with("Нет доступа", show_alert=True)
    callback.message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_notifications_are_sent_to_each_unique_configured_admin(monkeypatch):
    from app.services.admin_notifications import notify_admins

    monkeypatch.setenv("ADMIN_IDS", "101, 202,101,not-a-user")
    bot = SimpleNamespace(send_message=AsyncMock())

    await notify_admins(
        bot,
        "New moderation item",
        button_text="Open queue",
        callback_data="admin:moderation",
    )

    assert bot.send_message.await_count == 2
    recipients = [call.args[0] for call in bot.send_message.await_args_list]
    assert recipients == [101, 202]
    assert all(
        call.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        == "admin:moderation"
        for call in bot.send_message.await_args_list
    )


@pytest.mark.asyncio
async def test_approved_circle_awards_author_six_cc_once(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    author = User(id=9, telegram_id=9009, balance=10, referrer_id=None)
    circle = SimpleNamespace(
        id=123,
        author_id=9,
        author=author,
        status="pending",
        is_moderated=False,
    )

    class ModerationSession:
        committed = False
        scalar_calls = 0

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
            if entity is VideoCircle:
                return circle
            if entity is User:
                if name == "telegram_id":
                    return 90099
                return author
            return None

        async def scalars(self, statement):
            entity = statement.column_descriptions[0].get("entity")
            return [author] if entity is User else []

        def add(self, _record):
            pass

        async def commit(self):
            self.committed = True

    session = ModerationSession()
    monkeypatch.setattr(admin, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(admin, "register_published_circle", AsyncMock(return_value=None))
    credit = AsyncMock()

    async def apply_credit(db_session, user, amount, kind, description, **kwargs):
        user.balance += amount
        return SimpleNamespace(id=777)

    credit.side_effect = apply_credit
    monkeypatch.setattr("app.services.moderation.change_balance", credit)
    monkeypatch.setattr(
        "app.services.moderation.reward_referrer_for_first_publication",
        AsyncMock(return_value=False),
    )
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        bot=SimpleNamespace(send_message=AsyncMock()),
        answer=AsyncMock(),
        message=SimpleNamespace(
            edit_reply_markup=AsyncMock(),
            answer=AsyncMock(),
        ),
    )

    await admin._moderate_pending_circle(callback, "123", approve=True)

    credit.assert_awaited_once_with(
        session,
        author,
        6,
        "circle_approval_reward",
        "Награда за одобрение кружка #123",
        idempotency_key="circle-approval-reward:123",
    )
    assert author.balance == 16
    assert circle.status == "approved"
    assert circle.is_moderated is True
    assert session.committed
    callback.bot.send_message.assert_awaited_once()
    assert "6 CC" in callback.bot.send_message.await_args.args[1]



@pytest.mark.asyncio
async def test_referral_notification_uses_actual_default_reward(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    monkeypatch.delenv("REFERRAL_BONUS_CC", raising=False)

    author = User(id=9, telegram_id=9009, balance=10, referrer_id=99)
    circle = SimpleNamespace(
        id=124,
        author_id=9,
        author=author,
        status="pending",
        is_moderated=False,
    )

    class ModerationSession:
        committed = False
        scalar_calls = 0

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
            if entity is VideoCircle:
                return circle
            if entity is User:
                if name == "telegram_id":
                    return 90099
                return author
            return None

        async def scalars(self, statement):
            entity = statement.column_descriptions[0].get("entity")
            return [author] if entity is User else []

        def add(self, _record):
            pass

        async def commit(self):
            self.committed = True

    session = ModerationSession()
    monkeypatch.setattr(admin, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(admin, "register_published_circle", AsyncMock(return_value=None))

    async def apply_credit(db_session, user, amount, kind, description, **kwargs):
        user.balance += amount
        return SimpleNamespace(id=778)

    monkeypatch.setattr("app.services.moderation.change_balance", AsyncMock(side_effect=apply_credit))
    monkeypatch.setattr(
        "app.services.moderation.reward_referrer_for_first_publication",
        AsyncMock(return_value=True),
    )

    bot = SimpleNamespace(send_message=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        bot=bot,
        answer=AsyncMock(),
        message=SimpleNamespace(
            edit_reply_markup=AsyncMock(),
            answer=AsyncMock(),
        ),
    )

    await admin._moderate_pending_circle(callback, "124", approve=True)

    assert bot.send_message.await_count == 2
    assert bot.send_message.await_args_list[0].args[0] == 90099
    assert "3 CC" in bot.send_message.await_args_list[0].args[1]


@pytest.mark.asyncio
async def test_admin_user_block_action_is_idempotent_on_duplicate_callback(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    target = SimpleNamespace(id=9, telegram_id=9009, is_blocked=False)

    class Session:
        committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return target

        async def commit(self):
            self.committed = True

    sessions = []

    def session_factory():
        session = Session()
        sessions.append(session)
        return session

    monkeypatch.setattr(admin, "AsyncSessionLocal", session_factory)
    refresh = AsyncMock()
    monkeypatch.setattr(admin, "_show_admin_users", refresh)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
    )

    await admin._set_admin_user_block(callback, "9", blocked=True)
    await admin._set_admin_user_block(callback, "9", blocked=True)

    assert target.is_blocked is True
    assert len(sessions) == 2
    assert all(session.committed for session in sessions)
    assert refresh.await_count == 2


@pytest.mark.asyncio
async def test_admin_user_cannot_be_blocked_through_admin_panel(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42,99")
    target = SimpleNamespace(id=9, telegram_id=99, is_blocked=False)

    class Session:
        committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return target

        async def commit(self):
            self.committed = True

    session = Session()
    monkeypatch.setattr(admin, "AsyncSessionLocal", lambda: session)
    refresh = AsyncMock()
    monkeypatch.setattr(admin, "_show_admin_users", refresh)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
    )

    await admin._set_admin_user_block(callback, "9", blocked=True)

    assert target.is_blocked is False
    assert session.committed is False
    callback.answer.assert_awaited_once_with(
        "Нельзя блокировать аккаунт администратора.",
        show_alert=True,
    )
    refresh.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_block_confirmation_encodes_desired_state_and_rejects_admin_lockout(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")

    class Session:
        def __init__(self, target):
            self.target = target

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return self.target

    target = SimpleNamespace(id=9, telegram_id=9009, is_blocked=False)
    monkeypatch.setattr(
        admin,
        "AsyncSessionLocal",
        lambda: Session(target),
    )
    edit_text = AsyncMock()
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(edit_text=edit_text),
        answer=AsyncMock(),
    )

    await admin._show_toggle_block_confirmation(callback, "9")

    markup = edit_text.await_args.kwargs["reply_markup"]
    apply_button = markup.inline_keyboard[0][0]
    assert apply_button.callback_data == "admin:toggle_block_apply:9:1"

    target.telegram_id = 42
    await admin._show_toggle_block_confirmation(callback, "9")
    callback.answer.assert_awaited_with(
        "Нельзя блокировать аккаунт администратора.",
        show_alert=True,
    )
    assert edit_text.await_count == 1


@pytest.mark.asyncio
async def test_first_purchase_campaign_enable_is_idempotent(monkeypatch):
    from app.models.promotion import FirstPurchaseCampaign

    monkeypatch.setenv("ADMIN_IDS", "42")
    campaign = SimpleNamespace(is_active=True)
    admin_user = SimpleNamespace(id=1)

    class Session:
        def __init__(self):
            self.added = []
            self.committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def execute(self, statement):
            return None

        async def scalar(self, statement):
            entity = statement.column_descriptions[0].get("entity")
            if entity is FirstPurchaseCampaign:
                return campaign
            if entity is User:
                return admin_user
            return None

        def add(self, value):
            self.added.append(value)

        async def commit(self):
            self.committed = True

    sessions = []

    def session_factory():
        session = Session()
        sessions.append(session)
        return session

    monkeypatch.setattr(admin, "AsyncSessionLocal", session_factory)
    monkeypatch.setattr(
        admin,
        "configured_first_purchase_bonus",
        lambda: {"percent": 20, "hours": 24},
    )
    refresh = AsyncMock()
    monkeypatch.setattr(admin, "_show_first_purchase_bonus", refresh)
    callback = SimpleNamespace(from_user=SimpleNamespace(id=42), answer=AsyncMock())

    await admin._set_first_purchase_bonus(callback, enabled=True)
    await admin._set_first_purchase_bonus(callback, enabled=True)

    assert campaign.is_active is True
    assert all(not session.added for session in sessions)
    assert all(session.committed for session in sessions)
    refresh.assert_awaited_with(callback)


@pytest.mark.asyncio
async def test_advertising_task_set_active_is_idempotent(monkeypatch):
    task = SimpleNamespace(id=5, is_active=False)

    class Session:
        committed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return task

        async def commit(self):
            self.committed = True

    sessions = []

    def session_factory():
        session = Session()
        sessions.append(session)
        return session

    monkeypatch.setattr(admin, "AsyncSessionLocal", session_factory)
    refresh = AsyncMock()
    monkeypatch.setattr(admin, "_show_advertising_tasks", refresh)
    callback = SimpleNamespace(answer=AsyncMock())

    await admin._set_advertising_task_active(callback, "5", active=True)
    await admin._set_advertising_task_active(callback, "5", active=True)

    assert task.is_active is True
    assert all(session.committed for session in sessions)
    refresh.assert_awaited_with(callback)


@pytest.mark.asyncio
async def test_first_purchase_bonus_legacy_toggle_only_refreshes_state(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    refresh = AsyncMock()
    monkeypatch.setattr(admin, "_show_first_purchase_bonus", refresh)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        data="admin:first_purchase_bonus_toggle",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    state = FakeState({})

    await admin.admin_callbacks(callback, state)

    refresh.assert_awaited_once_with(callback)


@pytest.mark.asyncio
async def test_advertising_task_legacy_toggle_only_refreshes_state(monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "42")
    refresh = AsyncMock()
    monkeypatch.setattr(admin, "_show_advertising_tasks", refresh)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        data="admin:advertising_task_toggle:5",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )
    state = FakeState({})

    await admin.admin_callbacks(callback, state)

    refresh.assert_awaited_once_with(callback)



def test_growth_menu_exposes_a_separate_new_circles_test_broadcast():
    keyboard = admin._admin_group_keyboard("growth")
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]

    assert "admin:broadcast_new_circles" in callbacks
    assert "admin:broadcast" in callbacks


def test_new_circles_broadcast_has_a_feed_button():
    markup = admin._campaign_markup(None, "feed:new")

    assert markup is not None
    button = markup.inline_keyboard[0][0]
    assert button.text == "🎬 Смотреть новые кружки"
    assert button.callback_data == "feed:new"


@pytest.mark.asyncio
async def test_new_circles_test_broadcast_opens_preview_for_all_users(monkeypatch):
    class State:
        def __init__(self):
            self.data = {}

        async def set_data(self, data):
            self.data = data

    state = State()
    preview = AsyncMock()
    monkeypatch.setattr(admin, "_show_campaign_preview", preview)
    monkeypatch.setenv("ADMIN_IDS", "9000")
    callback = SimpleNamespace(
        data="admin:broadcast_new_circles",
        from_user=SimpleNamespace(id=9000),
        message=SimpleNamespace(),
        answer=AsyncMock(),
    )

    await admin.admin_callbacks(callback, state)

    assert state.data["campaign_type"] == "broadcast"
    assert "появились новые кружки" in state.data["content"].lower()
    assert state.data["button_callback"] == "feed:new"
    preview.assert_awaited_once_with(callback.message, state)
    callback.answer.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("123", 123),
        (" 123 ", 123),
        ("#123", 123),
        ("# 123", None),
        ("0", None),
        ("-1", None),
        ("1.5", None),
        ("abc", None),
        ("2147483648", None),
        ("9" * 20, None),
    ],
)
def test_parse_admin_circle_id(value, expected):
    assert admin._parse_admin_circle_id(value) == expected


def test_admin_content_menu_includes_circle_id_search():
    callbacks = [
        button.callback_data
        for row in admin._admin_group_keyboard("content").inline_keyboard
        for button in row
    ]
    assert "admin:circle_search" in callbacks


@pytest.mark.asyncio
async def test_admin_circle_search_sends_video_note_for_matching_id(monkeypatch):
    circle = SimpleNamespace(
        id=123,
        file_id="stored-video-note-file-id",
        status="approved",
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return circle

    bot = SimpleNamespace()
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="#123",
        chat=SimpleNamespace(id=42),
        bot=bot,
        answer=AsyncMock(),
    )
    state = FakeState({})
    preview = AsyncMock(return_value=(SimpleNamespace(message_id=55), None))
    monkeypatch.setattr(admin, "AsyncSessionLocal", Session)
    monkeypatch.setattr(admin, "_send_video_preview", preview)
    monkeypatch.setenv("ADMIN_IDS", "42")

    await admin.receive_admin_circle_search(message, state)

    preview.assert_awaited_once_with(bot, 42, "stored-video-note-file-id")
    assert any("Найден кружок" in call.args[0] for call in message.answer.await_args_list)
    assert any("#123" in call.args[0] and "approved" in call.args[0] for call in message.answer.await_args_list)
    assert state.data == {}


@pytest.mark.asyncio
async def test_admin_circle_search_reports_missing_circle(monkeypatch):
    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def scalar(self, _statement):
            return None

    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="9876",
        chat=SimpleNamespace(id=42),
        bot=SimpleNamespace(),
        answer=AsyncMock(),
    )
    state = FakeState({})
    preview = AsyncMock()
    monkeypatch.setattr(admin, "AsyncSessionLocal", Session)
    monkeypatch.setattr(admin, "_send_video_preview", preview)
    monkeypatch.setenv("ADMIN_IDS", "42")

    await admin.receive_admin_circle_search(message, state)

    message.answer.assert_awaited_once()
    assert "Кружок #9876 не найден" in message.answer.await_args.args[0]
    preview.assert_not_awaited()
    assert state.data == {}


@pytest.mark.asyncio
async def test_admin_circle_search_rejects_non_admin(monkeypatch):
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=99),
        text="123",
        chat=SimpleNamespace(id=99),
        bot=SimpleNamespace(),
        answer=AsyncMock(),
    )
    state = FakeState({})
    monkeypatch.setenv("ADMIN_IDS", "42")

    await admin.receive_admin_circle_search(message, state)

    message.answer.assert_awaited_once_with("⛔ Доступ запрещён.")
    assert state.data == {}
