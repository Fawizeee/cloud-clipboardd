"""
Platform Tests
==============
Health checks, error envelope, security headers, rate limiting,
configuration safety and the UTC datetime column type.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

import main
from core.config import Settings
from core.datetime_utils import UTCDateTime, ensure_utc, utcnow
from core.security import (
    create_access_token,
    decode_token,
    hash_password,
    one_time_token_digest,
    verify_password,
)
from middleware.rate_limit import RateLimitMiddleware
from test.conftest import API, register_payload


class TestHealth:
    def test_liveness(self, client):
        assert client.get("/health/live").json() == {"status": "alive"}

    def test_readiness_ok(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["services"] == {"database": "healthy"}

    def test_readiness_fails_with_503_and_hides_details(self, client, monkeypatch):
        monkeypatch.setattr(main, "_database_is_reachable", lambda: False)
        resp = client.get("/health")
        assert resp.status_code == 503
        assert resp.json()["status"] == "degraded"
        assert resp.json()["services"] == {"database": "unhealthy"}

    def test_root(self, client):
        body = client.get("/").json()
        assert set(body) == {"app", "version"}


class TestErrorEnvelope:
    def test_http_errors_use_the_envelope_and_keep_detail(self, client):
        resp = client.post(f"{API}/auth/login", json={"email": "ghost@example.com", "password": "Ghost1234"})
        assert resp.status_code == 401
        body = resp.json()
        assert body["success"] is False
        assert body["error"]["code"] == "UNAUTHORIZED"
        assert body["error"]["message"] == body["detail"] == "Invalid email or password."
        assert body["error"]["request_id"] == resp.headers["x-request-id"]

    def test_validation_errors_are_readable_and_do_not_echo_input(self, client):
        resp = client.post(f"{API}/auth/register", json=register_payload("weak@example.com", "short"))
        assert resp.status_code == 422
        body = resp.json()
        assert body["error"]["code"] == "VALIDATION_ERROR"
        assert body["detail"] == "Password must be at least 8 characters"
        assert body["error"]["details"][0]["field"] == "body → password"
        assert "short" not in resp.text

    def test_unknown_route_is_enveloped(self, client):
        resp = client.get(f"{API}/nope")
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "NOT_FOUND"

    def test_unhandled_errors_do_not_leak_internals(self, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("secret internal detail")

        monkeypatch.setattr("api.v1.auth.login.get_user_by_email", boom)
        with TestClient(main.app, raise_server_exceptions=False) as client:
            resp = client.post(f"{API}/auth/login", json={"email": "a@example.com", "password": "Passw0rd1"})
        assert resp.status_code == 500
        assert resp.json()["error"]["code"] == "INTERNAL_ERROR"
        assert "secret internal detail" not in resp.text


class TestHeaders:
    def test_security_headers_and_request_id(self, client):
        resp = client.get("/health/live")
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["cache-control"] == "no-store"
        assert resp.headers["x-request-id"]

    def test_cors_preflight(self, client):
        resp = client.options(f"{API}/auth/login", headers={
            "Origin": "https://app.example.com",
            "Access-Control-Request-Method": "POST",
        })
        assert resp.status_code == 200
        assert resp.headers["access-control-allow-origin"] == "*"
        # Wildcard origin must never be combined with credentials.
        assert "access-control-allow-credentials" not in resp.headers


class TestRateLimit:
    @pytest.fixture
    def limited(self):
        app = FastAPI()
        app.add_middleware(RateLimitMiddleware, rpm=3)

        @app.post("/api/v1/auth/login")
        def login():
            return {"ok": True}

        @app.get("/api/v1/clipboard/personal")
        def other():
            return {"ok": True}

        return TestClient(app)

    def test_auth_paths_are_limited(self, limited):
        assert [limited.post("/api/v1/auth/login").status_code for _ in range(5)] == [200, 200, 200, 429, 429]
        blocked = limited.post("/api/v1/auth/login")
        assert blocked.headers["retry-after"] == "60"
        assert blocked.json()["error"]["code"] == "RATE_LIMITED"

    def test_other_paths_are_not_limited(self, limited):
        assert {limited.get("/api/v1/clipboard/personal").status_code for _ in range(10)} == {200}

    def test_window_slides(self, limited, monkeypatch):
        import middleware.rate_limit as rate_limit

        now = [1_000_000.0]
        monkeypatch.setattr(rate_limit.time, "time", lambda: now[0])
        for _ in range(3):
            assert limited.post("/api/v1/auth/login").status_code == 200
        assert limited.post("/api/v1/auth/login").status_code == 429
        now[0] += 61
        assert limited.post("/api/v1/auth/login").status_code == 200


class TestProductionConfig:
    GOOD = dict(
        APP_ENV="production",
        SECRET_KEY="k" * 64,
        DATABASE_URL="postgresql://u:p@db/app",
        CORS_ORIGINS="https://app.example.com, https://admin.example.com",
        SMTP_HOST="smtp.example.com",
        AUTO_ACTIVATE_USERS=False,
    )

    def _settings(self, **overrides):
        return Settings(_env_file=None, **{**self.GOOD, **overrides})

    def test_safe_production_config_is_accepted(self):
        settings = self._settings()
        assert settings.is_production
        assert settings.cors_origins_list == ["https://app.example.com", "https://admin.example.com"]

    @pytest.mark.parametrize("overrides, fragment", [
        ({"SECRET_KEY": "CHANGE_ME_GENERATE_A_REAL_SECRET"}, "SECRET_KEY"),
        ({"SECRET_KEY": "too-short"}, "SECRET_KEY"),
        ({"AUTO_ACTIVATE_USERS": True}, "AUTO_ACTIVATE_USERS"),
        ({"CORS_ORIGINS": "*"}, "CORS_ORIGINS"),
        ({"SMTP_HOST": ""}, "SMTP_HOST"),
    ])
    def test_unsafe_production_config_refuses_to_start(self, overrides, fragment):
        with pytest.raises(ValidationError) as error:
            self._settings(**overrides)
        assert fragment in str(error.value)

    def test_development_allows_convenience_settings(self):
        settings = self._settings(APP_ENV="development", SECRET_KEY="dev", AUTO_ACTIVATE_USERS=True, CORS_ORIGINS="*")
        assert settings.cors_origins_list == ["*"]

    def test_database_url_is_required(self):
        with pytest.raises(ValidationError):
            self._settings(DATABASE_URL="", DB="")

    def test_legacy_postgres_scheme_is_normalised(self):
        assert self._settings(DATABASE_URL="postgres://u:p@db/app").database_url == "postgresql://u:p@db/app"


class TestSecurityPrimitives:
    def test_password_hash_round_trip(self):
        hashed = hash_password("Correct1234")
        assert hashed != "Correct1234"
        assert verify_password("Correct1234", hashed)
        assert not verify_password("Wrong1234", hashed)
        assert not verify_password("Correct1234", None)
        assert not verify_password("Correct1234", "not-a-bcrypt-hash")

    def test_tokens_are_unique_and_typed(self):
        first = create_access_token({"sub": "u"})
        second = create_access_token({"sub": "u"})
        assert first != second
        assert decode_token(first)["type"] == "access"

    def test_tampered_or_foreign_tokens_are_rejected(self):
        token = create_access_token({"sub": "u"})
        assert decode_token(token[:-2] + ("AA" if not token.endswith("AA") else "BB")) is None
        assert decode_token("") is None
        assert decode_token(create_access_token({"sub": "u"}, expires_delta=timedelta(seconds=-1))) is None

    def test_one_time_digest_is_bound_to_its_purpose(self):
        assert one_time_token_digest("verify", "123456") != one_time_token_digest("reset", "123456")
        assert "123456" not in one_time_token_digest("verify", "123456")


class TestUTCDateTime:
    def test_binds_naive_utc_and_returns_aware_utc(self):
        column_type = UTCDateTime()
        plus_two = timezone(timedelta(hours=2))
        stored = column_type.process_bind_param(datetime(2026, 1, 1, 12, 0, tzinfo=plus_two), None)
        assert stored == datetime(2026, 1, 1, 10, 0) and stored.tzinfo is None

        loaded = column_type.process_result_value(stored, None)
        assert loaded == datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
        assert column_type.process_bind_param(None, None) is None
        assert column_type.process_result_value(None, None) is None

    def test_helpers(self):
        assert utcnow().tzinfo is timezone.utc
        assert ensure_utc(datetime(2026, 1, 1)).tzinfo is timezone.utc
