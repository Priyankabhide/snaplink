from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    desc,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db

if TYPE_CHECKING:
    from app.models.link import Link
    from app.models.routing_rule import RoutingRule


class Click(db.Model):
    """One recorded redirect.

    ``rule_id`` is the point of this table: it turns analytics from "300 clicks"
    into "rule #2 (iOS -> App Store) served 62% of your traffic". NULL means the
    default URL served the click.

    Privacy: no cookies, no raw IP. ``ip_hash`` is sha256(ip + daily-rotating
    salt) so hashes cannot be correlated across days, and the referrer is stored
    as a host only, never the full URL.
    """

    __tablename__ = "clicks"
    __table_args__ = (Index("ix_clicks_link_id_clicked_at", "link_id", desc("clicked_at")),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("links.id", ondelete="CASCADE"), nullable=False
    )
    # SET NULL, not CASCADE: deleting a rule must not erase the click history
    # that proves it was doing work.
    rule_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("routing_rules.id", ondelete="SET NULL")
    )
    clicked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    device: Mapped[str | None] = mapped_column(Text)  # mobile|tablet|desktop|bot
    os: Mapped[str | None] = mapped_column(Text)  # ios|android|windows|macos|linux
    country: Mapped[str | None] = mapped_column(String(2))  # ISO-3166 alpha-2
    referrer_host: Mapped[str | None] = mapped_column(Text)
    ip_hash: Mapped[str | None] = mapped_column(Text)

    link: Mapped["Link"] = relationship(back_populates="clicks")
    rule: Mapped["RoutingRule | None"] = relationship(back_populates="clicks")

    def __repr__(self) -> str:
        return f"<Click {self.id} link={self.link_id} rule={self.rule_id}>"
