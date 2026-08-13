"""Destination screening: an SSRF guard, plus optional Safe Browsing.

**Why a shortener needs this.** The redirect only ever sends a visitor to a URL
its owner stored, so there is no open redirect. But a stored destination of
`http://169.254.169.254/latest/meta-data/` or `http://10.0.0.5/admin` turns the
service into a laundering tool: anything that follows short links server-side —
a link previewer, a chat unfurler, a crawler — is made to fetch an address it
could not reach directly. Blocking private space at write time stops the link
existing at all.

**Two different kinds of "unsafe", handled differently:**

* **A private/loopback/link-local destination is rejected outright (422).** It is
  malformed input; there is no legitimate version of it, and it will never become
  legitimate.
* **A Safe Browsing hit is stored as `safety_status='blocked'`,** not rejected.
  That is a verdict about the world rather than about the input: it can change,
  the owner deserves to see *why* their link stopped working, and a later rescan
  can flip it back to clean. This is what makes the 403 interstitial reachable.

**Known limitation, worth stating rather than hiding:** the DNS check happens at
write time, so a hostname that resolves publicly now and privately later (DNS
rebinding) would pass. Closing that needs resolution at redirect time and pinning
the address, which costs latency on the hot path. Given the server itself never
fetches the destination, the write-time check is the proportionate trade-off.
"""

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests
from flask import current_app

SAFE_SCHEMES = frozenset({"http", "https"})

# Names that resolve to the loopback interface on essentially every host, listed
# so the obvious cases are rejected even when DNS resolution is switched off.
BLOCKED_HOSTNAMES = frozenset(
    {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
)

STATUS_PENDING = "pending"
STATUS_CLEAN = "clean"
STATUS_BLOCKED = "blocked"

SAFE_BROWSING_ENDPOINT = "https://safebrowsing.googleapis.com/v4/threatMatches:find"
SAFE_BROWSING_TIMEOUT = 3  # seconds; screening must not stall a link create


@dataclass(frozen=True, slots=True)
class Verdict:
    """The outcome of screening one destination.

    `allowed` False means refuse the write. `allowed` True with
    `status='blocked'` means store it but serve the interstitial instead of
    redirecting.
    """

    allowed: bool
    status: str
    reason: str | None = None


def _classify_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    """A human reason if this address is off-limits, else None."""
    # ::ffff:127.0.0.1 is loopback wearing an IPv6 costume.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped

    # Loopback and link-local are checked before is_private because Python counts
    # both as private, and the specific reason is the more useful message.
    if ip.is_loopback:
        return "resolves to a loopback address"
    if ip.is_link_local:
        # Includes 169.254.169.254, the cloud instance metadata endpoint.
        return "resolves to a link-local address"
    if ip.is_private:
        return "resolves to a private address"
    if ip.is_reserved:
        return "resolves to a reserved address"
    if ip.is_multicast:
        return "resolves to a multicast address"
    if ip.is_unspecified:
        return "resolves to the unspecified address"
    return None


def _resolve(hostname: str) -> list[str]:
    """Every address the hostname resolves to. Raises OSError on failure."""
    infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    return [info[4][0] for info in infos]


def check_ssrf(url: str, resolve: bool | None = None) -> str | None:
    """A reason to refuse this URL, or None if it is acceptable.

    `resolve` controls DNS lookup; it defaults to the SAFETY_RESOLVE_DNS config so
    the test suite is not dependent on the network. Literal-IP checks always run,
    because those are the cases that matter most and need no lookup.
    """
    if resolve is None:
        resolve = bool(current_app.config.get("SAFETY_RESOLVE_DNS", True))

    parts = urlsplit(url)

    if parts.scheme.lower() not in SAFE_SCHEMES:
        return f"scheme '{parts.scheme}' is not allowed, use http or https"

    try:
        hostname = parts.hostname
    except ValueError:
        return "the URL has a malformed host"

    if not hostname:
        return "the URL has no host"

    if hostname.lower() in BLOCKED_HOSTNAMES:
        return "points at localhost"

    # A literal address needs no DNS, and is the case an attacker reaches for.
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None

    if literal is not None:
        return _classify_address(literal)

    if not resolve:
        return None

    try:
        addresses = _resolve(hostname)
    except OSError:
        # Unresolvable now means the link is useless anyway, and refusing is the
        # safe default. The cost is rejecting a valid host during a DNS blip.
        return "the host could not be resolved"

    for address in addresses:
        reason = _classify_address(ipaddress.ip_address(address))
        if reason is not None:
            return reason

    return None


def check_safe_browsing(url: str) -> tuple[bool, str | None]:
    """(screened, threat_type). `screened` False means the check could not run.

    Never raises: a screening outage must not stop links being created. An
    unavailable checker leaves the link `pending` rather than silently `clean`,
    so "we did not look" stays distinguishable from "we looked and it was fine".
    """
    api_key = current_app.config.get("SAFE_BROWSING_API_KEY")
    if not api_key:
        return False, None

    payload = {
        "client": {"clientId": "snaplink", "clientVersion": "1.0"},
        "threatInfo": {
            "threatTypes": [
                "MALWARE",
                "SOCIAL_ENGINEERING",
                "UNWANTED_SOFTWARE",
                "POTENTIALLY_HARMFUL_APPLICATION",
            ],
            "platformTypes": ["ANY_PLATFORM"],
            "threatEntryTypes": ["URL"],
            "threatEntries": [{"url": url}],
        },
    }

    try:
        response = requests.post(
            SAFE_BROWSING_ENDPOINT,
            params={"key": api_key},
            json=payload,
            timeout=SAFE_BROWSING_TIMEOUT,
        )
        response.raise_for_status()
        matches = response.json().get("matches") or []
    except (requests.RequestException, ValueError):
        current_app.logger.warning("safe browsing lookup failed", exc_info=True)
        return False, None

    if not matches:
        return True, None

    return True, matches[0].get("threatType", "UNKNOWN")


def screen_destination(url: str) -> Verdict:
    """Screen one destination URL and say what to do with it."""
    ssrf_reason = check_ssrf(url)
    if ssrf_reason is not None:
        return Verdict(allowed=False, status=STATUS_BLOCKED, reason=ssrf_reason)

    screened, threat = check_safe_browsing(url)

    if not screened:
        return Verdict(allowed=True, status=STATUS_PENDING, reason="not screened")

    if threat is not None:
        return Verdict(
            allowed=True,
            status=STATUS_BLOCKED,
            reason=f"flagged by Safe Browsing as {threat}",
        )

    return Verdict(allowed=True, status=STATUS_CLEAN)
