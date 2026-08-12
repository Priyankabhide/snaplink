"""Environment wiring checks.

Proves Postgres, Redis, Flask and the .env file are all usable before any
application code exists. Keep these — they turn a broken machine into a fast
red test instead of a confusing failure on day 4.
"""

import os

import redis
from dotenv import load_dotenv
from flask import Flask
from sqlalchemy import create_engine, text

load_dotenv()


def test_postgres_reachable_and_has_citext():
    engine = create_engine(os.environ["DATABASE_URL"])
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1
        citext = conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'citext'")).scalar()
        assert citext == 1, "citext extension missing — users.email needs it"


def test_test_database_reachable():
    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1


def test_redis_reachable():
    assert redis.from_url(os.environ["REDIS_URL"]).ping() is True


def test_flask_serves_a_request():
    app = Flask(__name__)

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    response = app.test_client().get("/api/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_secrets_are_not_placeholders():
    for key in ("SECRET_KEY", "JWT_SECRET_KEY", "IP_HASH_SALT"):
        value = os.environ.get(key, "")
        assert value, f"{key} is not set in .env"
        assert "change-me" not in value, f"{key} still holds the placeholder value"
        assert len(value) >= 32, f"{key} is too short to be a real secret"
