"""Country lookup, behind an interface.

v1 reads a country header supplied by the CDN. MaxMind GeoLite2 is explicitly
out of scope, but the provider sits behind this interface so it can be swapped
without touching the router or the redirect — that is the design point, and it
is worth saying out loud rather than apologising for the header.
"""

from typing import Protocol

# Cloudflare sends these for addresses it cannot place.
UNKNOWN_COUNTRIES = frozenset({"XX", "T1"})


class GeoProvider(Protocol):
    def country(self, request) -> str | None:  # noqa: ANN001 - Flask request
        """ISO-3166 alpha-2, or None when the country is unknown."""


def _normalise(value: str | None) -> str | None:
    if not value:
        return None
    code = value.strip().upper()
    if len(code) != 2 or not code.isalpha() or code in UNKNOWN_COUNTRIES:
        return None
    return code


class HeaderGeoProvider:
    """Reads the country from a request header.

    ``CF-IPCountry`` is trustworthy only because Cloudflare overwrites whatever
    the client sent. Behind a different proxy this header must be stripped at the
    edge, or a visitor can simply claim to be anywhere.

    ``X-Debug-Country`` is honoured **only** when explicitly enabled, because
    trusting it in production would let any visitor pick which routing rule they
    hit.
    """

    PRODUCTION_HEADER = "CF-IPCountry"
    DEBUG_HEADER = "X-Debug-Country"

    def __init__(self, trust_debug_header: bool = False) -> None:
        self.trust_debug_header = trust_debug_header

    def country(self, request) -> str | None:  # noqa: ANN001 - Flask request
        code = _normalise(request.headers.get(self.PRODUCTION_HEADER))
        if code is None and self.trust_debug_header:
            code = _normalise(request.headers.get(self.DEBUG_HEADER))
        return code


class StaticGeoProvider:
    """Fixed answer. Used by the simulator and by tests."""

    def __init__(self, code: str | None) -> None:
        self.code = _normalise(code)

    def country(self, request=None) -> str | None:  # noqa: ANN001
        return self.code
