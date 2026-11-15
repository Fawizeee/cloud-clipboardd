"""
Auth Endpoint Tests
===================
Tests for registration, login, token refresh, logout, profile, and password change.
"""

from test.conftest import register_user, get_auth_headers


class TestRegistration:
    def test_register_success(self, client):
        resp = client.post("/api/v1/auth/register", json={
            "username": "newuser",
            "email": "new@example.com",
            "password": "Secure1234",
            "confirm_password": "Secure1234",
            "first_name": "New",
            "last_name": "User",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["email"] == "new@example.com"
        assert "token" in data
        assert "refresh_token" in data

    def test_register_duplicate_email(self, client):
        register_user(client, "dupe@example.com")
        resp = client.post("/api/v1/auth/register", json={
            "username": "dupe",
            "email": "dupe@example.com",
            "password": "Secure1234",
            "confirm_password": "Secure1234",
            "first_name": "Dupe",
            "last_name": "User",
        })
        assert resp.status_code == 400

    def test_register_password_mismatch(self, client):
        resp = client.post("/api/v1/auth/register", json={
            "username": "mismatch",
            "email": "mismatch@example.com",
            "password": "Secure1234",
            "confirm_password": "Different1234",
            "first_name": "Mis",
            "last_name": "Match",
        })
        assert resp.status_code == 422

    def test_register_weak_password(self, client):
        resp = client.post("/api/v1/auth/register", json={
            "username": "weak",
            "email": "weak@example.com",
            "password": "short",
            "confirm_password": "short",
            "first_name": "Weak",
            "last_name": "Pass",
        })
        assert resp.status_code == 422


class TestLogin:
    def test_login_success(self, client):
        register_user(client, "login@example.com", "Login1234")
        resp = client.post("/api/v1/auth/login", json={
            "email": "login@example.com",
            "password": "Login1234",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert "token" in data

    def test_login_wrong_password(self, client):
        register_user(client, "wrong@example.com", "Right1234")
        resp = client.post("/api/v1/auth/login", json={
            "email": "wrong@example.com",
            "password": "WrongPass1",
        })
        assert resp.status_code == 401

    def test_login_nonexistent_user(self, client):
        # Returns the same 401 as a wrong password — a 404 here would let an
        # attacker enumerate which emails are registered.
        resp = client.post("/api/v1/auth/login", json={
            "email": "ghost@example.com",
            "password": "Ghost1234",
        })
        assert resp.status_code == 401

    def test_login_account_lockout(self, client):
        register_user(client, "lock@example.com", "Lock12345")
        # Exhaust login attempts
        for _ in range(5):
            client.post("/api/v1/auth/login", json={
                "email": "lock@example.com",
                "password": "WrongPass1",
            })
        # Next attempt should be locked
        resp = client.post("/api/v1/auth/login", json={
            "email": "lock@example.com",
            "password": "Lock12345",
        })
        assert resp.status_code == 423


class TestTokenRefresh:
    def test_refresh_success(self, client):
        data = register_user(client, "refresh@example.com", "Refresh123")
        resp = client.post("/api/v1/auth/refresh", json={
            "refresh_token": data["refresh_token"],
        })
        assert resp.status_code == 200
        assert "access_token" in resp.json()

    def test_refresh_invalid_token(self, client):
        resp = client.post("/api/v1/auth/refresh", json={
            "refresh_token": "invalid.token.here",
        })
        assert resp.status_code == 401


class TestLogout:
    def test_logout_success(self, client):
        headers = get_auth_headers(client, "logout@example.com", "Logout1234")
        resp = client.post("/api/v1/auth/logout", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["success"] is True

    def test_logout_revokes_access_token(self, client):
        """A token must stop working immediately after logout, not just expire naturally."""
        headers = get_auth_headers(client, "revoke@example.com", "Revoke1234")
        client.post("/api/v1/auth/logout", headers=headers)

        resp = client.get("/api/v1/auth/profile", headers=headers)
        assert resp.status_code == 401

    def test_logout_revokes_refresh_token(self, client):
        data = register_user(client, "revokerefresh@example.com", "Revoke1234")
        client.post(
            "/api/v1/auth/logout",
            headers={"Authorization": f"Bearer {data['token']}"},
        )

        resp = client.post("/api/v1/auth/refresh", json={"refresh_token": data["refresh_token"]})
        assert resp.status_code == 401


class TestPasswordReset:
    def test_request_does_not_leak_token(self, client):
        register_user(client, "reset@example.com", "Reset1234")
        resp = client.post("/api/v1/auth/password-reset/request", json={"email": "reset@example.com"})
        assert resp.status_code == 200
        body = resp.json()
        assert "reset_token" not in body
        assert "token" not in body

    def test_request_unknown_email_same_response(self, client):
        resp = client.post("/api/v1/auth/password-reset/request", json={"email": "nobody@example.com"})
        assert resp.status_code == 200
        assert "reset_token" not in resp.json()


class TestProfile:
    def test_get_profile(self, client):
        headers = get_auth_headers(client, "profile@example.com", "Profile123")
        resp = client.get("/api/v1/auth/profile", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["email"] == "profile@example.com"
        assert data["first_name"] == "Test"

    def test_update_profile(self, client):
        headers = get_auth_headers(client, "update@example.com", "Update1234")
        resp = client.patch("/api/v1/auth/profile", json={
            "first_name": "Updated",
            "last_name": "Name",
        }, headers=headers)
        assert resp.status_code == 200
        assert resp.json()["first_name"] == "Updated"

    def test_delete_account(self, client):
        headers = get_auth_headers(client, "delete@example.com", "Delete1234")
        resp = client.delete("/api/v1/auth/profile", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["success"] is True


class TestChangePassword:
    def test_change_password_success(self, client):
        headers = get_auth_headers(client, "chpw@example.com", "OldPass123")
        resp = client.post("/api/v1/auth/change-password", json={
            "current_password": "OldPass123",
            "new_password": "NewPass123",
            "confirm_password": "NewPass123",
        }, headers=headers)
        assert resp.status_code == 200

    def test_change_password_wrong_current(self, client):
        headers = get_auth_headers(client, "chpw2@example.com", "Correct123")
        resp = client.post("/api/v1/auth/change-password", json={
            "current_password": "Wrong1234",
            "new_password": "NewPass123",
            "confirm_password": "NewPass123",
        }, headers=headers)
        assert resp.status_code == 400
