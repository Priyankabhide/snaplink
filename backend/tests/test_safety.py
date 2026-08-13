"""Destination screening: the SSRF guard and Safe Browsing."""

import pytest
import requests

from app.services import safety
from app.services.safety import (
    STATUS_BLOCKED,
    STATUS_CLEAN,
    STATUS_PENDING,
    check_safe_browsing,
    check_ssrf,
    screen_destination,
)

LINKS = "/api/links"


# --------------------------------------------------------------------------- #
# The SSRF guard: literal addresses
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://127.0.0.1:8080/",
        "https://127.255.255.254/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",  # loopback wearing an IPv6 costume
        "http://localhost/admin",
        "http://LOCALHOST/admin",
        "http://ip6-localhost/",
    ],
)
def test_loopback_destinations_are_refused(app, url):
    with app.app_context():
        assert check_ssrf(url, resolve=False) is not None


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.5/admin",
        "http://192.168.1.1/",
        "http://172.16.0.1/",
        "http://[fd00::1]/",
    ],
)
def test_private_destinations_are_refused(app, url):
    with app.app_context():
        assert check_ssrf(url, resolve=False) is not None


def test_the_cloud_metadata_endpoint_is_refused(app):
    """169.254.169.254 is the reason link-local is checked at all."""
    with app.app_context():
        reason = check_ssrf("http://169.254.169.254/latest/meta-data/", resolve=False)

    assert reason is not None
    assert "link-local" in reason


@pytest.mark.parametrize(
    "url",
    [
        "http://0.0.0.0/",
        "http://[::]/",
        "http://224.0.0.1/",  # multicast
        "http://240.0.0.1/",  # reserved
    ],
)
def test_other_non_routable_destinations_are_refused(app, url):
    with app.app_context():
        assert check_ssrf(url, resolve=False) is not None


@pytest.mark.parametrize(
    "url",
    ["https://example.com/landing", "http://93.184.216.34/", "https://1.1.1.1/"],
)
def test_public_destinations_are_allowed(app, url):
    with app.app_context():
        assert check_ssrf(url, resolve=False) is None


@pytest.mark.parametrize(
    "url",
    ["javascript:alert(1)", "file:///etc/passwd", "ftp://example.com/x", "data:text/html,x"],
)
def test_non_http_schemes_are_refused(app, url):
    with app.app_context():
        assert check_ssrf(url, resolve=False) is not None


def test_a_url_with_no_host_is_refused(app):
    with app.app_context():
        assert check_ssrf("http:///just-a-path", resolve=False) is not None


# --------------------------------------------------------------------------- #
# The SSRF guard: DNS
# --------------------------------------------------------------------------- #


def test_a_hostname_resolving_to_a_private_address_is_refused(app, monkeypatch):
    """The interesting case: a public name pointing inside the network."""
    monkeypatch.setattr(safety, "_resolve", lambda _host: ["10.0.0.5"])

    with app.app_context():
        reason = check_ssrf("https://internal.example.com/", resolve=True)

    assert reason is not None
    assert "private" in reason


def test_any_private_address_among_several_refuses_the_whole_host(app, monkeypatch):
    """A host that answers with both a public and a private address is not safe."""
    monkeypatch.setattr(safety, "_resolve", lambda _host: ["93.184.216.34", "127.0.0.1"])

    with app.app_context():
        assert check_ssrf("https://mixed.example.com/", resolve=True) is not None


def test_a_hostname_resolving_publicly_is_allowed(app, monkeypatch):
    monkeypatch.setattr(safety, "_resolve", lambda _host: ["93.184.216.34"])

    with app.app_context():
        assert check_ssrf("https://example.com/", resolve=True) is None


def test_an_unresolvable_host_is_refused(app, monkeypatch):
    """Safe default: it cannot work as a link anyway."""

    def boom(_host):
        raise OSError("NXDOMAIN")

    monkeypatch.setattr(safety, "_resolve", boom)

    with app.app_context():
        assert check_ssrf("https://nope.invalid/", resolve=True) is not None


# --------------------------------------------------------------------------- #
# Safe Browsing
# --------------------------------------------------------------------------- #


def test_without_an_api_key_the_check_reports_itself_unavailable(app):
    """Unavailable must stay distinguishable from clean."""
    with app.app_context():
        app.config["SAFE_BROWSING_API_KEY"] = ""
        assert check_safe_browsing("https://example.com") == (False, None)


def test_a_clean_verdict(app, monkeypatch):
    class Ok:
        def raise_for_status(self):
            return None

        def json(self):
            return {}

    monkeypatch.setattr(requests, "post", lambda *a, **k: Ok())

    with app.app_context():
        app.config["SAFE_BROWSING_API_KEY"] = "test-key"
        assert check_safe_browsing("https://example.com") == (True, None)


def test_a_threat_verdict_reports_the_threat_type(app, monkeypatch):
    class Hit:
        def raise_for_status(self):
            return None

        def json(self):
            return {"matches": [{"threatType": "MALWARE"}]}

    monkeypatch.setattr(requests, "post", lambda *a, **k: Hit())

    with app.app_context():
        app.config["SAFE_BROWSING_API_KEY"] = "test-key"
        assert check_safe_browsing("https://evil.example") == (True, "MALWARE")


def test_a_screening_outage_does_not_raise(app, monkeypatch):
    """An outage at Google must not stop links being created."""

    def boom(*_a, **_k):
        raise requests.ConnectionError("safe browsing is down")

    monkeypatch.setattr(requests, "post", boom)

    with app.app_context():
        app.config["SAFE_BROWSING_API_KEY"] = "test-key"
        assert check_safe_browsing("https://example.com") == (False, None)


# --------------------------------------------------------------------------- #
# The combined verdict
# --------------------------------------------------------------------------- #


def test_an_ssrf_destination_is_refused_outright(app):
    with app.app_context():
        verdict = screen_destination("http://169.254.169.254/")

    assert verdict.allowed is False
    assert verdict.status == STATUS_BLOCKED


def test_an_unscreened_destination_stays_pending(app):
    """No API key means "we did not look", which is not the same as "it is fine"."""
    with app.app_context():
        app.config["SAFE_BROWSING_API_KEY"] = ""
        verdict = screen_destination("https://example.com/")

    assert verdict.allowed is True
    assert verdict.status == STATUS_PENDING


def test_a_flagged_destination_is_stored_as_blocked_not_refused(app, monkeypatch):
    """A verdict about the world can change, so the owner gets to see it."""

    class Hit:
        def raise_for_status(self):
            return None

        def json(self):
            return {"matches": [{"threatType": "SOCIAL_ENGINEERING"}]}

    monkeypatch.setattr(requests, "post", lambda *a, **k: Hit())

    with app.app_context():
        app.config["SAFE_BROWSING_API_KEY"] = "test-key"
        verdict = screen_destination("https://phish.example/")

    assert verdict.allowed is True
    assert verdict.status == STATUS_BLOCKED
    assert "SOCIAL_ENGINEERING" in verdict.reason


def test_a_clean_destination_is_marked_clean(app, monkeypatch):
    class Ok:
        def raise_for_status(self):
            return None

        def json(self):
            return {}

    monkeypatch.setattr(requests, "post", lambda *a, **k: Ok())

    with app.app_context():
        app.config["SAFE_BROWSING_API_KEY"] = "test-key"
        verdict = screen_destination("https://example.com/")

    assert verdict.status == STATUS_CLEAN


# --------------------------------------------------------------------------- #
# Through the API
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://localhost:5000/api/links",
    ],
)
def test_creating_a_link_to_private_space_is_rejected(client, auth_headers, url):
    response = client.post(LINKS, json={"default_url": url}, headers=auth_headers)

    assert response.status_code == 422
    assert "rejected" in response.get_json()["message"].lower()


def test_patching_a_link_to_private_space_is_rejected(client, auth_headers):
    created = client.post(
        LINKS, json={"default_url": "https://example.com/ok"}, headers=auth_headers
    ).get_json()

    response = client.patch(
        f"{LINKS}/{created['id']}",
        json={"default_url": "http://169.254.169.254/"},
        headers=auth_headers,
    )

    assert response.status_code == 422


def test_a_rule_destination_is_screened_too(client, auth_headers):
    """A rule destination is a redirect target like any other."""
    created = client.post(
        LINKS, json={"default_url": "https://example.com/ok"}, headers=auth_headers
    ).get_json()

    response = client.post(
        f"{LINKS}/{created['id']}/rules",
        json={"destination_url": "http://127.0.0.1/admin", "conditions": {}},
        headers=auth_headers,
    )

    assert response.status_code == 422


def test_patching_a_rule_destination_is_screened(client, auth_headers):
    created = client.post(
        LINKS, json={"default_url": "https://example.com/ok"}, headers=auth_headers
    ).get_json()
    rule = client.post(
        f"{LINKS}/{created['id']}/rules",
        json={"destination_url": "https://safe.example", "conditions": {}},
        headers=auth_headers,
    ).get_json()

    response = client.patch(
        f"/api/rules/{rule['id']}",
        json={"destination_url": "http://10.0.0.5/"},
        headers=auth_headers,
    )

    assert response.status_code == 422


def test_a_blocked_link_serves_the_interstitial_end_to_end(client, auth_headers, monkeypatch):
    """Safe Browsing hit at create time → stored blocked → 403 on the redirect."""

    class Hit:
        def raise_for_status(self):
            return None

        def json(self):
            return {"matches": [{"threatType": "MALWARE"}]}

    monkeypatch.setattr(requests, "post", lambda *a, **k: Hit())
    monkeypatch.setitem(client.application.config, "SAFE_BROWSING_API_KEY", "test-key")

    created = client.post(
        LINKS,
        json={"default_url": "https://evil.example/", "code": "flagged"},
        headers=auth_headers,
    ).get_json()

    assert created["safety_status"] == "blocked"

    response = client.get(f"/{created['code']}")
    assert response.status_code == 403
    assert "Location" not in response.headers
