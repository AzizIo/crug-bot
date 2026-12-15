import pytest

from app.services.creator_revenue import provider_error_confirms_no_order_created


@pytest.mark.parametrize(
    "code",
    [
        "partner_inactive",
        "partner_program_unavailable",
        "ip_not_allowed",
        "unauthorized",
        "insufficient_balance",
        "bad_quantity",
        "recipient_required",
        "recipient_not_found",
        "recipient_paid_messages",
        "invalid_recipient",
        "invalid_username",
    ],
)
def test_documented_pre_order_rejections_release_reserved_creator_earnings(code):
    assert provider_error_confirms_no_order_created(code) is True


@pytest.mark.parametrize(
    "code",
    [None, "order_in_progress", "idempotency_key_reuse", "not_found", "resolver_error"],
)
def test_ambiguous_or_retryable_provider_outcomes_do_not_release_reservation(code):
    assert provider_error_confirms_no_order_created(code) is False
