"""Redis cache for the redirect hot path.

The **entire compiled link+rules blob** lives under one key, `link:{code}`. That
is the whole design:

* a cache hit answers the redirect without reading Postgres at all — one Redis
  GET instead of a link lookup plus a rules query
* invalidation is a single `DEL` of one key, so there is no set of related keys
  to keep consistent and no way to invalidate half a link

Every function here degrades. Redis being unavailable must slow the redirect
down, never break it: reads return None (treated as a miss), writes and deletes
become no-ops, and each logs a warning.

**Every write path must invalidate.** There are seven: link create, patch and
delete; rule create, patch and delete; and reorder. Reorder is the one that is
easy to forget, because it changes no destination — only the order they are
evaluated in, which is exactly what the cached blob encodes.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from flask import current_app
from redis.exceptions import RedisError
from sqlalchemy import select

from app.extensions import db, redis_ext
from app.services.router import CompiledRule

KEY_TEMPLATE = "link:{code}"

# Bumped whenever the payload shape changes. A deploy that changes the structure
# would otherwise read old blobs back as the new shape and fail on the hot path;
# a version mismatch is treated as a miss instead.
PAYLOAD_VERSION = 1


@dataclass(frozen=True, slots=True)
class CachedLink:
    """A link and its rules, detached from the ORM and cheap to serialise."""

    id: int
    code: str
    default_url: str
    is_active: bool
    safety_status: str
    expires_at: datetime | None
    rules: tuple[CompiledRule, ...]

    @classmethod
    def from_model(cls, link) -> "CachedLink":
        return cls(
            id=link.id,
            code=link.code,
            default_url=link.default_url,
            is_active=link.is_active,
            safety_status=link.safety_status,
            expires_at=link.expires_at,
            rules=tuple(
                CompiledRule.from_model(rule)
                for rule in sorted(link.rules, key=lambda r: r.priority)
            ),
        )

    def to_payload(self) -> dict:
        return {
            "v": PAYLOAD_VERSION,
            "id": self.id,
            "code": self.code,
            "default_url": self.default_url,
            "is_active": self.is_active,
            "safety_status": self.safety_status,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "rules": [
                {
                    "id": rule.id,
                    "priority": rule.priority,
                    "conditions": dict(rule.conditions),
                    "destination_url": rule.destination_url,
                    "is_active": rule.is_active,
                }
                for rule in self.rules
            ],
        }

    @classmethod
    def from_payload(cls, payload: dict) -> "CachedLink | None":
        if payload.get("v") != PAYLOAD_VERSION:
            return None

        try:
            expires_at = payload["expires_at"]
            return cls(
                id=payload["id"],
                code=payload["code"],
                default_url=payload["default_url"],
                is_active=payload["is_active"],
                safety_status=payload["safety_status"],
                expires_at=datetime.fromisoformat(expires_at) if expires_at else None,
                rules=tuple(
                    CompiledRule(
                        id=rule["id"],
                        priority=rule["priority"],
                        conditions=rule["conditions"],
                        destination_url=rule["destination_url"],
                        is_active=rule["is_active"],
                    )
                    for rule in payload["rules"]
                ),
            )
        except (KeyError, TypeError, ValueError):
            # A malformed blob is a miss, not a 500. Better to re-read Postgres
            # than to fail every redirect for this code until the TTL expires.
            current_app.logger.warning("discarding malformed cache payload", exc_info=True)
            return None


def _key(code: str) -> str:
    return KEY_TEMPLATE.format(code=code)


def get(code: str) -> CachedLink | None:
    """The cached blob, or None on a miss, a bad payload, or Redis being down."""
    client = redis_ext.client
    if client is None:
        return None

    try:
        raw = client.get(_key(code))
    except RedisError:
        current_app.logger.warning("cache read failed for %s, falling back to db", code)
        return None

    if not raw:
        return None

    try:
        return CachedLink.from_payload(json.loads(raw))
    except (ValueError, TypeError):
        current_app.logger.warning("undecodable cache payload for %s", code)
        return None


def set(link: CachedLink) -> bool:  # noqa: A001 - the obvious name for a cache write
    """Store the blob with the configured TTL. Returns whether it was stored.

    The TTL is a backstop, not the correctness mechanism — writes invalidate
    explicitly. It only bounds how long a blob can linger if an invalidation is
    ever missed.
    """
    client = redis_ext.client
    if client is None:
        return False

    ttl = int(current_app.config.get("LINK_CACHE_TTL", 300))
    try:
        # set(..., ex=) rather than setex(): redis-py deprecated the latter.
        client.set(_key(link.code), json.dumps(link.to_payload()), ex=ttl)
        return True
    except RedisError:
        current_app.logger.warning("cache write failed for %s", link.code)
        return False


def invalidate(code: str) -> bool:
    """Drop the cached blob for one code."""
    client = redis_ext.client
    if client is None:
        return False

    try:
        client.delete(_key(code))
        return True
    except RedisError:
        # Worth a louder log than a read failure: a missed invalidation means
        # stale redirects until the TTL expires.
        current_app.logger.warning("cache invalidation FAILED for %s", code)
        return False


def invalidate_link_id(link_id: int) -> bool:
    """Invalidate by id, for the write paths that do not have the code to hand.

    Costs one small indexed SELECT, which is fine: writes are rare and the hot
    path is reads.
    """
    from app.models import Link

    code = db.session.scalar(select(Link.code).where(Link.id == link_id))
    if code is None:
        return False
    return invalidate(code)
