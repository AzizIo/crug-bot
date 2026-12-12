from sqlalchemy import (
    Boolean,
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


class SponsorChannel(Base):
    __tablename__ = "sponsor_channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chat_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    invite_url: Mapped[str] = mapped_column(String(512), nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False)


class SponsorNotificationCampaign(Base):
    """Durable one-time announcement to all users when a sponsor is added."""

    __tablename__ = "sponsor_notification_campaigns"
    __table_args__ = (
        UniqueConstraint("sponsor_channel_id", name="uq_sponsor_notification_campaign_channel"),
        Index(
            "ix_sponsor_notification_campaigns_pending",
            "completed_at",
            "claimed_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sponsor_channel_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("sponsor_channels.id", ondelete="CASCADE"),
        nullable=False,
    )
    recipient_max_user_id: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    last_recipient_user_id: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    delivered_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    failed_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0"), nullable=False
    )
    claimed_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SponsorNotificationDelivery(Base):
    """One durable send attempt per user and sponsor campaign."""

    __tablename__ = "sponsor_notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "campaign_id",
            "user_id",
            name="uq_sponsor_notification_delivery_campaign_user",
        ),
        Index(
            "ix_sponsor_notification_deliveries_campaign_user",
            "campaign_id",
            "user_id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("sponsor_notification_campaigns.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    delivery_started_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_failed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SponsorSubscriptionReward(Base):
    """One CC reward per user and channel, including after a channel is re-added."""

    __tablename__ = "sponsor_subscription_rewards"
    __table_args__ = (
        UniqueConstraint(
            "sponsor_chat_id",
            "user_id",
            name="uq_sponsor_subscription_reward_channel_user",
        ),
        UniqueConstraint(
            "idempotency_key",
            name="uq_sponsor_subscription_reward_idempotency",
        ),
        CheckConstraint("reward_amount > 0", name="ck_sponsor_subscription_reward_positive"),
        Index("ix_sponsor_subscription_rewards_user", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sponsor_chat_id: Mapped[str] = mapped_column(String(128), nullable=False)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    reward_amount: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
