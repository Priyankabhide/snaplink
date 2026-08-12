"""Links CRUD, and owner isolation enforced at the route level.

The isolation tests here are the ones the spec says never to cut. They assert
**403** — not 404, not 200 — when one account touches another's link, on every
route that takes a link id.
"""

import pytest

from app.models import Link
from app.services.codegen import CODE_LENGTH

LINKS = "/api/links"
DEST = "https://example.com/landing"


def _create(client, headers, **overrides) -> dict:
    payload = {"default_url": DEST, "title": "Campaign"} | overrides
    response = client.post(LINKS, json=payload, headers=headers)
    assert response.status_code == 201, response.get_json()
    return response.get_json()


# --------------------------------------------------------------------------- #
# Create
# --------------------------------------------------------------------------- #


def test_create_generates_a_base62_code(client, auth_headers):
    body = _create(client, auth_headers)

    assert len(body["code"]) == CODE_LENGTH
    assert body["default_url"] == DEST
    assert body["short_url"].endswith(f"/{body['code']}")
    assert body["is_active"] is True
    assert body["safety_status"] == "pending"
    assert body["click_count"] == 0


def test_create_accepts_a_custom_alias(client, auth_headers):
    body = _create(client, auth_headers, code="my-campaign")

    assert body["code"] == "my-campaign"


def test_duplicate_alias_is_rejected(client, auth_headers):
    _create(client, auth_headers, code="taken-alias")

    response = client.post(
        LINKS, json={"default_url": DEST, "code": "taken-alias"}, headers=auth_headers
    )

    assert response.status_code == 409


def test_another_users_alias_also_blocks_it(client, auth_headers, other_auth_headers):
    """Codes are globally unique — they are a public namespace, not per-account."""
    _create(client, auth_headers, code="shared-name")

    response = client.post(
        LINKS, json={"default_url": DEST, "code": "shared-name"}, headers=other_auth_headers
    )

    assert response.status_code == 409


@pytest.mark.parametrize("alias", ["api", "docs", "health", "static"])
def test_reserved_aliases_are_rejected(client, auth_headers, alias):
    response = client.post(LINKS, json={"default_url": DEST, "code": alias}, headers=auth_headers)

    assert response.status_code == 422


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html;base64,PHNjcmlwdD4=",
        "file:///etc/passwd",
        "not-a-url",
        "ftp://example.com",
    ],
)
def test_non_http_destinations_are_rejected(client, auth_headers, url):
    """Anything but http/https turns the redirect into an attack vector."""
    response = client.post(LINKS, json={"default_url": url}, headers=auth_headers)

    assert response.status_code == 422


def test_create_requires_authentication(client):
    assert client.post(LINKS, json={"default_url": DEST}).status_code == 401


def test_a_generated_code_collision_is_retried(client, auth_headers, monkeypatch):
    """Insert-and-retry: the unique index is the authority, so a clash just retries."""
    existing = _create(client, auth_headers)
    codes = iter([existing["code"], "fresh01"])
    monkeypatch.setattr("app.api.links.generate_code", lambda *a, **k: next(codes))

    body = _create(client, auth_headers)

    assert body["code"] == "fresh01"


def test_repeated_collisions_give_up_rather_than_loop_forever(client, auth_headers, monkeypatch):
    existing = _create(client, auth_headers)
    monkeypatch.setattr("app.api.links.generate_code", lambda *a, **k: existing["code"])

    response = client.post(LINKS, json={"default_url": DEST}, headers=auth_headers)

    assert response.status_code == 503


# --------------------------------------------------------------------------- #
# List
# --------------------------------------------------------------------------- #


def test_list_returns_only_the_callers_links(client, auth_headers, other_auth_headers):
    _create(client, auth_headers, code="mine-001")
    _create(client, other_auth_headers, code="theirs-01")

    response = client.get(LINKS, headers=auth_headers)

    assert response.status_code == 200
    codes = [item["code"] for item in response.get_json()["items"]]
    assert codes == ["mine-001"]


def test_list_requires_authentication(client):
    assert client.get(LINKS).status_code == 401


def test_list_paginates(client, auth_headers):
    for index in range(5):
        _create(client, auth_headers, code=f"link-{index}")

    response = client.get(f"{LINKS}?page=2&per_page=2", headers=auth_headers)
    body = response.get_json()

    assert body["total"] == 5
    assert body["pages"] == 3
    assert body["page"] == 2
    assert len(body["items"]) == 2


def test_list_search_matches_code_and_title(client, auth_headers):
    _create(client, auth_headers, code="summer-sale", title="Summer")
    _create(client, auth_headers, code="winter-sale", title="Winter")

    by_code = client.get(f"{LINKS}?q=summer", headers=auth_headers).get_json()
    by_title = client.get(f"{LINKS}?q=Winter", headers=auth_headers).get_json()

    assert [i["code"] for i in by_code["items"]] == ["summer-sale"]
    assert [i["code"] for i in by_title["items"]] == ["winter-sale"]


def test_list_is_newest_first(client, auth_headers):
    _create(client, auth_headers, code="older-001")
    _create(client, auth_headers, code="newer-001")

    body = client.get(LINKS, headers=auth_headers).get_json()

    assert [i["code"] for i in body["items"]] == ["newer-001", "older-001"]


# --------------------------------------------------------------------------- #
# Read / update / delete
# --------------------------------------------------------------------------- #


def test_owner_can_fetch_their_link(client, auth_headers):
    created = _create(client, auth_headers)

    response = client.get(f"{LINKS}/{created['id']}", headers=auth_headers)

    assert response.status_code == 200
    assert response.get_json()["code"] == created["code"]


def test_patch_updates_mutable_fields(client, auth_headers):
    created = _create(client, auth_headers)

    response = client.patch(
        f"{LINKS}/{created['id']}",
        json={"title": "Renamed", "is_active": False},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["title"] == "Renamed"
    assert body["is_active"] is False


def test_patch_cannot_change_the_code(client, auth_headers):
    """The code may already be printed on a QR — it is immutable by design."""
    created = _create(client, auth_headers)

    response = client.patch(
        f"{LINKS}/{created['id']}", json={"code": "hijacked"}, headers=auth_headers
    )

    assert response.status_code == 422


def test_changing_the_destination_resets_safety_status(client, auth_headers, session):
    """An unscreened destination must not inherit the old one's clean status."""
    created = _create(client, auth_headers)
    link = session.get(Link, created["id"])
    link.safety_status = "clean"
    session.commit()

    response = client.patch(
        f"{LINKS}/{created['id']}",
        json={"default_url": "https://elsewhere.example/new"},
        headers=auth_headers,
    )

    assert response.get_json()["safety_status"] == "pending"


def test_delete_removes_the_link(client, auth_headers):
    created = _create(client, auth_headers)

    assert client.delete(f"{LINKS}/{created['id']}", headers=auth_headers).status_code == 204
    assert client.get(f"{LINKS}/{created['id']}", headers=auth_headers).status_code == 404


# --------------------------------------------------------------------------- #
# Owner isolation at the route level  (the tests owed from step 2)
# --------------------------------------------------------------------------- #


def test_non_owner_gets_403_on_get(client, auth_headers, other_auth_headers):
    created = _create(client, auth_headers)

    response = client.get(f"{LINKS}/{created['id']}", headers=other_auth_headers)

    assert response.status_code == 403


def test_non_owner_gets_403_on_patch(client, auth_headers, other_auth_headers):
    created = _create(client, auth_headers)

    response = client.patch(
        f"{LINKS}/{created['id']}", json={"title": "Stolen"}, headers=other_auth_headers
    )

    assert response.status_code == 403


def test_non_owner_gets_403_on_delete(client, auth_headers, other_auth_headers):
    created = _create(client, auth_headers)

    response = client.delete(f"{LINKS}/{created['id']}", headers=other_auth_headers)

    assert response.status_code == 403


def test_a_403_does_not_actually_modify_anything(client, auth_headers, other_auth_headers):
    """A rejected write must be a no-op, not a rollback that half-applied."""
    created = _create(client, auth_headers, title="Original")

    client.patch(f"{LINKS}/{created['id']}", json={"title": "Stolen"}, headers=other_auth_headers)
    client.delete(f"{LINKS}/{created['id']}", headers=other_auth_headers)

    still_there = client.get(f"{LINKS}/{created['id']}", headers=auth_headers)
    assert still_there.status_code == 200
    assert still_there.get_json()["title"] == "Original"


def test_missing_link_gets_404_not_403(client, auth_headers):
    assert client.get(f"{LINKS}/999999", headers=auth_headers).status_code == 404


def test_link_routes_require_authentication(client, auth_headers):
    created = _create(client, auth_headers)

    assert client.get(f"{LINKS}/{created['id']}").status_code == 401
    assert client.patch(f"{LINKS}/{created['id']}", json={"title": "x"}).status_code == 401
    assert client.delete(f"{LINKS}/{created['id']}").status_code == 401
