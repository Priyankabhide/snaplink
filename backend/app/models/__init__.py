"""Model package.

Every model must be imported here. Alembic autogenerate only sees tables that
are attached to the metadata at import time — a model missing from this list
silently never gets a migration.
"""

from app.models.click import Click
from app.models.link import Link
from app.models.routing_rule import RoutingRule
from app.models.user import User

__all__ = ["Click", "Link", "RoutingRule", "User"]
