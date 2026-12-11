from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.creator_withdrawal import CreatorWithdrawal
from app.models.transaction import Transaction
from app.models.user import User
from app.services.economy import MAX_BALANCE
from app.services.payouts import payouts_enabled

SUPPORTED_WITHDRAWAL_METHODS = {"stars", "ton"}


async def create_withdrawal_request(
    session: AsyncSession,
    user: User,
    amount_vc: int,
    method: str,
    payout_details: str,
) -> CreatorWithdrawal:
    if not payouts_enabled():
        raise ValueError("Выплаты авторам временно отключены.")
    if not isinstance(amount_vc, int) or isinstance(amount_vc, bool) or amount_vc <= 0:
        raise ValueError("Укажите положительную сумму VC.")
    if method not in SUPPORTED_WITHDRAWAL_METHODS:
        raise ValueError("Этот способ вывода пока не поддерживается.")
    details = (payout_details or "").strip()
    if not details or len(details) > 256:
        raise ValueError("Реквизиты должны содержать от 1 до 256 символов.")

    locked_user = await session.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_user is None:
        raise ValueError("Пользователь не найден.")
    pending = await session.scalar(
        select(CreatorWithdrawal.id).where(
            CreatorWithdrawal.user_id == locked_user.id,
            CreatorWithdrawal.status == "pending",
        ).limit(1)
    )
    if pending:
        raise ValueError("У вас уже есть заявка на вывод. Дождитесь её обработки.")
    if amount_vc > locked_user.withdrawable_balance:
        raise ValueError("Недостаточно средств для вывода.")
    if locked_user.withdrawable_balance > MAX_BALANCE:
        raise ValueError("Баланс вывода повреждён. Обратитесь в поддержку.")

    locked_user.withdrawable_balance -= amount_vc
    request = CreatorWithdrawal(
        user_id=locked_user.id,
        amount_vc=amount_vc,
        method=method,
        payout_details=details,
        status="pending",
    )
    session.add(request)
    await session.flush()
    session.add(Transaction(
        user_id=locked_user.id,
        amount=-amount_vc,
        type="creator_withdrawal_reserved",
        description=f"Резерв заявки на вывод #{request.id}",
        idempotency_key=f"creator-withdrawal:{request.id}:reserve",
    ))
    await session.flush()
    return request


async def complete_withdrawal(
    session: AsyncSession,
    request_id: int,
    admin_user: User,
    *,
    paid_reference: str | None = None,
) -> CreatorWithdrawal:
    if not payouts_enabled():
        raise ValueError("Выплаты авторам временно отключены.")
    request = await session.scalar(
        select(CreatorWithdrawal)
        .where(CreatorWithdrawal.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if request is None:
        raise ValueError("Заявка не найдена.")
    if request.status != "pending":
        raise ValueError("Заявка уже обработана.")
    reference = (paid_reference or "").strip() or None
    if reference and len(reference) > 128:
        raise ValueError("Слишком длинный идентификатор выплаты.")
    request.status = "paid"
    request.admin_id = admin_user.id
    request.paid_reference = reference
    request.processed_at = datetime.now(timezone.utc)
    await session.flush()
    return request


async def reject_withdrawal(
    session: AsyncSession,
    request_id: int,
    admin_user: User,
    *,
    reason: str | None = None,
) -> CreatorWithdrawal:
    request = await session.scalar(
        select(CreatorWithdrawal)
        .where(CreatorWithdrawal.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if request is None:
        raise ValueError("Заявка не найдена.")
    if request.status != "pending":
        raise ValueError("Заявка уже обработана.")
    user = await session.scalar(
        select(User)
        .where(User.id == request.user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        raise ValueError("Автор не найден; обратитесь к разработчику.")
    restored = user.withdrawable_balance + request.amount_vc
    if restored > MAX_BALANCE:
        raise ValueError("Возврат превышает допустимый баланс.")
    user.withdrawable_balance = restored
    request.status = "rejected"
    request.admin_id = admin_user.id
    request.admin_note = (reason or "Отклонено администратором")[:256]
    request.processed_at = datetime.now(timezone.utc)
    session.add(Transaction(
        user_id=user.id,
        amount=request.amount_vc,
        type="creator_withdrawal_refund",
        description=f"Возврат по отклонённой заявке #{request.id}",
        idempotency_key=f"creator-withdrawal:{request.id}:refund",
    ))
    await session.flush()
    return request
