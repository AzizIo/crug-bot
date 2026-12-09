from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


class VideoCircle(Base):
    __tablename__ = "videocircles"
    __table_args__ = (
        CheckConstraint("views >= 0", name="ck_videocircles_views_nonnegative"),
        CheckConstraint("likes >= 0", name="ck_videocircles_likes_nonnegative"),
        CheckConstraint("dislikes >= 0", name="ck_videocircles_dislikes_nonnegative"),
        Index(
            "ix_videocircles_random_pick",
            "status",
            "is_moderated",
            "random_key",
            "id",
        ),
        Index(
            "ix_videocircles_popular_feed",
            "status",
            "is_moderated",
            "views",
            "likes",
            "id",
        ),
        Index(
            "ix_videocircles_recent_feed",
            "status",
            "is_moderated",
            "created_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    author_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    category_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("content_categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    file_id: Mapped[str] = mapped_column(String(256), nullable=False)
    title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    is_moderated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_anonymous: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"), nullable=False)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    random_key: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        server_default=text("random()"),
    )
    views: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    likes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    dislikes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    earnings: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    author = relationship("User", foreign_keys=[author_id], backref="videocircles")
    category_record = relationship("ContentCategory", lazy="joined")
