from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "ix_users_reactivation_candidates",
            "last_activity_at",
            postgresql_where=text(
                "is_blocked IS FALSE AND disable_reactivation IS FALSE"
            ),
            sqlite_where=text(
                "is_blocked = 0 AND disable_reactivation = 0"
            ),
        ),
        Index(
            "ix_users_next_reactivation_candidates",
            "next_reactivation_at",
            "last_activity_at",
            "id",
            postgresql_where=text(
                "is_blocked IS FALSE AND disable_reactivation IS FALSE"
            ),
            sqlite_where=text(
                "is_blocked = 0 AND disable_reactivation = 0"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_premium: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    premium_until: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    balance: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    withdrawable_balance: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default=text("0"), nullable=False
    )
    xp: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    level: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    daily_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_daily_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    referrer_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    referral_rewarded_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    role: Mapped[str] = mapped_column(String(16), default="user", nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_activity_at: Mapped[DateTime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default=func.now(),
        nullable=False,
    )
    last_reactivation_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    reactivation_claimed_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    next_reactivation_at: Mapped[DateTime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_anonymous: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    disable_ads: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    disable_new_circle_notifications: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    disable_reactivation: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
