"""JWT callbacks.

Kept out of extensions.py because these need the User model, and extensions.py
is imported by the models — wiring them here avoids the circular import.
"""

from typing import Any

from flask import jsonify

from app.extensions import db, jwt


def register_jwt_hooks() -> None:
    @jwt.user_identity_loader
    def user_identity(user: Any) -> str:
        # The JWT "sub" claim must be a string per RFC 7519, and
        # flask-jwt-extended enforces it. Accept a User or a bare id.
        return str(getattr(user, "id", user))

    @jwt.user_lookup_loader
    def load_user(_header: dict, jwt_data: dict) -> Any:
        """Makes `current_user` available in any @jwt_required() view."""
        from app.models import User

        try:
            user_id = int(jwt_data["sub"])
        except (KeyError, TypeError, ValueError):
            return None
        return db.session.get(User, user_id)

    # Consistent JSON for every auth failure, instead of three different shapes.
    @jwt.unauthorized_loader
    def missing_token(reason: str):
        return jsonify(code=401, status="Unauthorized", message=reason), 401

    @jwt.invalid_token_loader
    def invalid_token(reason: str):
        return jsonify(code=401, status="Unauthorized", message=reason), 401

    @jwt.expired_token_loader
    def expired_token(_header: dict, _payload: dict):
        return jsonify(code=401, status="Unauthorized", message="Token has expired"), 401

    @jwt.user_lookup_error_loader
    def user_not_found(_header: dict, _payload: dict):
        # The token is valid but its subject is gone (deleted account).
        return jsonify(code=401, status="Unauthorized", message="User no longer exists"), 401
