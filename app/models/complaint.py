from sqlalchemy import Integer, String, ForeignKey, DateTime, func, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from .base import Base

class Complaint(Base):
    __tablename__ = "complaints"
    __table_args__ = (UniqueConstraint("user_id", "videocircle_id", name="uq_complaints_user_circle"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    videocircle_id: Mapped[int] = mapped_column(Integer, ForeignKey("videocircles.id"), nullable=False)
    reason: Mapped[str] = mapped_column(String(256), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open", nullable=False, index=True)
    created_at: Mapped[DateTime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
