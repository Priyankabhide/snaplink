"""Liveness endpoint.

Checks the dependencies rather than just returning 200, so a half-broken
deployment reports as unhealthy instead of quietly serving errors.
"""

from flask import jsonify
from flask_smorest import Blueprint
from sqlalchemy import text

from app.extensions import db, redis_ext

blp = Blueprint("health", "health", url_prefix="/api", description="Liveness and readiness")


def _database_ok() -> bool:
    try:
        db.session.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001 - a health check must report, not raise
        return False


@blp.route("/health", methods=["GET"])
def health():
    """Report dependency health. 200 when everything is up, 503 otherwise."""
    checks = {"database": _database_ok(), "redis": redis_ext.ping()}
    healthy = all(checks.values())
    payload = {"status": "ok" if healthy else "degraded", "checks": checks}
    return jsonify(payload), (200 if healthy else 503)
