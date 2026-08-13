"""Rate limiting.

Limits are disabled in the ordinary TestConfig, because they are stateful across
requests and would make unrelated assertions depend on test ordering. These tests
build their own app with limiting switched on and tight limits, and flush the
limiter's Redis keys between cases so each starts with a full budget.
"""

import pytest

from app import create_app
from app.config import TestConfig
from app.extensions import db as _db
from app.extensions import redis_ext
from app.models import Link, User

PASSWORD = "correct-horse-battery"
DEST = "https://example.com/landing"


class LimitedConfig(TestConfig):
    RATELIMIT_ENABLED = True
    RATE_LIMIT_CREATE = "3 per hour"
    RATE_LIMIT_LOGIN = "3 per minute"
    RATE_LIMIT_REGISTER = "3 per hour"
    RATE_LIMIT_REDIRECT = "5 per minute"


@pytest.fixture()
def limited_app():
    application = create_app(LimitedConfig)
    with application.app_context():
        _db.create_all()
        if redis_ext.client is not None:
            redis_ext.client.flushdb()
        yield application
        _db.session.rollback()
        for table in reversed(_db.metadata.sorted_tables):
            _db.session.execute(table.delete())
        _db.session.commit()
        if redis_ext.client is not None:
            redis_ext.client.flushdb()
        _db.session.remove()


@pytest.fixture()
def limited_client(limited_app):
    return limited_app.test_client()


@pytest.fixture()
def account(limited_app):
    with limited_app.app_context():
        user = User(email="limited@example.com")
        user.set_password(PASSWORD)
        _db.session.add(user)
        _db.session.commit()
        return user.email


def _token(client, email: str) -> dict[str, str]:
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['access_token']}"}


# --------------------------------------------------------------------------- #
# Credentials
# --------------------------------------------------------------------------- #


def test_login_is_rate_limited(limited_client, account):
    """Brute force protection.

    argon2 is deliberately slow, so an unlimited login endpoint burns *our* CPU
    per guess as well as the attacker's — it is a denial-of-service vector, not
    only a password one.
    """
    for _ in range(3):
        limited_client.post(
            "/api/auth/login", json={"email": account, "password": "wrong-password"}
        )

    response = limited_client.post(
        "/api/auth/login", json={"email": account, "password": "wrong-password"}
    )

    assert response.status_code == 429


def test_the_limit_applies_to_successful_logins_too(limited_client, account):
    """Otherwise an attacker with one valid credential still gets a free channel."""
    for _ in range(3):
        limited_client.post("/api/auth/login", json={"email": account, "password": PASSWORD})

    response = limited_client.post("/api/auth/login", json={"email": account, "password": PASSWORD})

    assert response.status_code == 429


def test_registration_is_rate_limited(limited_client):
    for index in range(3):
        limited_client.post(
            "/api/auth/register",
            json={"email": f"new{index}@example.com", "password": PASSWORD},
        )

    response = limited_client.post(
        "/api/auth/register", json={"email": "spam@example.com", "password": PASSWORD}
    )

    assert response.status_code == 429


# --------------------------------------------------------------------------- #
# Link creation
# --------------------------------------------------------------------------- #


def test_link_creation_is_rate_limited(limited_client, account):
    headers = _token(limited_client, account)

    for _ in range(3):
        assert (
            limited_client.post(
                "/api/links", json={"default_url": DEST}, headers=headers
            ).status_code
            == 201
        )

    response = limited_client.post("/api/links", json={"default_url": DEST}, headers=headers)

    assert response.status_code == 429


def test_reads_are_not_rate_limited_by_the_create_budget(limited_client, account):
    """Exhausting the create budget must not lock the owner out of their dashboard."""
    headers = _token(limited_client, account)
    for _ in range(3):
        limited_client.post("/api/links", json={"default_url": DEST}, headers=headers)

    assert limited_client.get("/api/links", headers=headers).status_code == 200


def test_the_create_limit_is_per_user_not_per_ip(limited_app, limited_client, account):
    """Two users behind one NAT must not share an allowance."""
    headers = _token(limited_client, account)
    for _ in range(3):
        limited_client.post("/api/links", json={"default_url": DEST}, headers=headers)
    assert (
        limited_client.post("/api/links", json={"default_url": DEST}, headers=headers).status_code
        == 429
    )

    with limited_app.app_context():
        other = User(email="second@example.com")
        other.set_password(PASSWORD)
        _db.session.add(other)
        _db.session.commit()

    other_headers = _token(limited_client, "second@example.com")

    # Same IP, different user: still has a full budget.
    assert (
        limited_client.post(
            "/api/links", json={"default_url": DEST}, headers=other_headers
        ).status_code
        == 201
    )


# --------------------------------------------------------------------------- #
# The redirect
# --------------------------------------------------------------------------- #


def test_the_redirect_is_rate_limited(limited_app, limited_client, account):
    with limited_app.app_context():
        user = _db.session.scalar(_db.select(User).filter_by(email=account))
        link = Link(code="limited", owner_id=user.id, default_url=DEST)
        _db.session.add(link)
        _db.session.commit()
        code = link.code

    for _ in range(5):
        assert limited_client.get(f"/{code}").status_code == 302

    assert limited_client.get(f"/{code}").status_code == 429


def test_a_rate_limited_response_says_how_long_to_wait(limited_client, account):
    for _ in range(4):
        limited_client.post("/api/auth/login", json={"email": account, "password": PASSWORD})

    response = limited_client.post("/api/auth/login", json={"email": account, "password": PASSWORD})

    assert response.status_code == 429
    # Flask-Limiter advertises the window so a client can back off sensibly.
    assert "Retry-After" in response.headers or "X-RateLimit-Limit" in response.headers


def test_limits_are_off_in_the_ordinary_test_app(client, auth_headers):
    """Guards the choice itself: the main suite must not be order-dependent."""
    for _ in range(12):
        assert (
            client.post("/api/links", json={"default_url": DEST}, headers=auth_headers).status_code
            == 201
        )
