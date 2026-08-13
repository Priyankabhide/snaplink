"""Registration, login, and the current-user endpoint."""

from flask import current_app
from flask.views import MethodView
from flask_jwt_extended import create_access_token, current_user, jwt_required
from flask_smorest import Blueprint, abort
from sqlalchemy.exc import IntegrityError

from app.extensions import db, limiter
from app.models import User
from app.schemas.auth import LoginSchema, RegisterSchema, TokenSchema, UserSchema
from app.security import needs_rehash, verify_password

blp = Blueprint(
    "auth",
    "auth",
    url_prefix="/api/auth",
    description="Registration, login and current user",
)


@blp.route("/register")
class Register(MethodView):
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_REGISTER"])
    @blp.arguments(RegisterSchema)
    @blp.response(201, TokenSchema)
    @blp.alt_response(409, description="Email already registered")
    def post(self, data: dict):
        """Create an account and return an access token."""
        user = User(email=data["email"], full_name=data.get("full_name"))
        user.set_password(data["password"])

        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError:
            # The unique index is the authority, not a prior SELECT. Two
            # concurrent registrations for the same email both pass a check-then-
            # insert, so the constraint violation is the real guard.
            db.session.rollback()
            abort(409, message="That email is already registered")

        return {"access_token": create_access_token(identity=user)}


@blp.route("/login")
class Login(MethodView):
    @limiter.limit(lambda: current_app.config["RATE_LIMIT_LOGIN"])
    @blp.arguments(LoginSchema)
    @blp.response(200, TokenSchema)
    @blp.alt_response(401, description="Invalid credentials")
    def post(self, data: dict):
        """Exchange email and password for an access token."""
        user = db.session.scalar(db.select(User).filter_by(email=data["email"]))

        if user is None:
            # Still pay the argon2 cost for an unknown email, so response timing
            # cannot be used to enumerate which addresses are registered.
            verify_password(None, data["password"])
            abort(401, message="Invalid email or password")

        if not user.check_password(data["password"]):
            # Same message as the unknown-email case: never reveal which was wrong.
            abort(401, message="Invalid email or password")

        if needs_rehash(user.password_hash):
            # Cost parameters were raised since this hash was stored. Upgrade it
            # now, while the plaintext is legitimately in hand.
            user.set_password(data["password"])
            db.session.commit()

        return {"access_token": create_access_token(identity=user)}


@blp.route("/me")
class Me(MethodView):
    @jwt_required()
    @blp.response(200, UserSchema)
    @blp.alt_response(401, description="Missing, invalid or expired token")
    def get(self):
        """Return the authenticated user."""
        return current_user
