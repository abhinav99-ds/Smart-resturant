"""Shared test setup: a fresh in-memory database for every test."""
import os

import pytest

os.environ.setdefault("SECRET_KEY", "test-only-secret-key-never-use-in-production")

from app import create_app
from app.extensions import db, limiter
from app.models import (
    ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN,
    Restaurant, RestaurantSettings, StaffRole, User,
)

PASSWORD = "Test@12345"


@pytest.fixture()
def app():
    app = create_app("testing")
    limiter.reset()  # every test starts with a clean rate-limit counter
    with app.app_context():
        db.create_all()

        cafe = Restaurant(name="Test Cafe", slug="test-cafe")
        cafe.settings = RestaurantSettings()
        db.session.add(cafe)

        roles = {}
        for name in (ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN):
            roles[name] = StaffRole(name=name)
            db.session.add(roles[name])
        db.session.flush()

        for name in (ROLE_ADMIN, ROLE_CASHIER, ROLE_KITCHEN):
            user = User(restaurant_id=cafe.id, role_id=roles[name].id,
                        full_name=f"Test {name.title()}", username=name)
            user.set_password(PASSWORD)
            db.session.add(user)
        db.session.commit()

        yield app

        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def login(client):
    """login("cashier") signs in; login("cashier", "wrong") fails on purpose."""
    def _login(username, password=PASSWORD, next_url=None):
        url = "/staff/login" + (f"?next={next_url}" if next_url else "")
        return client.post(url, data={"username": username, "password": password})
    return _login