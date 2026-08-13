"""Transactional rule reordering.

`UNIQUE (link_id, priority)` makes this genuinely hard, which is why the
constraint is there. Two problems have to be solved at once:

**1. Transient collisions inside a single reorder.** Swapping priorities 1 and 2
means one row briefly holds a value another row still holds. The constraint is
checked per row, immediately, so a naive in-place update raises IntegrityError
(there is a test asserting exactly that, so the constraint is provably doing
work). The fix here is a **two-phase update inside one transaction**: negate
every priority first — negation is injective, so the negated set stays unique and
cannot collide with the positive target values — then assign the final 1..N.

**2. Concurrent reorders of the same link.** Two requests interleaving their
phases would corrupt the ordering even though each is individually correct. The
fix is `SELECT ... FOR UPDATE` on the parent **link** row, taken before anything
is read, so concurrent reorders of one link serialise while reorders of different
links stay fully parallel.

*Alternative considered:* making the constraint `DEFERRABLE INITIALLY DEFERRED`,
so it is only checked at COMMIT and a single UPDATE pass would work. Rejected
because an immediate constraint fails loudly the moment any other code path tries
to write a duplicate priority, and that early failure is worth more than saving
one UPDATE in the one place that legitimately needs to shuffle.
"""

from collections.abc import Sequence

from flask_smorest import abort
from sqlalchemy import select, update

from app.extensions import db
from app.models import Link, RoutingRule
from app.services import cache


def reorder_rules(link_id: int, rule_ids: Sequence[int]) -> list[RoutingRule]:
    """Assign priorities 1..N in the given order. Returns the rules, reordered.

    `rule_ids` must be exactly the link's rules — no extras, no omissions, no
    duplicates. A partial list is rejected rather than guessed at, because every
    interpretation of "the rest" would be a silent reordering the caller did not
    ask for.
    """
    # Taken first, before any read: this is what serialises concurrent reorders
    # of the same link. Locking the parent row rather than the rules means we do
    # not depend on the set of rules staying stable while we work.
    db.session.execute(select(Link.id).where(Link.id == link_id).with_for_update())

    existing_ids = set(
        db.session.scalars(select(RoutingRule.id).where(RoutingRule.link_id == link_id)).all()
    )

    if len(set(rule_ids)) != len(rule_ids):
        abort(422, message="rule_ids contains duplicates")

    submitted = set(rule_ids)
    if submitted != existing_ids:
        missing = sorted(existing_ids - submitted)
        unknown = sorted(submitted - existing_ids)
        abort(
            422,
            message=(
                "rule_ids must list exactly this link's rules. "
                f"Missing: {missing or 'none'}. Not on this link: {unknown or 'none'}."
            ),
        )

    # Phase 1: park every priority in negative space. Negation preserves
    # uniqueness, so this cannot collide with itself, and negatives cannot
    # collide with the 1..N we are about to assign.
    db.session.execute(
        update(RoutingRule)
        .where(RoutingRule.link_id == link_id)
        .values(priority=-RoutingRule.priority)
    )

    # Phase 2: assign the final order. Every target value is free because all
    # current values are negative.
    for position, rule_id in enumerate(rule_ids, start=1):
        db.session.execute(
            update(RoutingRule).where(RoutingRule.id == rule_id).values(priority=position)
        )

    db.session.commit()

    # Easy one to forget: reordering changes no destination, only the order they
    # are evaluated in — which is exactly what the cached blob encodes.
    cache.invalidate_link_id(link_id)

    return list(
        db.session.scalars(
            select(RoutingRule).where(RoutingRule.link_id == link_id).order_by(RoutingRule.priority)
        ).all()
    )
