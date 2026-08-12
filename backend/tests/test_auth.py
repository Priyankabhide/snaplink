"""Auth endpoints, and the owner-isolation guarantee.

The isolation tests at the bottom are the ones that must never be cut: a
shortener that lets one account read or edit another account's links is not a
security bug with a workaround, it is the whole product being broken.
"""

import pytest
from werkzeug.exceptions import Forbidden, NotFound

from app.models import Link, RoutingRule
from app.services.ownership import get_owned_link, get_owned_rule
from tests.conftest import PASSWORD

REGISTER = "/api/auth/register"
LOGIN = "/api/auth/login"
ME = "/api/auth/me"


# --------------------------------------------------------------------------- #
# Registration
# --------------------------------------------------------------------------- #


def test_register_returns_a_usable_token(client):
    response = client.post(
        REGISTER,
        json={"email": "new@example.com", "password": PASSWORD, "full_name": "New"},
    )

    assert response.status_code == 201
    token = response.get_json()["access_token"]
    assert token

    me = client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.get_json()["email"] == "new@example.com"


def test_register_never_returns_the_password_hash(client):
    """A hash in a response body is a leak even though it is not plaintext."""
    response = client.post(REGISTER, json={"email": "new@example.com", "password": PASSWORD})

    body = response.get_data(as_text=True)
    assert "password" not in body
    assert "argon2" not in body


def test_duplicate_email_is_rejected(client, user):
    response = client.post(REGISTER, json={"email": user.email, "password": PASSWORD})

    assert response.status_code == 409


def test_duplicate_email_is_rejected_case_insensitively(client, user):
    """CITEXT means Owner@Example.com and owner@example.com are the same account."""
    response = client.post(REGISTER, json={"email": user.email.upper(), "password": PASSWORD})

    assert response.status_code == 409


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": PASSWORD},
        {"email": "a@b.com", "password": "short"},
        {"email": "a@b.com"},
        {"password": PASSWORD},
        {},
    ],
)
def test_register_rejects_invalid_input(client, payload):
    assert client.post(REGISTER, json=payload).status_code == 422


# --------------------------------------------------------------------------- #
# Login
# --------------------------------------------------------------------------- #


def test_login_succeeds_with_correct_password(client, user):
    response = client.post(LOGIN, json={"email": user.email, "password": PASSWORD})

    assert response.status_code == 200
    assert response.get_json()["access_token"]


def test_login_is_case_insensitive_on_email(client, user):
    response = client.post(LOGIN, json={"email": user.email.upper(), "password": PASSWORD})

    assert response.status_code == 200


def test_login_fails_with_wrong_password(client, user):
    response = client.post(LOGIN, json={"email": user.email, "password": "wrong-password"})

    assert response.status_code == 401


def test_login_does_not_reveal_whether_an_email_exists(client, user):
    """Both failures must be indistinguishable, or the endpoint is a user oracle."""
    unknown = client.post(LOGIN, json={"email": "nobody@example.com", "password": PASSWORD})
    wrong_password = client.post(LOGIN, json={"email": user.email, "password": "wrong-password"})

    assert unknown.status_code == wrong_password.status_code == 401
    assert unknown.get_json()["message"] == wrong_password.get_json()["message"]


# --------------------------------------------------------------------------- #
# /me and token handling
# --------------------------------------------------------------------------- #


def test_me_requires_a_token(client):
    assert client.get(ME).status_code == 401


def test_me_rejects_a_garbage_token(client):
    assert client.get(ME, headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401


def test_me_returns_the_authenticated_user(client, auth_headers, user):
    response = client.get(ME, headers=auth_headers)

    assert response.status_code == 200
    body = response.get_json()
    assert body["email"] == user.email
    assert body["full_name"] == "Owner"
    assert "password_hash" not in body


# --------------------------------------------------------------------------- #
# Password hashing
# --------------------------------------------------------------------------- #


def test_password_is_hashed_not_stored(session, user):
    assert user.password_hash != PASSWORD
    assert user.password_hash.startswith("$argon2")
    assert user.check_password(PASSWORD)
    assert not user.check_password("wrong-password")


def test_two_identical_passwords_get_different_hashes(session, user, other_user):
    """Per-password salting: identical passwords must not produce identical hashes."""
    assert user.password_hash != other_user.password_hash


# --------------------------------------------------------------------------- #
# Owner isolation
# --------------------------------------------------------------------------- #


@pytest.fixture()
def owned_link(session, user) -> Link:
    link = Link(code="owned01", owner_id=user.id, default_url="https://example.com")
    session.add(link)
    session.commit()
    return link


@pytest.fixture()
def owned_rule(session, owned_link) -> RoutingRule:
    rule = RoutingRule(link_id=owned_link.id, priority=1, destination_url="https://ios.example")
    session.add(rule)
    session.commit()
    return rule


def test_owner_can_reach_their_own_link(app, owned_link, user):
    assert get_owned_link(owned_link.id, user.id) is owned_link


def test_non_owner_gets_403_on_someone_elses_link(app, owned_link, other_user):
    """403, not 404 and definitely not 200."""
    with pytest.raises(Forbidden):
        get_owned_link(owned_link.id, other_user.id)


def test_missing_link_gets_404_not_403(app, other_user):
    """A real 'wrong id' must stay distinguishable from a permissions failure."""
    with pytest.raises(NotFound):
        get_owned_link(999_999, other_user.id)


def test_owner_can_reach_their_own_rule(app, owned_rule, user):
    assert get_owned_rule(owned_rule.id, user.id) is owned_rule


def test_non_owner_gets_403_on_someone_elses_rule(app, owned_rule, other_user):
    """Rules are owned transitively, through the parent link."""
    with pytest.raises(Forbidden):
        get_owned_rule(owned_rule.id, other_user.id)


def test_non_owner_cannot_reach_a_rule_by_guessing_its_id(app, owned_rule, other_user):
    """Ownership is checked on the rule's parent link, not on the rule id alone."""
    with pytest.raises(Forbidden):
        get_owned_rule(owned_rule.id, other_user.id)

    with pytest.raises(NotFound):
        get_owned_rule(999_999, other_user.id)
