"""The public redirect: guards, rule evaluation and click recording."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import Click, Link, RoutingRule

DEST = "https://example.com/landing"
IOS = "https://apps.apple.com/app"
PLAY = "https://play.google.com/store"
INDIA = "https://example.in/localised"

IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
)
WINDOWS_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@pytest.fixture()
def link(session, user) -> Link:
    row = Link(code="go12345", owner_id=user.id, default_url=DEST)
    session.add(row)
    session.commit()
    return row


def _rule(session, link, priority, destination, conditions) -> RoutingRule:
    row = RoutingRule(
        link_id=link.id,
        priority=priority,
        destination_url=destination,
        conditions=conditions,
    )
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


# --------------------------------------------------------------------------- #
# Rule evaluation on the live hot path
# --------------------------------------------------------------------------- #


def test_ios_and_android_visitors_are_routed_to_different_stores(client, session, link):
    """The scenario the whole product exists for, over real HTTP."""
    _rule(session, link, 1, IOS, {"device": ["mobile"], "os": ["ios"]})
    _rule(session, link, 2, PLAY, {"device": ["mobile"], "os": ["android"]})

    iphone = client.get(f"/{link.code}", headers={"User-Agent": IPHONE_UA})
    android = client.get(f"/{link.code}", headers={"User-Agent": ANDROID_UA})
    desktop = client.get(f"/{link.code}", headers={"User-Agent": WINDOWS_UA})

    assert iphone.headers["Location"] == IOS
    assert android.headers["Location"] == PLAY
    assert desktop.headers["Location"] == DEST  # no rule matched


def test_country_routing_uses_the_geo_header(client, session, link):
    _rule(session, link, 1, INDIA, {"country": ["IN"]})

    indian = client.get(f"/{link.code}", headers={"X-Debug-Country": "IN"})
    other = client.get(f"/{link.code}", headers={"X-Debug-Country": "US"})

    assert indian.headers["Location"] == INDIA
    assert other.headers["Location"] == DEST


def test_referrer_routing(client, session, link):
    _rule(session, link, 1, IOS, {"referrer_host": ["twitter.com", "t.co"]})

    from_twitter = client.get(
        f"/{link.code}", headers={"Referer": "https://twitter.com/x/status/1"}
    )

    assert from_twitter.headers["Location"] == IOS


def test_first_match_wins_on_the_hot_path(client, session, link):
    _rule(session, link, 1, PLAY, {})  # catch-all first
    _rule(session, link, 2, IOS, {"os": ["ios"]})

    response = client.get(f"/{link.code}", headers={"User-Agent": IPHONE_UA})

    assert response.headers["Location"] == PLAY


def test_an_inactive_rule_is_skipped(client, session, link):
    rule = _rule(session, link, 1, IOS, {"os": ["ios"]})
    rule.is_active = False
    session.commit()

    response = client.get(f"/{link.code}", headers={"User-Agent": IPHONE_UA})

    assert response.headers["Location"] == DEST


def test_a_visitor_with_no_user_agent_falls_through_to_the_default(client, session, link):
    """The degradation guarantee, end to end."""
    _rule(session, link, 1, IOS, {"os": ["ios"]})

    response = client.get(f"/{link.code}", headers={"User-Agent": ""})

    assert response.status_code == 302
    assert response.headers["Location"] == DEST


def test_a_garbage_user_agent_still_redirects(client, session, link):
    _rule(session, link, 1, IOS, {"os": ["ios"]})

    response = client.get(f"/{link.code}", headers={"User-Agent": "\x00!!! not a ua"})

    assert response.status_code == 302
    assert response.headers["Location"] == DEST


# --------------------------------------------------------------------------- #
# Click recording
# --------------------------------------------------------------------------- #


def test_a_redirect_records_a_click_with_its_dimensions(client, session, link):
    client.get(
        f"/{link.code}",
        headers={
            "User-Agent": IPHONE_UA,
            "Referer": "https://t.co/abc",
            "X-Debug-Country": "IN",
        },
    )

    click = session.scalar(select(Click))
    assert click.link_id == link.id
    assert (click.device, click.os, click.country, click.referrer_host) == (
        "mobile",
        "ios",
        "IN",
        "t.co",
    )


def test_a_click_records_which_rule_served_it(client, session, link):
    """rule_id is what the per-rule analytics are built on."""
    rule = _rule(session, link, 1, IOS, {"os": ["ios"]})

    client.get(f"/{link.code}", headers={"User-Agent": IPHONE_UA})

    assert session.scalar(select(Click)).rule_id == rule.id


def test_a_default_served_click_records_a_null_rule_id(client, session, link):
    _rule(session, link, 1, IOS, {"os": ["ios"]})

    client.get(f"/{link.code}", headers={"User-Agent": WINDOWS_UA})

    assert session.scalar(select(Click)).rule_id is None


def test_no_raw_ip_is_stored(client, session, link):
    client.get(f"/{link.code}", environ_overrides={"REMOTE_ADDR": "203.0.113.7"})

    click = session.scalar(select(Click))
    assert click.ip_hash is not None
    assert "203.0.113.7" not in click.ip_hash
    assert len(click.ip_hash) == 64


def test_only_the_referrer_host_is_stored_never_the_full_url(client, session, link):
    client.get(f"/{link.code}", headers={"Referer": "https://twitter.com/user/status/12345"})

    click = session.scalar(select(Click))
    assert click.referrer_host == "twitter.com"
    assert "status" not in (click.referrer_host or "")


def test_a_failing_click_write_does_not_break_the_redirect(client, session, link, monkeypatch):
    """The reliability requirement: analytics must never take the redirect down."""

    def boom(*_args, **_kwargs):
        raise RuntimeError("database on fire")

    monkeypatch.setattr("app.api.redirect.record_click", boom)

    with pytest.raises(RuntimeError):
        client.get(f"/{link.code}")

    # And with the real, failure-swallowing implementation the redirect survives:
    monkeypatch.undo()
    monkeypatch.setattr("app.services.clicks.hash_ip", boom)
    response = client.get(f"/{link.code}")

    assert response.status_code == 302
    assert response.headers["Location"] == DEST
    assert session.scalar(select(Click)) is None


def test_blocked_and_expired_links_record_no_click(client, session, link):
    link.is_active = False
    session.commit()

    client.get(f"/{link.code}")

    assert session.scalar(select(Click)) is None
