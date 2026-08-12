"""Turning an HTTP request into a VisitorContext.

Every function here must degrade to None rather than raise. A malformed
User-Agent, a junk Referer or a missing header is a normal event on a public
redirect endpoint, not an error — and a shortener that 500s is worse than one
with imperfect analytics.
"""

from datetime import UTC, datetime
from urllib.parse import urlsplit

from flask import current_app
from user_agents import parse as parse_user_agent

from app.services.geo import GeoProvider, HeaderGeoProvider
from app.services.router import VisitorContext

# user_agents reports OS families with vendor spellings; the data model stores a
# small fixed set. Anything unmapped becomes None rather than a surprise value.
_OS_FAMILIES = {
    "ios": "ios",
    "iphone os": "ios",
    "ipados": "ios",
    "android": "android",
    "windows": "windows",
    "windows phone": "windows",
    "mac os x": "macos",
    "macos": "macos",
    "linux": "linux",
    "ubuntu": "linux",
    "fedora": "linux",
    "debian": "linux",
    "chrome os": "linux",
}


def parse_device_and_os(user_agent: str | None) -> tuple[str | None, str | None]:
    if not user_agent:
        return None, None

    try:
        ua = parse_user_agent(user_agent)
    except Exception:  # noqa: BLE001 - a bad UA string must never break a redirect
        return None, None

    # Bots first: many of them also look like a PC, and counting them as desktop
    # traffic would quietly corrupt the analytics.
    if ua.is_bot:
        device = "bot"
    elif ua.is_tablet:
        device = "tablet"
    elif ua.is_mobile:
        device = "mobile"
    elif ua.is_pc:
        device = "desktop"
    else:
        device = None

    os_name = _OS_FAMILIES.get((ua.os.family or "").strip().casefold())
    return device, os_name


def referrer_host(referrer: str | None) -> str | None:
    """Host only, never the full URL — the full path is personal data we do not need."""
    if not referrer:
        return None
    try:
        host = urlsplit(referrer).hostname
    except ValueError:
        return None
    return host.casefold() if host else None


def get_geo_provider() -> GeoProvider:
    # Read the explicit flag, not DEBUG: `flask run` without --debug resets
    # app.config["DEBUG"] to False, which silently disabled country routing in
    # local development even though DevConfig had set DEBUG = True.
    trust_debug = bool(current_app.config.get("TRUST_DEBUG_COUNTRY_HEADER"))
    return HeaderGeoProvider(trust_debug_header=trust_debug)


def build_visitor_context(
    request,  # noqa: ANN001 - Flask request
    geo: GeoProvider | None = None,
    now: datetime | None = None,
) -> VisitorContext:
    device, os_name = parse_device_and_os(request.headers.get("User-Agent"))
    provider = geo or get_geo_provider()

    try:
        country = provider.country(request)
    except Exception:  # noqa: BLE001 - geo lookup failure degrades to unknown
        country = None

    return VisitorContext(
        device=device,
        os=os_name,
        country=country,
        referrer_host=referrer_host(request.referrer),
        now=now or datetime.now(UTC),
    )
