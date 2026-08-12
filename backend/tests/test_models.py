"""Schema-level guarantees.

These assert behaviour enforced by Postgres, not by Python. They are the
foundation the step-5 concurrency test builds on: if the unique constraint were
missing, that test would pass for the wrong reason.
"""

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.models import Click, Link, RoutingRule, User


def _user(session, email: str = "owner@example.com") -> User:
    user = User(email=email, password_hash="not-a-real-hash")
    session.add(user)
    session.commit()
    return user


def _link(session, owner: User, code: str = "abc1234") -> Link:
    link = Link(code=code, owner_id=owner.id, default_url="https://example.com")
    session.add(link)
    session.commit()
    return link


def test_email_uniqueness_is_case_insensitive(session):
    """CITEXT means the DB rejects a differently-cased duplicate."""
    _user(session, "Owner@Example.com")

    session.add(User(email="owner@example.com", password_hash="x"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_link_defaults_are_applied_by_the_database(session):
    link = _link(session, _user(session))
    session.refresh(link)

    assert link.is_active is True
    assert link.safety_status == "pending"
    assert link.created_at is not None


def test_duplicate_rule_priority_is_rejected(session):
    """UNIQUE (link_id, priority) — the constraint that forces transactional reordering."""
    link = _link(session, _user(session))
    session.add(RoutingRule(link_id=link.id, priority=1, destination_url="https://a.example"))
    session.commit()

    session.add(RoutingRule(link_id=link.id, priority=1, destination_url="https://b.example"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_same_priority_allowed_on_different_links(session):
    """The constraint is scoped per link, not global."""
    owner = _user(session)
    first = _link(session, owner, code="aaaaaaa")
    second = _link(session, owner, code="bbbbbbb")

    session.add_all(
        [
            RoutingRule(link_id=first.id, priority=1, destination_url="https://a.example"),
            RoutingRule(link_id=second.id, priority=1, destination_url="https://b.example"),
        ]
    )
    session.commit()

    assert len(session.scalars(select(RoutingRule)).all()) == 2


def test_empty_conditions_default_to_catch_all(session):
    """`{}` is a valid catch-all rule, so it must be the column default."""
    link = _link(session, _user(session))
    rule = RoutingRule(link_id=link.id, priority=1, destination_url="https://a.example")
    session.add(rule)
    session.commit()
    session.refresh(rule)

    assert rule.conditions == {}


def test_deleting_a_link_cascades_to_rules_and_clicks(session):
    link = _link(session, _user(session))
    rule = RoutingRule(link_id=link.id, priority=1, destination_url="https://a.example")
    session.add(rule)
    session.commit()
    session.add(Click(link_id=link.id, rule_id=rule.id))
    session.commit()

    # Core delete, so we exercise the DB's ON DELETE CASCADE rather than the ORM's.
    session.execute(delete(Link).where(Link.id == link.id))
    session.commit()

    assert session.scalars(select(RoutingRule)).all() == []
    assert session.scalars(select(Click)).all() == []


def test_deleting_a_rule_keeps_the_click_but_nulls_the_rule_id(session):
    """Click history must survive rule deletion — it is the analytics record."""
    link = _link(session, _user(session))
    rule = RoutingRule(link_id=link.id, priority=1, destination_url="https://a.example")
    session.add(rule)
    session.commit()
    session.add(Click(link_id=link.id, rule_id=rule.id))
    session.commit()

    session.execute(delete(RoutingRule).where(RoutingRule.id == rule.id))
    session.commit()

    clicks = session.scalars(select(Click)).all()
    assert len(clicks) == 1
    assert clicks[0].rule_id is None
