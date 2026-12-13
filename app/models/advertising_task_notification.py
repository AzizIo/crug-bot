from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AdvertisingTaskNotificationCampaign(Base):
    """Durable one-time announcement for a newly created advertising task."""

    __tablename__ = "advertising_task_notification_campaigns"
    __table_args__ = (
        UniqueConstraint(
            "advertising_task_id",
            name="uq_ad_task_notification_campaign_task",
        ),
        Index(
            "ix_ad_task_notification_campaigns_pending",
            "completed_at",
            "claimed_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    advertising_task_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("advertising_tasks.id", ondelete="CASCADE"),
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


class AdvertisingTaskNotificationDelivery(Base):
    """At-most-once send attempt for a campaign recipient."""

    __tablename__ = "advertising_task_notification_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "campaign_id",
            "user_id",
            name="uq_ad_task_notification_delivery_campaign_user",
        ),
        Index(
            "ix_ad_task_notification_deliveries_campaign_user",
            "campaign_id",
            "user_id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("advertising_task_notification_campaigns.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    delivery_started_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_failed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    created_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
