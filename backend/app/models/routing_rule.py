from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db

if TYPE_CHECKING:
    from app.models.click import Click
    from app.models.link import Link


class RoutingRule(db.Model):
    """One rule in a link's ordered evaluation list.

    ``conditions`` is a JSONB object where every key present must match (AND)
    and a list value matches if the visitor's value is in it (OR)::

        {"device": ["mobile"], "os": ["ios"]}
        {"country": ["IN", "NP", "LK"]}
        {"hours": [9, 18], "tz": "Asia/Kolkata"}

    ``{}`` matches everything — a valid catch-all at the lowest priority.
    """

    __tablename__ = "routing_rules"
    __table_args__ = (
        # Deliberate: this constraint makes naive reordering fail, which forces
        # reordering to run in one transaction with SELECT ... FOR UPDATE on the
        # parent link row. Do not relax it.
        UniqueConstraint("link_id", "priority", name="uq_routing_rules_link_id_priority"),
        Index("ix_routing_rules_link_id_priority", "link_id", "priority"),
        # GIN index for containment queries on rule conditions.
        Index("ix_routing_rules_conditions", "conditions", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    # 1 = evaluated first.
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    conditions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    destination_url: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    link: Mapped["Link"] = relationship(back_populates="rules")
    clicks: Mapped[list["Click"]] = relationship(back_populates="rule", passive_deletes=True)

    def __repr__(self) -> str:
        return f"<RoutingRule {self.id} link={self.link_id} p={self.priority}>"
