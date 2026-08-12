"""Click recording.

Two hard rules:

1. **This must never fail a redirect.** Analytics are worth less than the
   redirect working, so every failure is swallowed and logged.
2. **No raw IP is ever stored.** Only sha256(ip + a salt that rotates daily), so
   two visits by the same person on different days cannot be correlated, and the
   stored value is useless for tracking.
"""

import hashlib
from contextlib import suppress
from datetime import UTC, datetime

from flask import current_app

from app.extensions import db
from app.models import Click
from app.services.router import VisitorContext


def client_ip(request) -> str | None:  # noqa: ANN001 - Flask request
    """The visitor's address.

    ``remote_addr`` is correct only when the app is not behind a proxy, or when a
    proxy fix middleware has already rewritten it. Deployment must configure that;
    reading X-Forwarded-For directly here would let any client forge it.
    """
    return request.remote_addr


def hash_ip(ip: str | None, on: datetime | None = None) -> str | None:
    """sha256(ip + IP_HASH_SALT + UTC date).

    The date component is the rotation: yesterday's hash of the same address is a
    different value, so the clicks table cannot be used to follow someone over
    time even if it leaks.
    """
    if not ip:
        return None

    day = (on or datetime.now(UTC)).astimezone(UTC).date().isoformat()
    salt = current_app.config.get("IP_HASH_SALT", "")
    return hashlib.sha256(f"{ip}{salt}{day}".encode()).hexdigest()


def record_click(
    link_id: int,
    rule_id: int | None,
    visitor: VisitorContext,
    request=None,  # noqa: ANN001 - Flask request
) -> bool:
    """Persist one click. Returns whether it was stored; never raises.

    ``rule_id is None`` is meaningful, not missing data: it records that no rule
    matched and the default URL served the visit.
    """
    try:
        click = Click(
            link_id=link_id,
            rule_id=rule_id,
            device=visitor.device,
            os=visitor.os,
            country=visitor.country,
            referrer_host=visitor.referrer_host,
            ip_hash=hash_ip(client_ip(request) if request is not None else None),
        )
        db.session.add(click)
        db.session.commit()
        return True
    except Exception:  # noqa: BLE001 - a redirect must survive a broken analytics write
        # The rollback can itself fail if the connection is gone. Suppressed
        # because there is nothing useful left to do, and the warning below still
        # records that the click was lost.
        with suppress(Exception):
            db.session.rollback()
        current_app.logger.warning("click recording failed for link %s", link_id, exc_info=True)
        return False
