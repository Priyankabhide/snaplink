"""The public redirect: `GET /{code}`.

A plain Flask blueprint, not a flask-smorest one, and so deliberately absent
from the OpenAPI spec: the dashboard never calls this, browsers do. Keeping it
out means it never appears in the generated frontend types.

The hot path, in order:

1. `GET link:{code}` from Redis. Hit → deserialise. Miss → read Postgres, compile
   the link+rules blob, `SETEX` it.
2. guards: inactive → 410 · expired → 410 · blocked → 403 interstitial
3. build the visitor context: UA → device/os, country header, Referer host, now
4. evaluate rules in priority order — FIRST MATCH WINS, else default_url
5. record the click, fire-and-forget, never blocking or failing the redirect
6. 302 + Location + Cache-Control: no-store, private

**On a cache hit this reads no Postgres at all.** It still *writes* one click row,
which is the only database work left on the hot path; moving that behind a queue
is the documented next optimisation and is deliberately out of scope.
"""

from datetime import UTC, datetime

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    redirect,
    render_template_string,
    request,
)
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.extensions import db, limiter
from app.models import Link
from app.models.link import SAFETY_BLOCKED
from app.services import cache
from app.services.clicks import record_click
from app.services.router import resolve_destination
from app.services.visitor import build_visitor_context

bp = Blueprint("redirect", __name__)

_INTERSTITIAL = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Link blocked</title></head>
<body style="font-family:system-ui;max-width:38rem;margin:4rem auto;padding:0 1rem">
<h1>This link has been blocked</h1>
<p>Its destination was flagged as potentially malicious, so we are not sending
you there.</p>
<p style="color:#666">Code: {{ code }}</p>
</body></html>
"""


def _load(code: str) -> cache.CachedLink | None:
    """Cache first, Postgres on a miss. Returns None if the code does not exist."""
    cached = cache.get(code)
    if cached is not None:
        return cached

    # selectinload so the rules arrive in one extra query rather than one per rule.
    link = db.session.scalar(
        select(Link).where(Link.code == code).options(selectinload(Link.rules))
    )
    if link is None:
        # Deliberately not cached. Negative caching would blunt a scan for valid
        # codes, but rate limiting (step 7) is the right tool for that, and
        # caching absence adds a second invalidation path on link creation.
        return None

    compiled = cache.CachedLink.from_model(link)
    cache.set(compiled)
    return compiled


@bp.get("/<string:code>")
@limiter.limit(lambda: current_app.config["RATE_LIMIT_REDIRECT"])
def follow(code: str) -> Response:
    link = _load(code)

    if link is None:
        abort(404)

    if not link.is_active:
        # 410 Gone, not 404: the code was real and the owner turned it off.
        abort(410)

    if link.expires_at is not None and link.expires_at <= datetime.now(UTC):
        abort(410)

    if link.safety_status == SAFETY_BLOCKED:
        # An interstitial rather than a bare 403, so a human sees why.
        # render_template_string autoescapes, so `code` cannot inject markup even
        # if a code were ever stored that bypassed alias validation.
        return Response(
            render_template_string(_INTERSTITIAL, code=code), status=403, mimetype="text/html"
        )

    visitor = build_visitor_context(request)
    destination, rule_id = resolve_destination(link.default_url, link.rules, visitor)

    # Fire-and-forget: record_click swallows and logs its own failures, so a
    # broken analytics write can never turn into a failed redirect.
    record_click(link.id, rule_id, visitor, request)

    # 302, never 301. The destination is dynamic: a 301 is cached by the browser
    # indefinitely, so the first visitor's outcome would be pinned for them and
    # later changes to the link or its rules would have no effect. no-store keeps
    # every visit a real decision.
    response = redirect(destination, code=302)
    response.headers["Cache-Control"] = "no-store, private"
    return response
