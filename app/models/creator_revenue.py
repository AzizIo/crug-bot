from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class PaidCoinLot(Base):
    """CC credited by one completed Telegram Stars purchase.

    Historical balances and all promotional credits are deliberately excluded.
    The lot is consumed FIFO only after promotional/unpaid CC has been spent.
    """

    __tablename__ = "paid_coin_lots"
    __table_args__ = (
        UniqueConstraint("payment_id", name="uq_paid_coin_lots_payment"),
        CheckConstraint(
            "total_cc > 0 AND remaining_cc >= 0 AND remaining_cc <= total_cc",
            name="ck_paid_coin_lots_cc_range",
        ),
        CheckConstraint(
            "total_stars_milli > 0 AND remaining_stars_milli >= 0 "
            "AND remaining_stars_milli <= total_stars_milli",
            name="ck_paid_coin_lots_stars_range",
        ),
        Index("ix_paid_coin_lots_user_created", "user_id", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    payment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("payments.id", ondelete="RESTRICT"), nullable=False
    )
    total_cc: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remaining_cc: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_stars_milli: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remaining_stars_milli: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PaidCoinSpend(Base):
    """Exact paid-CC portion of one debit, tied back to its source top-up lot."""

    __tablename__ = "paid_coin_spends"
    __table_args__ = (
        UniqueConstraint(
            "transaction_id", "lot_id", name="uq_paid_coin_spends_transaction_lot"
        ),
        CheckConstraint(
            "paid_cc > 0 AND paid_stars_milli > 0",
            name="ck_paid_coin_spends_positive",
        ),
        Index("ix_paid_coin_spends_lot", "lot_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    transaction_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("transactions.id", ondelete="RESTRICT"), nullable=False
    )
    lot_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("paid_coin_lots.id", ondelete="RESTRICT"), nullable=False
    )
    paid_cc: Mapped[int] = mapped_column(BigInteger, nullable=False)
    paid_stars_milli: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CreatorEarningEntry(Base):
    """Immutable 40/60 revenue-share basis for one paid-coin spend lot."""

    __tablename__ = "creator_earning_entries"
    __table_args__ = (
        UniqueConstraint(
            "paid_coin_spend_id", name="uq_creator_earning_entries_paid_spend"
        ),
        CheckConstraint(
            "gross_stars_milli > 0 AND share_stars_milli >= 0 "
            "AND reserved_stars_milli >= 0 AND settled_stars_milli >= 0 "
            "AND reserved_stars_milli + settled_stars_milli <= share_stars_milli",
            name="ck_creator_earning_entries_amounts",
        ),
        Index(
            "ix_creator_earning_entries_creator_available",
            "creator_user_id",
            "available_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    creator_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    buyer_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    paid_coin_spend_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("paid_coin_spends.id", ondelete="RESTRICT"), nullable=False
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[int] = mapped_column(Integer, nullable=False)
    gross_stars_milli: Mapped[int] = mapped_column(BigInteger, nullable=False)
    share_stars_milli: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved_stars_milli: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default=text("0"), nullable=False
    )
    settled_stars_milli: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default=text("0"), nullable=False
    )
    available_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CreatorStarsWithdrawal(Base):
    """Provider-backed Stars payout. Reserved earnings are never spent twice."""

    __tablename__ = "creator_stars_withdrawals"
    __table_args__ = (
        CheckConstraint(
            "amount_stars >= 50 AND amount_stars <= 50000",
            name="ck_creator_stars_withdrawals_amount",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'paid', 'refunded', 'manual_review')",
            name="ck_creator_stars_withdrawals_status",
        ),
        UniqueConstraint(
            "provider_order_id", name="uq_creator_stars_withdrawals_provider_order"
        ),
        UniqueConstraint(
            "idempotency_key", name="uq_creator_stars_withdrawals_idempotency"
        ),
        Index("ix_creator_stars_withdrawals_status_created", "status", "created_at"),
        Index("ix_creator_stars_withdrawals_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    amount_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    destination_username: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default="pending", server_default="pending", nullable=False
    )
    provider_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_by_telegram_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    review_note: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    processed_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class CreatorStarsWithdrawalItem(Base):
    """Links each payout to the exact earning rows it reserves or settles."""

    __tablename__ = "creator_stars_withdrawal_items"
    __table_args__ = (
        UniqueConstraint(
            "withdrawal_id", "earning_entry_id",
            name="uq_creator_stars_withdrawal_items_entry",
        ),
        CheckConstraint("amount_milli_stars > 0", name="ck_creator_stars_withdrawal_item_amount"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    withdrawal_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("creator_stars_withdrawals.id", ondelete="CASCADE"),
        nullable=False,
    )
    earning_entry_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("creator_earning_entries.id", ondelete="RESTRICT"),
        nullable=False,
    )
    amount_milli_stars: Mapped[int] = mapped_column(BigInteger, nullable=False)
