"""Extension singletons.

These are created at import time but hold no app state until ``init_app`` is
called by the factory. That is what lets tests build a throwaway app against the
test database instead of importing a configured global.
"""

from flask import Flask
from flask_jwt_extended import JWTManager
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
from flask_smorest import Api
from flask_sqlalchemy import SQLAlchemy
from redis import Redis
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative base so models can use SQLAlchemy 2.0 ``Mapped[]`` syntax."""


db = SQLAlchemy(model_class=Base)
migrate = Migrate()
jwt = JWTManager()
# Named rest_api, not api: importing the `app.api` blueprint package rebinds the
# name `api` in app/__init__.py's namespace and would silently clobber this.
rest_api = Api()
limiter = Limiter(key_func=get_remote_address)


class RedisExtension:
    """Thin holder so the Redis client is per-app, like every other extension.

    Used directly (not via Flask-Caching) because the redirect hot path needs
    explicit invalidation of ``link:{code}`` on every write.
    """

    def __init__(self) -> None:
        self.client: Redis | None = None

    def init_app(self, app: Flask) -> None:
        self.client = Redis.from_url(app.config["REDIS_URL"], decode_responses=True)
        app.extensions["redis"] = self

    def ping(self) -> bool:
        """True if Redis answers. Never raises — callers must degrade, not fail."""
        try:
            return bool(self.client and self.client.ping())
        except Exception:  # noqa: BLE001 - reliability requirement: never propagate
            return False


redis_ext = RedisExtension()
