from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class CreatorCollectionPurchase(Base):
    __tablename__ = "creator_collection_purchases"
    __table_args__ = (
        CheckConstraint(
            "amount >= 0 AND creator_amount >= 0 AND commission_amount >= 0 "
            "AND creator_amount + commission_amount = amount",
            name="ck_collection_purchase_amounts",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    buyer_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    author_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    creator_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    commission_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CreatorCollectionPurchaseItem(Base):
    __tablename__ = "creator_collection_purchase_items"
    __table_args__ = (
        UniqueConstraint("purchase_id", "videocircle_id", name="uq_collection_purchase_item"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    purchase_id: Mapped[int] = mapped_column(Integer, ForeignKey("creator_collection_purchases.id", ondelete="CASCADE"), nullable=False, index=True)
    videocircle_id: Mapped[int] = mapped_column(Integer, ForeignKey("videocircles.id", ondelete="CASCADE"), nullable=False, index=True)
