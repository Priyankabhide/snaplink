"""Configuration classes, one per environment.

``load_dotenv()`` runs at import so the class bodies below see values from
``.env``. Nothing in here has a real secret as a default — production must fail
loudly rather than boot with ``change-me``.
"""

import os
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()


def _int_env(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, default))
    except ValueError:
        return default


class BaseConfig:
    SECRET_KEY = os.environ.get("SECRET_KEY", "")

    # --- Database ---
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL", "")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    # --- Auth ---
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", "")
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(seconds=_int_env("JWT_ACCESS_TOKEN_EXPIRES", 3600))

    # --- Redis: cache + rate-limit storage ---
    REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    RATELIMIT_STORAGE_URI = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    RATELIMIT_HEADERS_ENABLED = True
    LINK_CACHE_TTL = _int_env("LINK_CACHE_TTL", 300)

    # --- Domain / CORS ---
    SHORT_DOMAIN = os.environ.get("SHORT_DOMAIN", "http://localhost:5000")
    CORS_ORIGINS = [o for o in os.environ.get("CORS_ORIGINS", "").split(",") if o]

    # --- Geo ---
    # Whether to honour the X-Debug-Country request header. Off by default and an
    # explicit flag rather than something derived from DEBUG: `flask run` without
    # --debug resets app.config["DEBUG"] to False, so inferring it silently broke
    # country routing in local development. In production, trusting a
    # client-supplied header would let any visitor choose which rule they hit.
    TRUST_DEBUG_COUNTRY_HEADER = False

    # --- Privacy ---
    IP_HASH_SALT = os.environ.get("IP_HASH_SALT", "")
    CLICK_RETENTION_DAYS = _int_env("CLICK_RETENTION_DAYS", 90)

    # --- Safety ---
    SAFE_BROWSING_API_KEY = os.environ.get("SAFE_BROWSING_API_KEY", "")
    RATE_LIMIT_CREATE = os.environ.get("RATE_LIMIT_CREATE", "30 per hour")
    RATE_LIMIT_REDIRECT = os.environ.get("RATE_LIMIT_REDIRECT", "600 per minute")
    # Brute-force protection on the credential endpoints. Owed since step 2:
    # argon2 makes each guess expensive for us as well as for the attacker, so an
    # unlimited login endpoint is a CPU exhaustion vector, not just a password one.
    RATE_LIMIT_LOGIN = os.environ.get("RATE_LIMIT_LOGIN", "10 per minute")
    RATE_LIMIT_REGISTER = os.environ.get("RATE_LIMIT_REGISTER", "10 per hour")

    # Resolve destination hostnames before accepting them. Disabled in tests so
    # the suite never depends on DNS; literal-IP checks run either way.
    SAFETY_RESOLVE_DNS = True

    # --- OpenAPI (flask-smorest) ---
    # This spec is the contract that generates the frontend's types via
    # `npm run gen:api`, so it must stay accurate.
    API_TITLE = "Snaplink API"
    API_VERSION = "v1"
    OPENAPI_VERSION = "3.0.3"
    OPENAPI_URL_PREFIX = "/api"
    OPENAPI_JSON_PATH = "openapi.json"
    OPENAPI_SWAGGER_UI_PATH = "/docs"
    OPENAPI_SWAGGER_UI_URL = "https://cdn.jsdelivr.net/npm/swagger-ui-dist/"


class DevConfig(BaseConfig):
    DEBUG = True
    # Lets you exercise country rules locally with `curl -H 'X-Debug-Country: IN'`.
    TRUST_DEBUG_COUNTRY_HEADER = True


class TestConfig(BaseConfig):
    TESTING = True
    TRUST_DEBUG_COUNTRY_HEADER = True
    SAFETY_RESOLVE_DNS = False
    SQLALCHEMY_DATABASE_URI = os.environ.get("TEST_DATABASE_URL", "")
    # Rate limiting off in tests: it is stateful across cases and would make
    # unrelated assertions flaky. It gets its own dedicated tests instead.
    RATELIMIT_ENABLED = False
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", "test-only-key")
    IP_HASH_SALT = os.environ.get("IP_HASH_SALT", "test-only-salt")


class ProdConfig(BaseConfig):
    DEBUG = False

    @staticmethod
    def validate() -> None:
        """Fail fast rather than serve traffic with placeholder secrets."""
        required = ("SECRET_KEY", "JWT_SECRET_KEY", "IP_HASH_SALT", "DATABASE_URL")
        missing = [key for key in required if not os.environ.get(key)]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")


CONFIG_MAP = {
    "development": DevConfig,
    "testing": TestConfig,
    "production": ProdConfig,
}


def resolve_config() -> type[BaseConfig]:
    """Pick a config class from FLASK_ENV, defaulting to development."""
    return CONFIG_MAP.get(os.environ.get("FLASK_ENV", "development"), DevConfig)
