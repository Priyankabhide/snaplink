from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    desc,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db

if TYPE_CHECKING:
    from app.models.click import Click
    from app.models.routing_rule import RoutingRule
    from app.models.user import User

SAFETY_PENDING = "pending"
SAFETY_CLEAN = "clean"
SAFETY_BLOCKED = "blocked"
SAFETY_STATUSES = (SAFETY_PENDING, SAFETY_CLEAN, SAFETY_BLOCKED)


class Link(db.Model):
    __tablename__ = "links"
    __table_args__ = (
        CheckConstraint(
            "safety_status IN ('pending', 'clean', 'blocked')",
            name="ck_links_safety_status",
        ),
        # Supports the dashboard's "my links, newest first" listing.
        Index("ix_links_owner_id_created_at", "owner_id", desc("created_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # base62, 7 chars, or a custom alias.
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    owner_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # Fallback when no rule matches. Every degraded path lands here.
    default_url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    safety_status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'pending'")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    owner: Mapped["User"] = relationship(back_populates="links")
    rules: Mapped[list["RoutingRule"]] = relationship(
        back_populates="link",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="RoutingRule.priority",
    )
    clicks: Mapped[list["Click"]] = relationship(
        back_populates="link",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def __repr__(self) -> str:
        return f"<Link {self.id} /{self.code}>"
