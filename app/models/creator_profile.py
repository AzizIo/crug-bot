from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


class CreatorProfile(Base):
    __tablename__ = "creator_profiles"
    __table_args__ = (
        CheckConstraint("char_length(nickname) BETWEEN 2 AND 32", name="ck_creator_profile_nickname"),
        CheckConstraint("char_length(description) <= 300", name="ck_creator_profile_description"),
        CheckConstraint("collection_price IS NULL OR collection_price >= 0", name="ck_creator_profile_collection_price"),
        CheckConstraint("moderation_status IN ('draft', 'pending', 'approved', 'rejected', 'suspended')", name="ck_creator_profile_moderation_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True, nullable=False)
    nickname: Mapped[str] = mapped_column(String(32), nullable=False)
    photo_file_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    description: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allow_contact_purchase: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    collection_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    moderation_status: Mapped[str] = mapped_column(String(16), default="approved", nullable=False, index=True)
    has_approved_version: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    moderation_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    pending_nickname: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pending_description: Mapped[str | None] = mapped_column(String(300), nullable=True)
    pending_photo_file_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    pending_collection_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    submitted_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    user = relationship("User", backref="creator_profile")
