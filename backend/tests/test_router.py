"""⭐ The rule-precedence table.

The engine is pure, so these run with no app, no database and no HTTP. That is
the point: the rules that decide where a visitor lands are exhaustively
enumerable, and cheap enough to enumerate.

Never cut this file.
"""

from datetime import UTC, datetime

import pytest

from app.services.router import (
    CompiledRule,
    VisitorContext,
    evaluate,
    matches,
    resolve_destination,
)

DEFAULT = "https://example.com/default"
IOS = "https://apps.apple.com/app"
PLAY = "https://play.google.com/store"
INDIA = "https://example.in/localised"

IPHONE = VisitorContext(device="mobile", os="ios", country="US", referrer_host="twitter.com")
ANDROID = VisitorContext(device="mobile", os="android", country="US")
DESKTOP = VisitorContext(device="desktop", os="windows", country="US")
UNKNOWN = VisitorContext()


def rule(priority: int, destination: str, conditions=None, is_active=True, id=None) -> CompiledRule:
    return CompiledRule(
        priority=priority,
        destination_url=destination,
        conditions=conditions or {},
        is_active=is_active,
        id=id if id is not None else priority,
    )


# --------------------------------------------------------------------------- #
# matches(): one condition object against one visitor
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("conditions", "visitor", "expected"),
    [
        # catch-all
        ({}, IPHONE, True),
        ({}, UNKNOWN, True),
        (None, UNKNOWN, True),
        # single dimension, single value
        ({"device": ["mobile"]}, IPHONE, True),
        ({"device": ["desktop"]}, IPHONE, False),
        ({"os": ["ios"]}, IPHONE, True),
        ({"os": ["android"]}, IPHONE, False),
        # list membership is OR
        ({"os": ["ios", "android"]}, IPHONE, True),
        ({"os": ["ios", "android"]}, ANDROID, True),
        ({"os": ["ios", "android"]}, DESKTOP, False),
        ({"country": ["IN", "NP", "LK"]}, VisitorContext(country="NP"), True),
        ({"country": ["IN", "NP", "LK"]}, VisitorContext(country="US"), False),
        # multiple keys are AND
        ({"device": ["mobile"], "os": ["ios"]}, IPHONE, True),
        ({"device": ["mobile"], "os": ["android"]}, IPHONE, False),
        ({"device": ["desktop"], "os": ["ios"]}, IPHONE, False),
        # case insensitivity, both directions
        ({"country": ["in"]}, VisitorContext(country="IN"), True),
        ({"os": ["IOS"]}, IPHONE, True),
        ({"device": ["  mobile  "]}, IPHONE, True),
        # referrer host
        ({"referrer_host": ["twitter.com", "t.co"]}, IPHONE, True),
        ({"referrer_host": ["facebook.com"]}, IPHONE, False),
        # an unknown visitor value never satisfies a constraint on that dimension
        ({"device": ["mobile"]}, UNKNOWN, False),
        ({"os": ["ios"]}, UNKNOWN, False),
        ({"country": ["IN"]}, UNKNOWN, False),
        ({"referrer_host": ["t.co"]}, VisitorContext(device="mobile"), False),
        # unrecognised keys fail closed rather than becoming a catch-all
        ({"devise": ["mobile"]}, IPHONE, False),
        ({"device": ["mobile"], "typo": ["x"]}, IPHONE, False),
        # a scalar instead of a list is still accepted
        ({"device": "mobile"}, IPHONE, True),
    ],
)
def test_condition_matching(conditions, visitor, expected):
    assert matches(conditions, visitor) is expected


# --------------------------------------------------------------------------- #
# Time windows
# --------------------------------------------------------------------------- #


def at(hour: int, tz=UTC) -> VisitorContext:
    return VisitorContext(now=datetime(2026, 8, 12, hour, 30, tzinfo=tz))


@pytest.mark.parametrize(
    ("window", "hour", "expected"),
    [
        ([9, 18], 9, True),  # start is inclusive
        ([9, 18], 12, True),
        ([9, 18], 17, True),
        ([9, 18], 18, False),  # end is exclusive
        ([9, 18], 8, False),
        ([9, 18], 23, False),
        # wrapping past midnight, so an overnight window is expressible
        ([22, 6], 23, True),
        ([22, 6], 2, True),
        ([22, 6], 22, True),
        ([22, 6], 6, False),
        ([22, 6], 12, False),
    ],
)
def test_hour_windows(window, hour, expected):
    assert matches({"hours": window}, at(hour)) is expected


def test_hours_are_evaluated_in_the_rules_timezone():
    """03:30 UTC is 09:00 in Kolkata, so a 9-18 IST window must match."""
    visitor = VisitorContext(now=datetime(2026, 8, 12, 3, 30, tzinfo=UTC))

    assert matches({"hours": [9, 18], "tz": "Asia/Kolkata"}, visitor) is True
    assert matches({"hours": [9, 18]}, visitor) is False  # same instant, UTC


def test_an_unresolvable_timezone_does_not_match():
    """Degrade to no-match rather than crashing or silently using the wrong zone."""
    assert matches({"hours": [9, 18], "tz": "Mars/Olympus_Mons"}, at(12)) is False


@pytest.mark.parametrize(
    "window",
    [[9], [9, 18, 20], "9-18", [9, 99], [-1, 18], None, [], ["9", "x"]],
)
def test_malformed_hour_windows_do_not_match(window):
    assert matches({"hours": window}, at(12)) is False


# --------------------------------------------------------------------------- #
# evaluate(): precedence across a list of rules
# --------------------------------------------------------------------------- #


def test_no_rules_means_no_match():
    assert evaluate([], IPHONE) is None


def test_first_match_wins_not_best_match():
    """Two rules both match; the lower priority number must win outright."""
    rules = [
        rule(1, IOS, {"os": ["ios"]}),
        rule(2, PLAY, {"device": ["mobile"]}),
    ]

    assert evaluate(rules, IPHONE).destination_url == IOS


def test_a_more_specific_later_rule_still_loses():
    """Specificity is not a tiebreaker — order is the only thing that decides."""
    rules = [
        rule(1, PLAY, {"device": ["mobile"]}),
        rule(2, IOS, {"device": ["mobile"], "os": ["ios"], "country": ["US"]}),
    ]

    assert evaluate(rules, IPHONE).destination_url == PLAY


def test_evaluation_order_does_not_depend_on_input_order():
    """Correctness must not rely on the caller having sorted the rules."""
    rules = [
        rule(3, DEFAULT, {}),
        rule(1, IOS, {"os": ["ios"]}),
        rule(2, PLAY, {"device": ["mobile"]}),
    ]

    assert evaluate(rules, IPHONE).destination_url == IOS
    assert evaluate(list(reversed(rules)), IPHONE).destination_url == IOS


def test_non_matching_rules_are_skipped():
    rules = [
        rule(1, IOS, {"os": ["ios"]}),
        rule(2, PLAY, {"os": ["android"]}),
    ]

    assert evaluate(rules, ANDROID).destination_url == PLAY


def test_inactive_rules_are_skipped_even_when_they_match():
    rules = [
        rule(1, IOS, {"os": ["ios"]}, is_active=False),
        rule(2, PLAY, {}),
    ]

    assert evaluate(rules, IPHONE).destination_url == PLAY


def test_empty_conditions_act_as_a_catch_all():
    rules = [
        rule(1, IOS, {"os": ["ios"]}),
        rule(2, DEFAULT, {}),
    ]

    assert evaluate(rules, DESKTOP).destination_url == DEFAULT


def test_a_catch_all_at_top_priority_shadows_everything_below_it():
    """Worth asserting: it is the most common way a user breaks their own routing."""
    rules = [
        rule(1, DEFAULT, {}),
        rule(2, IOS, {"os": ["ios"]}),
    ]

    assert evaluate(rules, IPHONE).destination_url == DEFAULT


def test_non_contiguous_priorities_still_order_correctly():
    """Deleting a rule leaves gaps; the engine must not assume 1,2,3."""
    rules = [
        rule(10, PLAY, {"device": ["mobile"]}),
        rule(5, IOS, {"os": ["ios"]}),
    ]

    assert evaluate(rules, IPHONE).destination_url == IOS


def test_unknown_visitor_falls_through_every_constrained_rule():
    """The degradation guarantee: a visitor we know nothing about hits the default."""
    rules = [
        rule(1, IOS, {"os": ["ios"]}),
        rule(2, PLAY, {"device": ["mobile"]}),
        rule(3, INDIA, {"country": ["IN"]}),
    ]

    assert evaluate(rules, UNKNOWN) is None


# --------------------------------------------------------------------------- #
# resolve_destination(): what the redirect and the simulator both call
# --------------------------------------------------------------------------- #


def test_resolve_returns_the_default_and_a_null_rule_id_when_nothing_matches():
    destination, rule_id = resolve_destination(DEFAULT, [rule(1, IOS, {"os": ["ios"]})], DESKTOP)

    assert destination == DEFAULT
    assert rule_id is None


def test_resolve_reports_which_rule_won():
    """rule_id is what turns '300 clicks' into 'rule 2 served 62% of traffic'."""
    rules = [rule(1, IOS, {"os": ["ios"]}, id=42)]

    destination, rule_id = resolve_destination(DEFAULT, rules, IPHONE)

    assert destination == IOS
    assert rule_id == 42


def test_the_documented_app_store_scenario_end_to_end():
    """The example from the README, asserted rather than described."""
    rules = [
        rule(1, IOS, {"device": ["mobile"], "os": ["ios"]}),
        rule(2, PLAY, {"device": ["mobile"], "os": ["android"]}),
        rule(3, INDIA, {"country": ["IN"]}),
    ]

    assert resolve_destination(DEFAULT, rules, IPHONE)[0] == IOS
    assert resolve_destination(DEFAULT, rules, ANDROID)[0] == PLAY
    assert resolve_destination(DEFAULT, rules, VisitorContext(country="IN"))[0] == INDIA
    assert resolve_destination(DEFAULT, rules, DESKTOP)[0] == DEFAULT
