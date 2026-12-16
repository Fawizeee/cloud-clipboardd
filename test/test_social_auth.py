"""Tests for POST /api/v1/auth/social (Google / Apple ID-token sign-in)."""
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwk, jwt

from core.config import settings
from db.models.user import User
from services import social_auth_service

from test.conftest import API

GOOGLE_AUD = "test-web-client.apps.googleusercontent.com"
APPLE_AUD = "com.example.cloudclipboard"
KID = "test-kid"


def _keypair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    public_jwk = jwk.construct(public_pem, "RS256").to_dict()
    public_jwk.update({"kid": KID, "use": "sig", "alg": "RS256"})
    # python-jose emits bytes for n/e on some versions
    public_jwk = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in public_jwk.items()}
    return pem, public_jwk


PRIVATE_PEM, PUBLIC_JWK = _keypair()
OTHER_PEM, _ = _keypair()


@pytest.fixture(autouse=True)
def providers(monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_IDS", GOOGLE_AUD)
    monkeypatch.setattr(settings, "APPLE_CLIENT_IDS", APPLE_AUD)
    monkeypatch.setattr(social_auth_service, "_fetch_jwks", lambda url: {"keys": [PUBLIC_JWK]})
    social_auth_service._jwks_cache.clear()
    yield
    social_auth_service._jwks_cache.clear()


def make_token(provider="google", key=PRIVATE_PEM, **overrides):
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com" if provider == "google" else "https://appleid.apple.com",
        "aud": GOOGLE_AUD if provider == "google" else APPLE_AUD,
        "sub": "provider-user-123",
        "email": "social.user@example.com",
        "email_verified": True if provider == "google" else "true",
        "iat": now,
        "exp": now + 600,
    }
    if provider == "google":
        claims.update(given_name="Ada", family_name="Lovelace")
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": KID})


def social(client, provider="google", token=None, **extra):
    body = {"provider": provider, "id_token": token or make_token(provider), **extra}
    return client.post(f"{API}/auth/social", json=body)


def test_google_sign_in_creates_verified_account(client, db_session):
    res = social(client)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["email"] == "social.user@example.com"
    assert data["first_name"] == "Ada"
    assert data["token"] and data["refresh_token"]

    user = db_session.query(User).filter_by(email="social.user@example.com").one()
    assert user.is_verified and user.is_active
    assert user.password is None

    me = client.get(f"{API}/auth/profile", headers={"Authorization": f"Bearer {data['token']}"})
    assert me.status_code == 200


def test_second_sign_in_reuses_account(client, db_session):
    first = social(client).json()
    second = social(client).json()
    assert first["id"] == second["id"]
    assert db_session.query(User).filter_by(email="social.user@example.com").count() == 1


def test_apple_uses_client_supplied_name_on_first_sign_in(client):
    res = social(client, provider="apple", first_name="Grace", last_name="Hopper")
    assert res.status_code == 200, res.text
    assert res.json()["first_name"] == "Grace"
    assert res.json()["last_name"] == "Hopper"


def test_links_to_existing_password_account(client):
    reg = client.post(
        f"{API}/auth/register",
        json={
            "email": "social.user@example.com",
            "password": "Password123",
            "confirm_password": "Password123",
            "first_name": "Existing",
            "last_name": "User",
        },
    )
    assert reg.status_code == 200, reg.text
    res = social(client)
    assert res.status_code == 200
    assert res.json()["id"] == reg.json()["id"]
    assert res.json()["first_name"] == "Existing"
    # Password login still works for a verified account.
    login = client.post(
        f"{API}/auth/login", json={"email": "social.user@example.com", "password": "Password123"}
    )
    assert login.status_code == 200


def test_unverified_password_is_discarded_on_takeover(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "AUTO_ACTIVATE_USERS", False)
    reg = client.post(
        f"{API}/auth/register",
        json={
            "email": "social.user@example.com",
            "password": "Attacker123",
            "confirm_password": "Attacker123",
            "first_name": "Squatter",
            "last_name": "X",
        },
    )
    assert reg.status_code == 200, reg.text
    assert reg.json()["is_verified"] is False
    assert social(client).status_code == 200
    login = client.post(
        f"{API}/auth/login", json={"email": "social.user@example.com", "password": "Attacker123"}
    )
    assert login.status_code == 401


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "someone-elses-app"},
        {"iss": "https://evil.example.com"},
        {"exp": int(time.time()) - 60},
        {"email": None},
        {"email_verified": False},
    ],
)
def test_rejects_bad_google_tokens(client, overrides):
    res = social(client, token=make_token(**overrides))
    assert res.status_code == 401, res.text


def test_rejects_token_signed_with_wrong_key(client):
    res = social(client, token=make_token(key=OTHER_PEM))
    assert res.status_code == 401


def test_rejects_garbage_token(client):
    res = social(client, token="not-a-jwt-but-long-enough-to-pass-validation")
    assert res.status_code == 401


def test_provider_not_configured(client, monkeypatch):
    monkeypatch.setattr(settings, "APPLE_CLIENT_IDS", "")
    res = social(client, provider="apple")
    assert res.status_code == 503


def test_deleted_account_cannot_sign_in(client, db_session):
    social(client)
    user = db_session.query(User).filter_by(email="social.user@example.com").one()
    user.is_deleted = True
    db_session.commit()
    assert social(client).status_code == 403
