from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class CoinCheck(Base):
    __tablename__ = "coin_checks"
    __table_args__ = (
        CheckConstraint("amount BETWEEN 1 AND 1000000", name="ck_coin_checks_amount"),
        CheckConstraint("max_activations BETWEEN 1 AND 1000000", name="ck_coin_checks_max_activations"),
        CheckConstraint("activations_used BETWEEN 0 AND max_activations", name="ck_coin_checks_activations_used"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    max_activations: Mapped[int] = mapped_column(Integer, nullable=False)
    activations_used: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    created_by_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CoinCheckRedemption(Base):
    __tablename__ = "coin_check_redemptions"
    __table_args__ = (
        UniqueConstraint("coin_check_id", "user_id", name="uq_coin_check_redemption_user"),
        CheckConstraint("remaining_amount BETWEEN 0 AND amount", name="ck_coin_check_redemptions_remaining"),
        Index("ix_coin_check_redemptions_expiry_remaining", "expires_at", "remaining_amount"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    coin_check_id: Mapped[int] = mapped_column(Integer, ForeignKey("coin_checks.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    remaining_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    redeemed_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), nullable=False)
