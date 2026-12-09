from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


class AuthorBundle(Base):
    __tablename__ = "author_bundles"
    __table_args__ = (
        CheckConstraint("price >= 0", name="ck_author_bundles_price"),
        UniqueConstraint("id", "author_id", name="uq_author_bundles_id_author"),
        Index(
            "uq_author_bundle_full_collection_author",
            "author_id",
            unique=True,
            postgresql_where=text("is_full_collection IS TRUE"),
            sqlite_where=text("is_full_collection = 1"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    author_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    cover_file_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    price: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    is_full_collection: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    items: Mapped[list["AuthorBundleItem"]] = relationship(
        back_populates="bundle", cascade="all, delete-orphan"
    )


class AuthorBundleItem(Base):
    __tablename__ = "author_bundle_items"
    __table_args__ = (
        UniqueConstraint("bundle_id", "videocircle_id", name="uq_author_bundle_item"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    bundle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("author_bundles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    videocircle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("videocircles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    file_id: Mapped[str] = mapped_column(String(256), nullable=False)
    title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)

    bundle: Mapped[AuthorBundle] = relationship(back_populates="items")


class AuthorBundlePurchase(Base):
    __tablename__ = "author_bundle_purchases"
    __table_args__ = (
        CheckConstraint(
            "amount >= 0 AND creator_amount >= 0 AND commission_amount >= 0 "
            "AND creator_amount + commission_amount = amount",
            name="ck_author_bundle_purchase_amounts",
        ),
        UniqueConstraint("buyer_id", "bundle_id", name="uq_author_bundle_purchase_buyer_bundle"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    buyer_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    bundle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("author_bundles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    creator_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    commission_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AuthorBundlePurchaseItem(Base):
    __tablename__ = "author_bundle_purchase_items"
    __table_args__ = (
        UniqueConstraint("purchase_id", "videocircle_id", name="uq_author_bundle_purchase_item"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    purchase_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("author_bundle_purchases.id", ondelete="CASCADE"), nullable=False, index=True
    )
    videocircle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("videocircles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    file_id: Mapped[str] = mapped_column(String(256), nullable=False)
    title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
