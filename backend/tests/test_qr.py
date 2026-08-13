"""Dynamic QR codes."""

from app.services import qr

LINKS = "/api/links"
DEST = "https://example.com/landing"


def _create(client, headers, **overrides) -> dict:
    payload = {"default_url": DEST} | overrides
    return client.post(LINKS, json=payload, headers=headers).get_json()


def test_svg_renders_a_scannable_document():
    output = qr.svg("https://example.com/abc")

    assert output.startswith("<svg") or "<svg" in output
    assert "</svg>" in output
    assert "path" in output or "rect" in output


def test_svg_has_no_xml_declaration_so_it_can_be_inlined():
    assert not qr.svg("https://example.com/abc").lstrip().startswith("<?xml")


def test_different_data_produces_different_codes():
    assert qr.svg("https://example.com/aaa") != qr.svg("https://example.com/bbb")


def test_the_endpoint_returns_svg(client, auth_headers):
    created = _create(client, auth_headers, code="qrcode1")

    response = client.get(f"{LINKS}/{created['id']}/qr.svg", headers=auth_headers)

    assert response.status_code == 200
    assert response.mimetype == "image/svg+xml"
    assert b"<svg" in response.data


def test_the_qr_encodes_the_short_url_not_the_destination(client, auth_headers, app):
    """The entire point of a dynamic QR.

    Encoding default_url would make a printed code permanent, which is exactly
    the feature this product exists to avoid.
    """
    created = _create(client, auth_headers, code="qrcode2")

    # segno renders the payload as paths, so assert on what was encoded instead.
    with app.app_context():
        short = qr.svg(created["short_url"])
        destination = qr.svg(DEST)

    response = client.get(f"{LINKS}/{created['id']}/qr.svg", headers=auth_headers)
    body = response.get_data(as_text=True)

    assert body == short
    assert body != destination


def test_the_qr_survives_a_destination_change(client, auth_headers):
    """A printed code keeps working after the destination is edited."""
    created = _create(client, auth_headers, code="qrcode3")
    before = client.get(f"{LINKS}/{created['id']}/qr.svg", headers=auth_headers).data

    client.patch(
        f"{LINKS}/{created['id']}",
        json={"default_url": "https://elsewhere.example/new"},
        headers=auth_headers,
    )
    after = client.get(f"{LINKS}/{created['id']}/qr.svg", headers=auth_headers).data

    assert before == after


def test_the_qr_is_not_cached_by_intermediaries(client, auth_headers):
    created = _create(client, auth_headers, code="qrcode4")

    response = client.get(f"{LINKS}/{created['id']}/qr.svg", headers=auth_headers)

    assert "no-store" in response.headers["Cache-Control"]


def test_qr_requires_authentication(client, auth_headers):
    created = _create(client, auth_headers, code="qrcode5")

    assert client.get(f"{LINKS}/{created['id']}/qr.svg").status_code == 401


def test_non_owner_cannot_fetch_the_qr(client, auth_headers, other_auth_headers):
    created = _create(client, auth_headers, code="qrcode6")

    response = client.get(f"{LINKS}/{created['id']}/qr.svg", headers=other_auth_headers)

    assert response.status_code == 403


def test_qr_for_a_missing_link_is_404(client, auth_headers):
    assert client.get(f"{LINKS}/999999/qr.svg", headers=auth_headers).status_code == 404
