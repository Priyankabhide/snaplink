"""Shared fixtures.

The app factory is the reason this is clean: each test session builds a
throwaway app bound to TEST_DATABASE_URL, so tests never touch the dev database.
"""

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.orm import Session

from app import create_app
from app.config import TestConfig
from app.extensions import db as _db
from app.models import User

PASSWORD = "correct-horse-battery"


@pytest.fixture(scope="session")
def app() -> Flask:
    application = create_app(TestConfig)

    with application.app_context():
        # create_all is acceptable here and only here — application code always
        # goes through Alembic migrations.
        _db.drop_all()
        _db.create_all()
        yield application
        _db.session.remove()
        _db.drop_all()


@pytest.fixture(autouse=True)
def _clean_tables(app: Flask):
    """Autouse so every test starts empty, even ones that only take `client`.

    Without autouse, a test that registers a user through the API and never
    requests the `session` fixture would leak that row into the next test.
    """
    yield

    _db.session.rollback()
    # Children before parents, so FK constraints are respected.
    for table in reversed(_db.metadata.sorted_tables):
        _db.session.execute(table.delete())
    _db.session.commit()


@pytest.fixture()
def session(app: Flask) -> Session:
    return _db.session


@pytest.fixture()
def client(app: Flask) -> FlaskClient:
    return app.test_client()


@pytest.fixture()
def user(session: Session) -> User:
    account = User(email="owner@example.com", full_name="Owner")
    account.set_password(PASSWORD)
    session.add(account)
    session.commit()
    return account


@pytest.fixture()
def other_user(session: Session) -> User:
    """A second account, for proving owner isolation."""
    account = User(email="intruder@example.com", full_name="Intruder")
    account.set_password(PASSWORD)
    session.add(account)
    session.commit()
    return account


def _login(client: FlaskClient, email: str) -> dict[str, str]:
    response = client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.get_json()
    return {"Authorization": f"Bearer {response.get_json()['access_token']}"}


@pytest.fixture()
def auth_headers(client: FlaskClient, user: User) -> dict[str, str]:
    return _login(client, user.email)


@pytest.fixture()
def other_auth_headers(client: FlaskClient, other_user: User) -> dict[str, str]:
    return _login(client, other_user.email)
