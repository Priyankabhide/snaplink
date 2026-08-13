"""The redirect cache: hits, invalidation on every write path, and degradation.

The two claims worth proving are "a cache hit never reads Postgres" and "Redis
being down slows the redirect down but never breaks it". Both are asserted here
against the real Redis this project already requires, not a fake.
"""

import json

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import event

from app.extensions import db, redis_ext
from app.models import Link, RoutingRule
from app.services import cache

DEST = "https://example.com/landing"
IOS = "https://apps.apple.com/app"
IPHONE = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    )
}


@pytest.fixture(autouse=True)
def _clear_redis(app):
    """Each test starts with an empty cache, and leaves one behind."""
    with app.app_context():
        if redis_ext.client is not None:
            redis_ext.client.flushdb()
    yield
    with app.app_context():
        if redis_ext.client is not None:
            redis_ext.client.flushdb()


@pytest.fixture()
def link(session, user) -> Link:
    row = Link(code="cached1", owner_id=user.id, default_url=DEST)
    session.add(row)
    session.commit()
    return row


@pytest.fixture()
def link_reads(app):
    """Counts SELECTs against the links table, so 'no Postgres read' is testable."""
    seen: list[str] = []

    def before_execute(_conn, _cursor, statement, *_args):
        normalised = " ".join(statement.split()).lower()
        if normalised.startswith("select") and " from links" in normalised:
            seen.append(normalised)

    event.listen(db.engine, "before_cursor_execute", before_execute)
    yield seen
    event.remove(db.engine, "before_cursor_execute", before_execute)


class _BrokenRedis:
    """Stands in for a Redis that is down: every call raises."""

    def get(self, *_a, **_k):
        raise RedisConnectionError("redis is down")

    def set(self, *_a, **_k):
        raise RedisConnectionError("redis is down")

    def delete(self, *_a, **_k):
        raise RedisConnectionError("redis is down")

    def ping(self, *_a, **_k):
        raise RedisConnectionError("redis is down")


# --------------------------------------------------------------------------- #
# Round trip
# --------------------------------------------------------------------------- #


def test_a_link_round_trips_through_the_cache(app, session, link):
    session.add(
        RoutingRule(link_id=link.id, priority=1, destination_url=IOS, conditions={"os": ["ios"]})
    )
    session.commit()
    session.refresh(link)

    with app.app_context():
        cache.set(cache.CachedLink.from_model(link))
        restored = cache.get(link.code)

    assert restored is not None
    assert restored.id == link.id
    assert restored.default_url == DEST
    assert len(restored.rules) == 1
    assert restored.rules[0].destination_url == IOS
    assert restored.rules[0].conditions == {"os": ["ios"]}


def test_rules_are_cached_in_priority_order(app, session, link):
    session.add_all(
        [
            RoutingRule(
                link_id=link.id, priority=2, destination_url="https://b.example", conditions={}
            ),
            RoutingRule(
                link_id=link.id, priority=1, destination_url="https://a.example", conditions={}
            ),
        ]
    )
    session.commit()
    session.refresh(link)

    with app.app_context():
        cache.set(cache.CachedLink.from_model(link))
        restored = cache.get(link.code)

    assert [rule.priority for rule in restored.rules] == [1, 2]


def test_a_miss_returns_none(app):
    with app.app_context():
        assert cache.get("no-such-code") is None


def test_the_key_carries_a_ttl(app, session, link):
    with app.app_context():
        cache.set(cache.CachedLink.from_model(link))
        ttl = redis_ext.client.ttl(f"link:{link.code}")

    assert 0 < ttl <= app.config["LINK_CACHE_TTL"]


def test_a_payload_from_an_older_version_is_treated_as_a_miss(app, session, link):
    """A deploy that changes the blob shape must not read old blobs as the new one."""
    with app.app_context():
        payload = cache.CachedLink.from_model(link).to_payload()
        payload["v"] = cache.PAYLOAD_VERSION + 1
        redis_ext.client.set(f"link:{link.code}", json.dumps(payload), ex=300)

        assert cache.get(link.code) is None


def test_a_corrupt_payload_is_treated_as_a_miss(app, link):
    with app.app_context():
        redis_ext.client.set(f"link:{link.code}", "{not json", ex=300)

        assert cache.get(link.code) is None


# --------------------------------------------------------------------------- #
# The hot path
# --------------------------------------------------------------------------- #


def test_the_first_redirect_populates_the_cache(client, app, link):
    client.get(f"/{link.code}")

    with app.app_context():
        assert redis_ext.client.get(f"link:{link.code}") is not None


def test_a_cache_hit_does_not_read_postgres(client, app, link, link_reads):
    """The core performance claim, asserted rather than assumed."""
    code = link.code  # read before any request: record_click commits, which
    # expires this instance, and a later attribute access would emit a PK SELECT
    # from the test itself and be mistaken for a redirect reading Postgres.
    client.get(f"/{code}")  # warms the cache
    link_reads.clear()

    response = client.get(f"/{code}")

    assert response.status_code == 302
    assert link_reads == [], f"expected no links SELECT on a cache hit, got {link_reads}"


def test_a_cache_hit_still_routes_by_rule(client, session, link):
    session.add(
        RoutingRule(link_id=link.id, priority=1, destination_url=IOS, conditions={"os": ["ios"]})
    )
    session.commit()

    first = client.get(f"/{link.code}", headers=IPHONE)
    second = client.get(f"/{link.code}", headers=IPHONE)

    assert first.headers["Location"] == IOS
    assert second.headers["Location"] == IOS


def test_an_unknown_code_is_not_negatively_cached(client, app):
    assert client.get("/nosuch1").status_code == 404

    with app.app_context():
        assert redis_ext.client.get("link:nosuch1") is None


# --------------------------------------------------------------------------- #
# Invalidation — all seven write paths
# --------------------------------------------------------------------------- #


def _cached(app, code: str) -> bool:
    with app.app_context():
        return redis_ext.client.get(f"link:{code}") is not None


@pytest.fixture()
def warm_link(client, auth_headers, app) -> dict:
    """A link that exists, has one rule, and is already in the cache."""
    created = client.post(
        "/api/links", json={"default_url": DEST, "code": "warm001"}, headers=auth_headers
    ).get_json()
    client.post(
        f"/api/links/{created['id']}/rules",
        json={"destination_url": IOS, "conditions": {"os": ["ios"]}},
        headers=auth_headers,
    )
    client.get(f"/{created['code']}")
    assert _cached(app, created["code"])
    return created


def test_patching_a_link_invalidates(client, auth_headers, app, warm_link):
    client.patch(f"/api/links/{warm_link['id']}", json={"title": "Renamed"}, headers=auth_headers)

    assert not _cached(app, warm_link["code"])


def test_deleting_a_link_invalidates(client, auth_headers, app, warm_link):
    client.delete(f"/api/links/{warm_link['id']}", headers=auth_headers)

    assert not _cached(app, warm_link["code"])


def test_adding_a_rule_invalidates(client, auth_headers, app, warm_link):
    client.post(
        f"/api/links/{warm_link['id']}/rules",
        json={"destination_url": "https://new.example", "conditions": {}},
        headers=auth_headers,
    )

    assert not _cached(app, warm_link["code"])


def test_patching_a_rule_invalidates(client, auth_headers, app, warm_link):
    rules = client.get(f"/api/links/{warm_link['id']}/rules", headers=auth_headers).get_json()

    client.patch(
        f"/api/rules/{rules[0]['id']}",
        json={"destination_url": "https://changed.example"},
        headers=auth_headers,
    )

    assert not _cached(app, warm_link["code"])


def test_deleting_a_rule_invalidates(client, auth_headers, app, warm_link):
    rules = client.get(f"/api/links/{warm_link['id']}/rules", headers=auth_headers).get_json()

    client.delete(f"/api/rules/{rules[0]['id']}", headers=auth_headers)

    assert not _cached(app, warm_link["code"])


def test_reordering_invalidates(client, auth_headers, app, warm_link):
    """The easy one to miss: reorder changes no destination, only evaluation order."""
    client.post(
        f"/api/links/{warm_link['id']}/rules",
        json={"destination_url": "https://second.example", "conditions": {}},
        headers=auth_headers,
    )
    client.get(f"/{warm_link['code']}")  # re-warm after the add invalidated
    assert _cached(app, warm_link["code"])

    rules = client.get(f"/api/links/{warm_link['id']}/rules", headers=auth_headers).get_json()
    client.put(
        f"/api/links/{warm_link['id']}/rules/order",
        json={"rule_ids": [rules[1]["id"], rules[0]["id"]]},
        headers=auth_headers,
    )

    assert not _cached(app, warm_link["code"])


def test_a_stale_destination_is_never_served_after_an_edit(client, auth_headers, warm_link):
    """The end-to-end consequence of invalidation working."""
    assert client.get(f"/{warm_link['code']}").headers["Location"] == DEST

    client.patch(
        f"/api/links/{warm_link['id']}",
        json={"default_url": "https://moved.example/new"},
        headers=auth_headers,
    )

    assert client.get(f"/{warm_link['code']}").headers["Location"] == "https://moved.example/new"


def test_reordering_immediately_changes_the_served_destination(client, auth_headers, warm_link):
    client.post(
        f"/api/links/{warm_link['id']}/rules",
        json={"destination_url": "https://catch.example", "conditions": {}},
        headers=auth_headers,
    )
    # iOS rule is first, so an iPhone gets it.
    assert client.get(f"/{warm_link['code']}", headers=IPHONE).headers["Location"] == IOS

    rules = client.get(f"/api/links/{warm_link['id']}/rules", headers=auth_headers).get_json()
    client.put(
        f"/api/links/{warm_link['id']}/rules/order",
        json={"rule_ids": [rules[1]["id"], rules[0]["id"]]},
        headers=auth_headers,
    )

    assert client.get(f"/{warm_link['code']}", headers=IPHONE).headers["Location"] == (
        "https://catch.example"
    )


# --------------------------------------------------------------------------- #
# Degradation when Redis is down
# --------------------------------------------------------------------------- #


def test_redirects_still_work_with_redis_down(client, app, link, monkeypatch):
    """The reliability requirement: fall back to Postgres, log, keep serving."""
    monkeypatch.setattr(redis_ext, "client", _BrokenRedis())

    response = client.get(f"/{link.code}")

    assert response.status_code == 302
    assert response.headers["Location"] == DEST


def test_rule_routing_still_works_with_redis_down(client, session, link, monkeypatch):
    session.add(
        RoutingRule(link_id=link.id, priority=1, destination_url=IOS, conditions={"os": ["ios"]})
    )
    session.commit()
    monkeypatch.setattr(redis_ext, "client", _BrokenRedis())

    assert client.get(f"/{link.code}", headers=IPHONE).headers["Location"] == IOS


def test_writes_still_work_with_redis_down(client, auth_headers, monkeypatch):
    """A failed invalidation must not fail the write that triggered it."""
    monkeypatch.setattr(redis_ext, "client", _BrokenRedis())

    response = client.post(
        "/api/links", json={"default_url": DEST, "code": "nored01"}, headers=auth_headers
    )

    assert response.status_code == 201


def test_cache_helpers_report_failure_rather_than_raising(app, session, link, monkeypatch):
    monkeypatch.setattr(redis_ext, "client", _BrokenRedis())

    with app.app_context():
        assert cache.get(link.code) is None
        assert cache.set(cache.CachedLink.from_model(link)) is False
        assert cache.invalidate(link.code) is False


def test_cache_helpers_cope_with_no_client_at_all(app, session, link, monkeypatch):
    """init_app not having run must not be a crash either."""
    monkeypatch.setattr(redis_ext, "client", None)

    with app.app_context():
        assert cache.get(link.code) is None
        assert cache.set(cache.CachedLink.from_model(link)) is False
        assert cache.invalidate(link.code) is False
