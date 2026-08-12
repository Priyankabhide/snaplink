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


@pytest.fixture()
def session(app: Flask) -> Session:
    """Function-scoped DB session; every test starts with empty tables."""
    yield _db.session

    _db.session.rollback()
    # Delete children before parents so FK constraints are respected.
    for table in reversed(_db.metadata.sorted_tables):
        _db.session.execute(table.delete())
    _db.session.commit()


@pytest.fixture()
def client(app: Flask) -> FlaskClient:
    return app.test_client()
