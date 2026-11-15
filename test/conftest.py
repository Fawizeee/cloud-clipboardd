"""
Test Configuration & Fixtures
==============================
Runs the real application against an in-memory SQLite database.

The environment is forced (not ``setdefault``) *before* any application
module is imported: the suite drops every table after each test, so it must
never be able to pick up a real DATABASE_URL from the shell or a .env file.
"""

import os
import re

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["DB"] = ""
os.environ["APP_ENV"] = "test"
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production-0123456789"
os.environ["AUTO_ACTIVATE_USERS"] = "true"
os.environ["REDIS_URL"] = ""
os.environ["SMTP_HOST"] = ""
# The auth rate limiter is per-process/in-memory; without a high ceiling here,
# a full test run (many registrations/logins from the same test-client "IP")
# would trip it well before covering all test cases.
os.environ["RATE_LIMIT_AUTH_RPM"] = "100000"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from core.config import settings  # noqa: E402
from db.models.base import Base  # noqa: E402
from db.session import SessionLocal, engine  # noqa: E402
from main import app  # noqa: E402

assert str(engine.url) == "sqlite://", "tests must run against in-memory SQLite only"

API = "/api/v1"


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def setup_database():
    """Create all tables before each test and drop them after."""
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    """FastAPI test client."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db_session():
    """Direct DB session for test setup/assertions."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def outbox(monkeypatch):
    """Capture outgoing emails instead of sending them: a list of (to, subject, body)."""
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "services.email_service.send_email",
        lambda to_email, subject, body: sent.append((to_email, subject, body)),
    )
    return sent


@pytest.fixture
def require_verification(monkeypatch):
    """Run the test with email verification enforced, as in production."""
    monkeypatch.setattr(settings, "AUTO_ACTIVATE_USERS", False)


# ── Helpers ───────────────────────────────────────────────────────────────────

def register_payload(email: str = "test@example.com", password: str = "Test1234") -> dict:
    return {
        "username": email.split("@")[0],
        "email": email,
        "password": password,
        "confirm_password": password,
        "first_name": "Test",
        "last_name": "User",
    }


def register_user(client: TestClient, email: str = "test@example.com", password: str = "Test1234") -> dict:
    """Register a user and return the response JSON."""
    resp = client.post(f"{API}/auth/register", json=register_payload(email, password))
    assert resp.status_code == 200, resp.text
    return resp.json()


def login_user(client: TestClient, email: str, password: str, **extra) -> dict:
    resp = client.post(f"{API}/auth/login", json={"email": email, "password": password, **extra})
    assert resp.status_code == 200, resp.text
    return resp.json()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def get_auth_headers(client: TestClient, email: str = "test@example.com", password: str = "Test1234") -> dict:
    """Register a user and return Authorization headers."""
    return bearer(register_user(client, email, password)["token"])


def save_item(client: TestClient, headers: dict, content: str = "hello", **extra) -> dict:
    resp = client.post(
        f"{API}/clipboard/personal",
        json={"content": content, "content_type": "text", **extra},
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def last_code(outbox: list, to_email: str) -> str:
    """The code/token contained in the most recent email sent to ``to_email``."""
    for recipient, _subject, body in reversed(outbox):
        if recipient == to_email:
            match = re.search(r"code is: (\S+)", body)
            assert match, body
            return match.group(1)
    raise AssertionError(f"no email was sent to {to_email}")
