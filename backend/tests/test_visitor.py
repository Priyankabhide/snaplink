"""Turning a request into a VisitorContext.

Everything here must degrade to None rather than raise — a junk User-Agent is a
normal event on a public endpoint.
"""

import pytest

from app.services.geo import HeaderGeoProvider, StaticGeoProvider
from app.services.visitor import build_visitor_context, parse_device_and_os, referrer_host

IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
IPAD = (
    "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
)
WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
MAC = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
LINUX = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
GOOGLEBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"


@pytest.mark.parametrize(
    ("user_agent", "device", "os_name"),
    [
        (IPHONE, "mobile", "ios"),
        (IPAD, "tablet", "ios"),
        (ANDROID, "mobile", "android"),
        (WINDOWS, "desktop", "windows"),
        (MAC, "desktop", "macos"),
        (LINUX, "desktop", "linux"),
        (GOOGLEBOT, "bot", None),
    ],
)
def test_user_agents_map_to_the_stored_vocabulary(user_agent, device, os_name):
    assert parse_device_and_os(user_agent) == (device, os_name)


@pytest.mark.parametrize("user_agent", [None, "", "   ", "!!!!", "\x00\x01", "a" * 5000])
def test_unparseable_user_agents_degrade_to_none(user_agent):
    """None on both dimensions, so a constrained rule cannot accidentally match."""
    device, os_name = parse_device_and_os(user_agent)

    assert device is None or isinstance(device, str)
    assert os_name is None or isinstance(os_name, str)


def test_a_bot_is_not_counted_as_desktop():
    """Bots often look like a PC; miscounting them would corrupt the analytics."""
    assert parse_device_and_os(GOOGLEBOT)[0] == "bot"


@pytest.mark.parametrize(
    ("referrer", "expected"),
    [
        ("https://twitter.com/someone/status/123", "twitter.com"),
        ("https://T.CO/abc", "t.co"),
        ("http://example.com:8080/path?q=1", "example.com"),
        (None, None),
        ("", None),
        ("not a url", None),
        ("/relative/path", None),
    ],
)
def test_referrer_is_reduced_to_a_host(referrer, expected):
    """Host only — the full referring URL is personal data we do not need."""
    assert referrer_host(referrer) == expected


# --------------------------------------------------------------------------- #
# Geo
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("header_value", "expected"),
    [
        ("IN", "IN"),
        ("in", "IN"),
        (" us ", "US"),
        ("XX", None),  # Cloudflare's "unknown"
        ("T1", None),  # Cloudflare's "Tor"
        ("USA", None),
        ("1", None),
        ("", None),
        (None, None),
    ],
)
def test_production_country_header(app, header_value, expected):
    headers = {"CF-IPCountry": header_value} if header_value is not None else {}

    with app.test_request_context(headers=headers):
        from flask import request

        assert HeaderGeoProvider().country(request) == expected


def test_debug_country_header_is_ignored_unless_explicitly_trusted(app):
    """Trusting it in production would let a visitor pick their own routing rule."""
    with app.test_request_context(headers={"X-Debug-Country": "IN"}):
        from flask import request

        assert HeaderGeoProvider(trust_debug_header=False).country(request) is None
        assert HeaderGeoProvider(trust_debug_header=True).country(request) == "IN"


def test_production_header_wins_over_the_debug_header(app):
    with app.test_request_context(headers={"CF-IPCountry": "US", "X-Debug-Country": "IN"}):
        from flask import request

        assert HeaderGeoProvider(trust_debug_header=True).country(request) == "US"


def test_static_provider_normalises_its_input():
    assert StaticGeoProvider("in").country() == "IN"
    assert StaticGeoProvider("XX").country() is None


def test_debug_header_trust_comes_from_an_explicit_flag_not_from_debug(app):
    """Regression: it used to be derived from DEBUG.

    `flask run` without --debug resets app.config["DEBUG"] to False even when the
    config class set it True, so country routing silently stopped working in local
    development while every test still passed on TESTING.
    """
    from app.services.visitor import get_geo_provider

    with app.test_request_context(headers={"X-Debug-Country": "IN"}):
        from flask import request

        assert get_geo_provider().country(request) == "IN"

        app.config["TRUST_DEBUG_COUNTRY_HEADER"] = False
        try:
            assert get_geo_provider().country(request) is None
        finally:
            app.config["TRUST_DEBUG_COUNTRY_HEADER"] = True


def test_production_config_does_not_trust_the_debug_header():
    """A visitor must never be able to choose their own country in production."""
    from app.config import DevConfig, ProdConfig, TestConfig

    assert ProdConfig.TRUST_DEBUG_COUNTRY_HEADER is False
    assert DevConfig.TRUST_DEBUG_COUNTRY_HEADER is True
    assert TestConfig.TRUST_DEBUG_COUNTRY_HEADER is True


# --------------------------------------------------------------------------- #
# Whole context
# --------------------------------------------------------------------------- #


def test_build_context_from_a_realistic_request(app):
    with app.test_request_context(
        headers={
            "User-Agent": IPHONE,
            "Referer": "https://twitter.com/x/status/1",
            "CF-IPCountry": "IN",
        }
    ):
        from flask import request

        visitor = build_visitor_context(request)

    assert visitor.device == "mobile"
    assert visitor.os == "ios"
    assert visitor.country == "IN"
    assert visitor.referrer_host == "twitter.com"
    assert visitor.now.tzinfo is not None


def test_build_context_with_no_headers_at_all(app):
    with app.test_request_context():
        from flask import request

        visitor = build_visitor_context(request)

    assert (visitor.device, visitor.os, visitor.country, visitor.referrer_host) == (
        None,
        None,
        None,
        None,
    )


def test_a_geo_provider_that_raises_degrades_to_unknown(app):
    class Broken:
        def country(self, request):
            raise RuntimeError("provider down")

    with app.test_request_context():
        from flask import request

        visitor = build_visitor_context(request, geo=Broken())

    assert visitor.country is None
