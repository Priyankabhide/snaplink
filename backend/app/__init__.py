"""Application factory.

``create_app(config)`` returns a fully configured app. Nothing here is a
module-level global, which is what lets tests build a throwaway app against the
test database. This is the standard Flask pattern — blueprints grouped by domain,
extensions initialised against the app that was just built.
"""

from flask import Flask
from flask_cors import CORS

from app.config import BaseConfig, resolve_config
from app.extensions import db, jwt, limiter, migrate, redis_ext, rest_api
from app.jwt_hooks import register_jwt_hooks


def create_app(config: type[BaseConfig] | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config or resolve_config())

    _register_extensions(app)
    _register_blueprints(app)
    _register_shell_context(app)

    return app


def _register_extensions(app: Flask) -> None:
    db.init_app(app)

    # Import models before Flask-Migrate reads the metadata. Alembic
    # autogenerate only sees tables attached at import time, so skipping this
    # produces a silently empty migration.
    from app import models  # noqa: F401

    migrate.init_app(app, db)

    jwt.init_app(app)
    register_jwt_hooks()

    limiter.init_app(app)
    redis_ext.init_app(app)
    rest_api.init_app(app)

    if app.config.get("CORS_ORIGINS"):
        CORS(app, resources={r"/api/*": {"origins": app.config["CORS_ORIGINS"]}})


def _register_blueprints(app: Flask) -> None:
    from app.api.auth import blp as auth_blp
    from app.api.health import blp as health_blp
    from app.api.links import blp as links_blp
    from app.api.redirect import bp as redirect_bp
    from app.api.rules import blp as rules_blp

    rest_api.register_blueprint(health_blp)
    rest_api.register_blueprint(auth_blp)
    rest_api.register_blueprint(links_blp)
    rest_api.register_blueprint(rules_blp)

    # Registered on the app, not on rest_api: the public redirect is served to
    # browsers and is intentionally kept out of the OpenAPI spec. It is last so
    # its root-level `/<code>` rule cannot shadow an /api route.
    app.register_blueprint(redirect_bp)


def _register_shell_context(app: Flask) -> None:
    """`flask shell` with the models already imported."""

    @app.shell_context_processor
    def context() -> dict[str, object]:
        from app.models import Click, Link, RoutingRule, User

        return {
            "db": db,
            "User": User,
            "Link": Link,
            "RoutingRule": RoutingRule,
            "Click": Click,
        }
