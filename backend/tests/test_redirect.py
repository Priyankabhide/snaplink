"""The public redirect.

Rule evaluation arrives in step 4; this covers the default_url path and every
guard in front of it.
"""

from datetime import UTC, datetime, timedelta

import pytest

from app.models import Link

DEST = "https://example.com/landing"


@pytest.fixture()
def link(session, user) -> Link:
    row = Link(code="go12345", owner_id=user.id, default_url=DEST)
    session.add(row)
    session.commit()
    return row


def test_redirect_sends_the_visitor_to_the_default_url(client, link):
    response = client.get(f"/{link.code}")

    assert response.status_code == 302
    assert response.headers["Location"] == DEST


def test_redirect_is_302_never_301(client, link):
    """A 301 is cached by the browser indefinitely.

    That would pin the first visitor's outcome permanently, so later changes to
    the link or its rules would never reach them. This is the single most
    important line in the redirect.
    """
    assert client.get(f"/{link.code}").status_code == 302


def test_redirect_forbids_caching(client, link):
    cache_control = client.get(f"/{link.code}").headers["Cache-Control"]

    assert "no-store" in cache_control
    assert "private" in cache_control


def test_redirect_is_public(client, link):
    """No Authorization header — visitors are not users."""
    assert client.get(f"/{link.code}").status_code == 302


def test_unknown_code_is_404(client):
    assert client.get("/nosuch1").status_code == 404


def test_disabled_link_is_410_not_404(client, session, link):
    """410 Gone: the code is real, the owner switched it off."""
    link.is_active = False
    session.commit()

    assert client.get(f"/{link.code}").status_code == 410


def test_expired_link_is_410(client, session, link):
    link.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    session.commit()

    assert client.get(f"/{link.code}").status_code == 410


def test_link_expiring_in_the_future_still_redirects(client, session, link):
    link.expires_at = datetime.now(UTC) + timedelta(days=1)
    session.commit()

    assert client.get(f"/{link.code}").status_code == 302


def test_blocked_link_serves_a_403_interstitial(client, session, link):
    link.safety_status = "blocked"
    session.commit()

    response = client.get(f"/{link.code}")

    assert response.status_code == 403
    assert "blocked" in response.get_data(as_text=True).lower()
    assert response.mimetype == "text/html"


def test_blocked_link_does_not_leak_the_destination(client, session, link):
    """The whole point is not sending the visitor there — not even as a link."""
    link.safety_status = "blocked"
    session.commit()

    body = client.get(f"/{link.code}").get_data(as_text=True)

    assert DEST not in body
    assert "Location" not in client.get(f"/{link.code}").headers


def test_interstitial_escapes_the_code(client, session, user):
    """Defence in depth: alias validation should stop this, escaping guarantees it.

    No slash in the payload — `<string:code>` matches a single path segment, so a
    payload containing one would never reach the view at all.
    """
    hostile = Link(
        code="<img src=x onerror=alert(1)>",
        owner_id=user.id,
        default_url=DEST,
        safety_status="blocked",
    )
    session.add(hostile)
    session.commit()

    response = client.get(f"/{hostile.code}")
    body = response.get_data(as_text=True)

    assert response.status_code == 403
    assert "<img src=x" not in body
    assert "&lt;img" in body


def test_redirect_does_not_shadow_the_api(client, link):
    """`/<code>` is registered at the root, so it must not swallow /api routes."""
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/openapi.json").status_code == 200
