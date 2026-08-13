"""⭐ Transactional rule reordering under concurrency.

`test_two_concurrent_reorders_cannot_corrupt_the_ordering` is the test the plan
says never to cut, and the one worth walking an interviewer through.

Never cut this file.
"""

import threading

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Link, RoutingRule
from app.services.reorder import reorder_rules

DEST = "https://example.com/landing"
ORDER_URL = "/api/links/{}/rules/order"


@pytest.fixture()
def link(session, user) -> Link:
    row = Link(code="reorder", owner_id=user.id, default_url=DEST)
    session.add(row)
    session.commit()
    return row


@pytest.fixture()
def rules(session, link) -> list[RoutingRule]:
    rows = [
        RoutingRule(
            link_id=link.id,
            priority=position,
            destination_url=f"https://example.com/rule-{position}",
            conditions={},
        )
        for position in range(1, 6)
    ]
    session.add_all(rows)
    session.commit()
    return rows


def _priorities(session, link_id: int) -> dict[int, int]:
    return {
        rule.id: rule.priority
        for rule in session.scalars(select(RoutingRule).where(RoutingRule.link_id == link_id)).all()
    }


# --------------------------------------------------------------------------- #
# The constraint is genuinely doing work
# --------------------------------------------------------------------------- #


def test_a_naive_in_place_swap_violates_the_constraint(session, link, rules):
    """Why the two-phase update exists.

    If this ever stops raising, `UNIQUE (link_id, priority)` has been weakened and
    the reordering logic is no longer protecting anything.
    """
    first, second = rules[0], rules[1]

    with pytest.raises(IntegrityError):
        session.execute(
            update(RoutingRule).where(RoutingRule.id == first.id).values(priority=second.priority)
        )
        session.flush()

    session.rollback()


# --------------------------------------------------------------------------- #
# Correctness of a single reorder
# --------------------------------------------------------------------------- #


def test_reorder_assigns_priorities_in_the_submitted_order(app, session, link, rules):
    reversed_ids = [rule.id for rule in reversed(rules)]

    reorder_rules(link.id, reversed_ids)

    session.expire_all()
    priorities = _priorities(session, link.id)
    assert [priorities[rule_id] for rule_id in reversed_ids] == [1, 2, 3, 4, 5]


def test_reorder_leaves_priorities_contiguous_from_one(app, session, link, rules):
    reorder_rules(link.id, [rule.id for rule in reversed(rules)])

    session.expire_all()
    assert sorted(_priorities(session, link.id).values()) == [1, 2, 3, 4, 5]


def test_a_swap_of_two_adjacent_rules_succeeds(app, session, link, rules):
    """The exact case a drag-and-drop of one row produces, and the case that
    breaks a naive implementation."""
    ids = [rule.id for rule in rules]
    swapped = [ids[1], ids[0], *ids[2:]]

    reorder_rules(link.id, swapped)

    session.expire_all()
    priorities = _priorities(session, link.id)
    assert priorities[ids[1]] == 1
    assert priorities[ids[0]] == 2


def test_reorder_is_idempotent(app, session, link, rules):
    ids = [rule.id for rule in rules]

    reorder_rules(link.id, ids)
    first = _priorities(session, link.id)
    reorder_rules(link.id, ids)
    session.expire_all()

    assert _priorities(session, link.id) == first


def test_reorder_does_not_touch_another_links_rules(app, session, user, link, rules):
    other = Link(code="other-1", owner_id=user.id, default_url=DEST)
    session.add(other)
    session.commit()
    foreign = RoutingRule(
        link_id=other.id, priority=1, destination_url="https://other.example", conditions={}
    )
    session.add(foreign)
    session.commit()

    reorder_rules(link.id, [rule.id for rule in reversed(rules)])

    session.expire_all()
    assert session.get(RoutingRule, foreign.id).priority == 1


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


def test_a_partial_list_is_rejected(client, auth_headers, link, rules):
    """Rejected rather than guessed at: every interpretation of "the rest" would
    be a silent reordering the caller did not ask for."""
    partial = [rules[0].id, rules[1].id]

    response = client.put(
        ORDER_URL.format(link.id), json={"rule_ids": partial}, headers=auth_headers
    )

    assert response.status_code == 422


def test_duplicate_ids_are_rejected(client, auth_headers, link, rules):
    ids = [rule.id for rule in rules]

    response = client.put(
        ORDER_URL.format(link.id),
        json={"rule_ids": [ids[0], ids[0], *ids[1:]]},
        headers=auth_headers,
    )

    assert response.status_code == 422


def test_a_rule_from_another_link_is_rejected(client, auth_headers, session, user, link, rules):
    other = Link(code="other-2", owner_id=user.id, default_url=DEST)
    session.add(other)
    session.commit()
    foreign = RoutingRule(
        link_id=other.id, priority=1, destination_url="https://other.example", conditions={}
    )
    session.add(foreign)
    session.commit()

    response = client.put(
        ORDER_URL.format(link.id),
        json={"rule_ids": [*[r.id for r in rules], foreign.id]},
        headers=auth_headers,
    )

    assert response.status_code == 422


def test_a_rejected_reorder_changes_nothing(client, auth_headers, session, link, rules):
    before = _priorities(session, link.id)

    client.put(ORDER_URL.format(link.id), json={"rule_ids": [rules[0].id]}, headers=auth_headers)

    session.expire_all()
    assert _priorities(session, link.id) == before


# --------------------------------------------------------------------------- #
# Route behaviour
# --------------------------------------------------------------------------- #


def test_reorder_over_http_returns_the_new_order(client, auth_headers, link, rules):
    reversed_ids = [rule.id for rule in reversed(rules)]

    response = client.put(
        ORDER_URL.format(link.id), json={"rule_ids": reversed_ids}, headers=auth_headers
    )

    assert response.status_code == 200
    body = response.get_json()
    assert [rule["id"] for rule in body] == reversed_ids
    assert [rule["priority"] for rule in body] == [1, 2, 3, 4, 5]


def test_non_owner_cannot_reorder(client, other_auth_headers, link, rules):
    response = client.put(
        ORDER_URL.format(link.id),
        json={"rule_ids": [rule.id for rule in reversed(rules)]},
        headers=other_auth_headers,
    )

    assert response.status_code == 403


def test_reorder_requires_authentication(client, link, rules):
    response = client.put(ORDER_URL.format(link.id), json={"rule_ids": [rule.id for rule in rules]})

    assert response.status_code == 401


def test_reordering_changes_which_rule_wins_a_redirect(client, auth_headers, session, link):
    """End to end: the ordering is not cosmetic, it decides the destination."""
    catch_all = RoutingRule(
        link_id=link.id, priority=1, destination_url="https://catch.example", conditions={}
    )
    ios = RoutingRule(
        link_id=link.id,
        priority=2,
        destination_url="https://ios.example",
        conditions={"os": ["ios"]},
    )
    session.add_all([catch_all, ios])
    session.commit()

    iphone = {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
        )
    }

    # Catch-all is first, so it wins even though the iOS rule also matches.
    assert client.get(f"/{link.code}", headers=iphone).headers["Location"] == (
        "https://catch.example"
    )

    client.put(
        ORDER_URL.format(link.id),
        json={"rule_ids": [ios.id, catch_all.id]},
        headers=auth_headers,
    )

    assert client.get(f"/{link.code}", headers=iphone).headers["Location"] == "https://ios.example"


# --------------------------------------------------------------------------- #
# ⭐ Concurrency
# --------------------------------------------------------------------------- #


def test_two_concurrent_reorders_cannot_corrupt_the_ordering(app, session, link, rules):
    """⭐ Two threads reorder the same link at the same instant.

    Both submit a different, valid permutation. `SELECT ... FOR UPDATE` on the
    link row makes them serialise, so:

    * neither raises IntegrityError on `UNIQUE (link_id, priority)`
    * the final state is exactly priorities 1..5, one per rule
    * the final state equals one of the two submitted orders — a lost update is
      acceptable here (last writer wins), a *corrupted* ordering is not

    A `threading.Barrier` releases both threads at the same moment, so they are
    genuinely contending rather than accidentally running in sequence.
    """
    link_id = link.id
    ids = [rule.id for rule in rules]
    order_a = list(reversed(ids))
    order_b = [*ids[1:], ids[0]]

    errors: list[BaseException] = []
    start = threading.Barrier(2, timeout=15)

    def worker(order: list[int]) -> None:
        try:
            start.wait()
            with app.app_context():
                try:
                    reorder_rules(link_id, order)
                finally:
                    # Inside the context: Flask-SQLAlchemy scopes the session by
                    # app-context id, so remove() outside it raises.
                    db.session.remove()
        except BaseException as exc:  # noqa: BLE001 - reported back to the main thread
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(order,)) for order in (order_a, order_b)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), "a reorder deadlocked"

    assert errors == [], f"concurrent reorder failed: {errors!r}"

    session.expire_all()
    final = _priorities(session, link_id)

    # No duplicate priorities, and a contiguous 1..N.
    assert sorted(final.values()) == [1, 2, 3, 4, 5]

    # And the result is one of the two intended orders, not an interleaving.
    resulting_order = [rule_id for rule_id, _ in sorted(final.items(), key=lambda kv: kv[1])]
    assert resulting_order in (order_a, order_b), resulting_order


def test_concurrent_reorders_of_different_links_do_not_block_each_other(app, session, user):
    """The lock is per link, so unrelated links stay fully parallel."""
    links = []
    for index in range(2):
        row = Link(code=f"par-{index}", owner_id=user.id, default_url=DEST)
        session.add(row)
        session.commit()
        rule_rows = [
            RoutingRule(
                link_id=row.id,
                priority=position,
                destination_url=f"https://example.com/{index}-{position}",
                conditions={},
            )
            for position in range(1, 4)
        ]
        session.add_all(rule_rows)
        session.commit()
        links.append((row.id, [r.id for r in rule_rows]))

    errors: list[BaseException] = []
    start = threading.Barrier(2, timeout=15)

    def worker(link_id: int, rule_ids: list[int]) -> None:
        try:
            start.wait()
            with app.app_context():
                try:
                    reorder_rules(link_id, list(reversed(rule_ids)))
                finally:
                    db.session.remove()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(link_id, rule_ids)) for link_id, rule_ids in links
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []

    session.expire_all()
    for link_id, rule_ids in links:
        final = _priorities(session, link_id)
        assert sorted(final.values()) == [1, 2, 3]
        assert [rid for rid, _ in sorted(final.items(), key=lambda kv: kv[1])] == list(
            reversed(rule_ids)
        )
