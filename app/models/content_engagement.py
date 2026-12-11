from sqlalchemy import (
    Boolean,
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


class ContentNotificationCounter(Base):
    __tablename__ = "content_notification_counters"

    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    pending_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)


class ContentNotificationEvent(Base):
    __tablename__ = "content_notification_events"
    __table_args__ = (
        UniqueConstraint("videocircle_id", name="uq_content_notification_circle"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    videocircle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("videocircles.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    campaign_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("content_notification_campaigns.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ContentNotificationCampaign(Base):
    __tablename__ = "content_notification_campaigns"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_content_notification_campaign_key"),
        Index(
            "ix_content_notification_campaigns_pending",
            "completed_at",
            "claimed_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    circle_count: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    recipient_max_user_id: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    last_recipient_user_id: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    delivered_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    claimed_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FreeViewGrant(Base):
    __tablename__ = "free_view_grants"
    __table_args__ = (
        UniqueConstraint("campaign_id", "user_id", name="uq_free_view_campaign_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("content_notification_campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    videocircle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("videocircles.id", ondelete="SET NULL"), nullable=True
    )
    sent_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_started_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    redeemed_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_failed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CircleCategoryVote(Base):
    __tablename__ = "circle_category_votes"
    __table_args__ = (
        UniqueConstraint("user_id", "videocircle_id", name="uq_circle_category_vote_user_circle"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    videocircle_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("videocircles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("content_categories.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
