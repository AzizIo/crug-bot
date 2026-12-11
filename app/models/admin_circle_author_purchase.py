from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AdminCircleAuthorPurchase(Base):
    """Paid author reveal entitlement scoped to one admin-imported circle."""

    __tablename__ = "admin_circle_author_purchases"
    __table_args__ = (
        UniqueConstraint(
            "buyer_id",
            "videocircle_id",
            name="uq_admin_circle_author_purchase_buyer_circle",
        ),
        CheckConstraint("amount > 0", name="ck_admin_circle_author_purchase_amount"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    buyer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    admin_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    videocircle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("videocircles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    username: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
