"""Rules CRUD, condition validation, and the "preview as" simulator."""

import pytest

DEST = "https://example.com/landing"
IOS = "https://apps.apple.com/app"
PLAY = "https://play.google.com/store"


@pytest.fixture()
def link_id(client, auth_headers) -> int:
    response = client.post(
        "/api/links", json={"default_url": DEST, "code": "rules01"}, headers=auth_headers
    )
    assert response.status_code == 201
    return response.get_json()["id"]


def _add_rule(client, headers, link_id, destination=IOS, conditions=None, **extra) -> dict:
    payload = {"destination_url": destination, "conditions": conditions or {}} | extra
    response = client.post(f"/api/links/{link_id}/rules", json=payload, headers=headers)
    assert response.status_code == 201, response.get_json()
    return response.get_json()


# --------------------------------------------------------------------------- #
# Create and list
# --------------------------------------------------------------------------- #


def test_rules_are_appended_at_the_lowest_priority(client, auth_headers, link_id):
    first = _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})
    second = _add_rule(client, auth_headers, link_id, PLAY, {"os": ["android"]})

    assert first["priority"] == 1
    assert second["priority"] == 2


def test_rules_are_listed_in_evaluation_order(client, auth_headers, link_id):
    _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})
    _add_rule(client, auth_headers, link_id, PLAY, {"os": ["android"]})

    response = client.get(f"/api/links/{link_id}/rules", headers=auth_headers)

    assert [r["priority"] for r in response.get_json()] == [1, 2]


def test_conditions_default_to_a_catch_all(client, auth_headers, link_id):
    rule = _add_rule(client, auth_headers, link_id, IOS)

    assert rule["conditions"] == {}


def test_a_rule_can_be_created_inactive(client, auth_headers, link_id):
    rule = _add_rule(client, auth_headers, link_id, IOS, {}, is_active=False)

    assert rule["is_active"] is False


# --------------------------------------------------------------------------- #
# Condition validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "conditions",
    [
        {"device": ["mobile"]},
        {"os": ["ios", "android"]},
        {"country": ["IN", "NP", "LK"]},
        {"referrer_host": ["twitter.com", "t.co"]},
        {"hours": [9, 18]},
        {"hours": [22, 6], "tz": "Asia/Kolkata"},
        {"device": ["mobile"], "os": ["ios"], "country": ["US"]},
        {},
    ],
)
def test_valid_conditions_are_accepted(client, auth_headers, link_id, conditions):
    _add_rule(client, auth_headers, link_id, IOS, conditions)


@pytest.mark.parametrize(
    "conditions",
    [
        {"devise": ["mobile"]},  # typo would fail closed and never fire
        {"device": ["phone"]},  # not in the stored vocabulary
        {"os": ["symbian"]},
        {"device": []},  # empty list matches nothing
        {"device": "mobile"},  # must be a list at the API boundary
        {"country": ["INDIA"]},  # must be alpha-2
        {"country": ["I1"]},
        {"hours": [9]},
        {"hours": [9, 18, 20]},
        {"hours": [9, 99]},
        {"hours": ["9", "18"]},
        {"tz": "Asia/Kolkata"},  # tz without hours does nothing
        {"hours": [9, 18], "tz": "Mars/Olympus_Mons"},
    ],
)
def test_invalid_conditions_are_rejected(client, auth_headers, link_id, conditions):
    """Rejected at write time rather than failing closed silently at redirect time."""
    response = client.post(
        f"/api/links/{link_id}/rules",
        json={"destination_url": IOS, "conditions": conditions},
        headers=auth_headers,
    )

    assert response.status_code == 422


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "not-a-url"])
def test_rule_destinations_must_be_http(client, auth_headers, link_id, url):
    response = client.post(
        f"/api/links/{link_id}/rules",
        json={"destination_url": url, "conditions": {}},
        headers=auth_headers,
    )

    assert response.status_code == 422


# --------------------------------------------------------------------------- #
# Update and delete
# --------------------------------------------------------------------------- #


def test_a_rule_can_be_updated(client, auth_headers, link_id):
    rule = _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})

    response = client.patch(
        f"/api/rules/{rule['id']}",
        json={"destination_url": PLAY, "conditions": {"os": ["android"]}, "is_active": False},
        headers=auth_headers,
    )

    body = response.get_json()
    assert body["destination_url"] == PLAY
    assert body["conditions"] == {"os": ["android"]}
    assert body["is_active"] is False


def test_priority_cannot_be_changed_through_patch(client, auth_headers, link_id):
    """Reordering is a transactional whole-list operation, not a per-rule field."""
    rule = _add_rule(client, auth_headers, link_id, IOS)

    response = client.patch(f"/api/rules/{rule['id']}", json={"priority": 5}, headers=auth_headers)

    assert response.status_code == 422


def test_a_rule_can_be_deleted(client, auth_headers, link_id):
    rule = _add_rule(client, auth_headers, link_id, IOS)

    assert client.delete(f"/api/rules/{rule['id']}", headers=auth_headers).status_code == 204
    assert client.get(f"/api/links/{link_id}/rules", headers=auth_headers).get_json() == []


def test_a_priority_gap_after_deletion_is_harmless(client, auth_headers, link_id):
    """The engine sorts by priority and never assumes contiguity."""
    first = _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})
    _add_rule(client, auth_headers, link_id, PLAY, {"os": ["android"]})
    client.delete(f"/api/rules/{first['id']}", headers=auth_headers)

    third = _add_rule(client, auth_headers, link_id, DEST)

    assert third["priority"] == 3


# --------------------------------------------------------------------------- #
# Owner isolation
# --------------------------------------------------------------------------- #


def test_non_owner_cannot_list_rules(client, auth_headers, other_auth_headers, link_id):
    response = client.get(f"/api/links/{link_id}/rules", headers=other_auth_headers)

    assert response.status_code == 403


def test_non_owner_cannot_add_a_rule(client, auth_headers, other_auth_headers, link_id):
    response = client.post(
        f"/api/links/{link_id}/rules",
        json={"destination_url": IOS, "conditions": {}},
        headers=other_auth_headers,
    )

    assert response.status_code == 403


def test_non_owner_cannot_patch_a_rule(client, auth_headers, other_auth_headers, link_id):
    rule = _add_rule(client, auth_headers, link_id, IOS)

    response = client.patch(
        f"/api/rules/{rule['id']}", json={"destination_url": PLAY}, headers=other_auth_headers
    )

    assert response.status_code == 403


def test_non_owner_cannot_delete_a_rule(client, auth_headers, other_auth_headers, link_id):
    rule = _add_rule(client, auth_headers, link_id, IOS)

    response = client.delete(f"/api/rules/{rule['id']}", headers=other_auth_headers)

    assert response.status_code == 403


def test_rule_routes_require_authentication(client, auth_headers, link_id):
    rule = _add_rule(client, auth_headers, link_id, IOS)

    assert client.get(f"/api/links/{link_id}/rules").status_code == 401
    assert client.post(f"/api/links/{link_id}/rules", json={}).status_code == 401
    assert client.patch(f"/api/rules/{rule['id']}", json={}).status_code == 401
    assert client.delete(f"/api/rules/{rule['id']}").status_code == 401


# --------------------------------------------------------------------------- #
# The simulator
# --------------------------------------------------------------------------- #


def _simulate(client, headers, link_id, **visitor) -> dict:
    response = client.post(f"/api/links/{link_id}/simulate", json=visitor, headers=headers)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def test_simulate_reports_the_winning_rule(client, auth_headers, link_id):
    ios_rule = _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})
    _add_rule(client, auth_headers, link_id, PLAY, {"os": ["android"]})

    result = _simulate(client, auth_headers, link_id, device="mobile", os="ios")

    assert result["destination_url"] == IOS
    assert result["matched_rule_id"] == ios_rule["id"]
    assert result["matched"] is True


def test_simulate_falls_back_to_the_default(client, auth_headers, link_id):
    _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})

    result = _simulate(client, auth_headers, link_id, device="desktop", os="windows")

    assert result["destination_url"] == DEST
    assert result["matched_rule_id"] is None
    assert result["matched"] is False


def test_simulate_with_an_empty_visitor_hits_the_default(client, auth_headers, link_id):
    _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})

    assert _simulate(client, auth_headers, link_id)["matched"] is False


def test_simulate_respects_first_match_wins(client, auth_headers, link_id):
    """Same guarantee as the redirect, because it calls the same function."""
    catch_all = _add_rule(client, auth_headers, link_id, PLAY, {})
    _add_rule(client, auth_headers, link_id, IOS, {"os": ["ios"]})

    result = _simulate(client, auth_headers, link_id, device="mobile", os="ios")

    assert result["matched_rule_id"] == catch_all["id"]


def test_simulate_validates_the_visitor(client, auth_headers, link_id):
    response = client.post(
        f"/api/links/{link_id}/simulate", json={"device": "phone"}, headers=auth_headers
    )

    assert response.status_code == 422


def test_non_owner_cannot_simulate(client, auth_headers, other_auth_headers, link_id):
    response = client.post(
        f"/api/links/{link_id}/simulate", json={"os": "ios"}, headers=other_auth_headers
    )

    assert response.status_code == 403
