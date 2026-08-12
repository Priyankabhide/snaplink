"""Click recording: the privacy guarantees, and the never-fail guarantee."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models import Click, Link
from app.services.clicks import hash_ip, record_click
from app.services.router import VisitorContext

IP = "203.0.113.7"


def _link(session, user) -> Link:
    link = Link(code="clicks1", owner_id=user.id, default_url="https://example.com")
    session.add(link)
    session.commit()
    return link


# --------------------------------------------------------------------------- #
# IP hashing
# --------------------------------------------------------------------------- #


def test_the_raw_ip_is_never_the_stored_value(app):
    with app.app_context():
        digest = hash_ip(IP)

    assert digest is not None
    assert IP not in digest
    assert len(digest) == 64  # sha256 hex


def test_the_same_ip_on_the_same_day_hashes_consistently(app):
    """Needed for per-day unique-visitor counts to mean anything."""
    day = datetime(2026, 8, 12, tzinfo=UTC)

    with app.app_context():
        assert hash_ip(IP, on=day) == hash_ip(IP, on=day)


def test_the_same_ip_on_different_days_hashes_differently(app):
    """The daily rotation — this is what stops cross-day correlation."""
    day = datetime(2026, 8, 12, tzinfo=UTC)

    with app.app_context():
        assert hash_ip(IP, on=day) != hash_ip(IP, on=day + timedelta(days=1))


def test_different_ips_hash_differently(app):
    day = datetime(2026, 8, 12, tzinfo=UTC)

    with app.app_context():
        assert hash_ip(IP, on=day) != hash_ip("198.51.100.4", on=day)


def test_a_missing_ip_hashes_to_none(app):
    with app.app_context():
        assert hash_ip(None) is None
        assert hash_ip("") is None


# --------------------------------------------------------------------------- #
# Recording
# --------------------------------------------------------------------------- #


def test_a_click_stores_the_visitor_dimensions(app, session, user):
    link = _link(session, user)
    visitor = VisitorContext(device="mobile", os="ios", country="IN", referrer_host="t.co")

    assert record_click(link.id, None, visitor) is True

    click = session.scalar(select(Click))
    assert click.link_id == link.id
    assert (click.device, click.os, click.country, click.referrer_host) == (
        "mobile",
        "ios",
        "IN",
        "t.co",
    )


def test_a_null_rule_id_records_that_the_default_served_the_visit(app, session, user):
    """None is meaningful data here, not a missing value."""
    link = _link(session, user)

    record_click(link.id, None, VisitorContext())

    assert session.scalar(select(Click)).rule_id is None


def test_recording_failure_is_swallowed_rather_than_raised(app, session, user):
    """A broken analytics write must never be able to fail a redirect."""
    _link(session, user)

    # A link id that violates the foreign key, so the INSERT genuinely fails.
    assert record_click(999_999, None, VisitorContext()) is False


def test_the_session_is_usable_after_a_failed_recording(app, session, user):
    """The rollback matters: a poisoned session would break the next request."""
    link = _link(session, user)

    record_click(999_999, None, VisitorContext())

    assert record_click(link.id, None, VisitorContext()) is True
    assert session.scalar(select(Click)) is not None
