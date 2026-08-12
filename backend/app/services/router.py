"""The routing engine — the core of the project.

Deliberately pure: no Flask, no SQLAlchemy, no clock of its own. Everything it
needs arrives as arguments, which is what makes the precedence table in
tests/test_router.py cheap to write and exhaustive.

Semantics of a rule's ``conditions`` object:

* every key present must match  ................................. AND
* a list value matches if the visitor's value is in it .......... OR
* ``{}`` matches everything ..................................... catch-all
* rules are evaluated in ascending ``priority`` — FIRST MATCH WINS
* no rule matches → caller falls back to the link's ``default_url``

Two rules that fall out of "everything degrades to default_url":

* an **unknown visitor value never matches** a condition that constrains that
  dimension. An unparseable User-Agent must not accidentally satisfy
  ``{"device": ["mobile"]}``.
* an **unrecognised condition key fails closed**. A typo like ``{"devise": [...]}``
  must not silently become a catch-all that hijacks every visitor.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Dimensions matched by list membership.
MEMBERSHIP_KEYS = frozenset({"device", "os", "country", "referrer_host"})
# `hours` is a range, `tz` modifies `hours` rather than being a dimension itself.
TIME_KEYS = frozenset({"hours", "tz"})
ALLOWED_KEYS = MEMBERSHIP_KEYS | TIME_KEYS

DEVICE_VALUES = frozenset({"mobile", "tablet", "desktop", "bot"})
OS_VALUES = frozenset({"ios", "android", "windows", "macos", "linux"})


@dataclass(frozen=True, slots=True)
class VisitorContext:
    """Everything known about the visitor at redirect time.

    Every field is optional because every one of them can genuinely be unknown:
    a missing User-Agent, no country header, no Referer.
    """

    device: str | None = None
    os: str | None = None
    country: str | None = None
    referrer_host: str | None = None
    now: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class CompiledRule:
    """A rule detached from the ORM.

    The engine takes these rather than model instances so it works identically on
    a database row and on a rule rehydrated from the Redis cache in step 6.
    """

    priority: int
    destination_url: str
    conditions: Mapping[str, Any] = field(default_factory=dict)
    is_active: bool = True
    id: int | None = None

    @classmethod
    def from_model(cls, rule: Any) -> "CompiledRule":
        return cls(
            priority=rule.priority,
            destination_url=rule.destination_url,
            conditions=rule.conditions or {},
            is_active=rule.is_active,
            id=rule.id,
        )


def _norm(value: Any) -> str:
    """Case- and whitespace-insensitive comparison key.

    Lets a rule say "IN" or "in", and a header say either, and still match.
    """
    return str(value).strip().casefold()


def _hours_match(window: Any, visitor: VisitorContext, tz_name: Any) -> bool:
    """Half-open [start, end) on the visitor's local hour, wrapping past midnight.

    [9, 18] is 09:00–17:59. [22, 6] is an overnight window, which is why the
    wrap-around branch exists rather than treating start > end as invalid.
    """
    if not isinstance(window, Sequence) or isinstance(window, str | bytes) or len(window) != 2:
        return False

    try:
        start, end = int(window[0]), int(window[1])
    except (TypeError, ValueError):
        return False

    if not (0 <= start <= 23 and 0 <= end <= 23):
        return False

    tz: ZoneInfo | Any = UTC
    if tz_name is not None:
        try:
            tz = ZoneInfo(str(tz_name))
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            # An unresolvable timezone degrades to no-match rather than crashing
            # the redirect or silently evaluating in the wrong zone.
            return False

    hour = visitor.now.astimezone(tz).hour

    if start <= end:
        return start <= hour < end
    return hour >= start or hour < end


def matches(conditions: Mapping[str, Any] | None, visitor: VisitorContext) -> bool:
    """True if every condition holds for this visitor. ``{}`` / None is a catch-all."""
    if not conditions:
        return True

    for key, expected in conditions.items():
        if key == "tz":
            continue  # handled together with `hours`

        if key == "hours":
            if not _hours_match(expected, visitor, conditions.get("tz")):
                return False
            continue

        if key not in MEMBERSHIP_KEYS:
            return False  # unrecognised key fails closed

        actual = getattr(visitor, key, None)
        if actual is None:
            return False  # unknown visitor value never matches a constraint

        candidates: Iterable[Any] = (
            expected if isinstance(expected, list | tuple | set | frozenset) else [expected]
        )
        if _norm(actual) not in {_norm(item) for item in candidates}:
            return False

    return True


def evaluate(rules: Iterable[Any], visitor: VisitorContext) -> CompiledRule | None:
    """First matching active rule in ascending priority order, or None.

    Sorts defensively: the caller usually supplies rules already ordered by the
    (link_id, priority) index, but correctness here must not depend on that.
    """
    compiled = [r if isinstance(r, CompiledRule) else CompiledRule.from_model(r) for r in rules]

    for rule in sorted(compiled, key=lambda r: r.priority):
        if not rule.is_active:
            continue
        if matches(rule.conditions, visitor):
            return rule

    return None


def resolve_destination(
    default_url: str, rules: Iterable[Any], visitor: VisitorContext
) -> tuple[str, int | None]:
    """Where this visitor goes, and which rule sent them.

    A ``rule_id`` of None means the default URL served the request — which is the
    value the analytics dashboard reports as "default".
    """
    winner = evaluate(rules, visitor)
    if winner is None:
        return default_url, None
    return winner.destination_url, winner.id
