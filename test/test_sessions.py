"""
Session Tests
=============
Multi-device sessions, refresh-token rotation and revocation.
"""

from datetime import timedelta

from core.datetime_utils import utcnow
from core.security import create_access_token, create_refresh_token
from db.models.user_session import UserSession
from test.conftest import API, bearer, login_user, register_user


def _profile(client, token):
    return client.get(f"{API}/auth/profile", headers=bearer(token))


class TestMultiDevice:
    def test_second_login_does_not_sign_out_the_first_device(self, client):
        """The core promise of a cross-device app: two devices signed in at once."""
        register_user(client, "multi@example.com", "Multi1234")
        phone = login_user(client, "multi@example.com", "Multi1234")
        laptop = login_user(client, "multi@example.com", "Multi1234")

        assert phone["token"] != laptop["token"]
        assert _profile(client, phone["token"]).status_code == 200
        assert _profile(client, laptop["token"]).status_code == 200

    def test_logout_only_ends_the_current_session(self, client):
        register_user(client, "one@example.com", "Logout1234")
        phone = login_user(client, "one@example.com", "Logout1234")
        laptop = login_user(client, "one@example.com", "Logout1234")

        assert client.post(f"{API}/auth/logout", headers=bearer(phone["token"])).status_code == 200

        assert _profile(client, phone["token"]).status_code == 401
        assert _profile(client, laptop["token"]).status_code == 200

    def test_logout_all_ends_every_session(self, client):
        register_user(client, "all@example.com", "Logout1234")
        phone = login_user(client, "all@example.com", "Logout1234")
        laptop = login_user(client, "all@example.com", "Logout1234")

        assert client.post(f"{API}/auth/logout-all", headers=bearer(phone["token"])).status_code == 200

        assert _profile(client, phone["token"]).status_code == 401
        assert _profile(client, laptop["token"]).status_code == 401

    def test_list_and_revoke_sessions(self, client):
        register_user(client, "list@example.com", "Listed1234")
        phone = login_user(
            client, "list@example.com", "Listed1234",
            device_info={"device_name": "Pixel", "platform": "android"},
        )
        laptop = login_user(client, "list@example.com", "Listed1234")

        sessions = client.get(f"{API}/auth/sessions", headers=bearer(laptop["token"])).json()
        # register + two logins
        assert len(sessions) == 3
        assert [s["current"] for s in sessions].count(True) == 1
        pixel = next(s for s in sessions if s["device_name"] == "Pixel")
        assert pixel["platform"] == "android"

        resp = client.delete(f"{API}/auth/sessions/{pixel['id']}", headers=bearer(laptop["token"]))
        assert resp.status_code == 200
        assert _profile(client, phone["token"]).status_code == 401
        assert _profile(client, laptop["token"]).status_code == 200

    def test_cannot_revoke_another_users_session(self, client):
        alice = register_user(client, "alice@example.com", "Alice1234")
        bob = register_user(client, "bob@example.com", "Bobby1234")
        alice_session = client.get(f"{API}/auth/sessions", headers=bearer(alice["token"])).json()[0]

        resp = client.delete(f"{API}/auth/sessions/{alice_session['id']}", headers=bearer(bob["token"]))
        assert resp.status_code == 404
        assert _profile(client, alice["token"]).status_code == 200


class TestRefreshRotation:
    def test_refresh_returns_a_new_working_pair(self, client):
        data = register_user(client, "rot@example.com", "Rotate1234")
        resp = client.post(f"{API}/auth/refresh", json={"refresh_token": data["refresh_token"]})
        assert resp.status_code == 200
        body = resp.json()
        assert body["refresh_token"] != data["refresh_token"]
        assert body["expires_in"] > 0
        assert _profile(client, body["access_token"]).status_code == 200

        # The new refresh token works too.
        again = client.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]})
        assert again.status_code == 200

    def test_reusing_a_refresh_token_revokes_the_session(self, client):
        data = register_user(client, "reuse@example.com", "Reuse12345")
        first = client.post(f"{API}/auth/refresh", json={"refresh_token": data["refresh_token"]}).json()

        # Replaying the already-used token is treated as theft…
        replay = client.post(f"{API}/auth/refresh", json={"refresh_token": data["refresh_token"]})
        assert replay.status_code == 401

        # …so the session is gone for everyone holding its tokens.
        assert _profile(client, first["access_token"]).status_code == 401
        assert client.post(f"{API}/auth/refresh", json={"refresh_token": first["refresh_token"]}).status_code == 401

    def test_access_token_is_not_accepted_as_refresh_token(self, client):
        data = register_user(client, "type@example.com", "Types12345")
        resp = client.post(f"{API}/auth/refresh", json={"refresh_token": data["token"]})
        assert resp.status_code == 401

    def test_refresh_token_is_not_accepted_as_access_token(self, client):
        data = register_user(client, "type2@example.com", "Types12345")
        assert _profile(client, data["refresh_token"]).status_code == 401

    def test_expired_session_is_rejected(self, client, db_session):
        data = register_user(client, "expired@example.com", "Expire1234")
        db_session.query(UserSession).update({UserSession.expires_at: utcnow() - timedelta(minutes=1)})
        db_session.commit()

        assert _profile(client, data["token"]).status_code == 401
        assert client.post(f"{API}/auth/refresh", json={"refresh_token": data["refresh_token"]}).status_code == 401


class TestTokenValidation:
    def test_missing_token(self, client):
        resp = client.get(f"{API}/auth/profile")
        assert resp.status_code == 401
        assert resp.headers["www-authenticate"] == "Bearer"

    def test_garbage_token(self, client):
        assert _profile(client, "not-a-jwt").status_code == 401
        assert _profile(client, "a.b.c").status_code == 401

    def test_expired_access_token(self, client):
        data = register_user(client, "old@example.com", "Oldie12345")
        session = client.get(f"{API}/auth/sessions", headers=bearer(data["token"])).json()[0]
        expired = create_access_token(
            {"sub": data["id"], "sid": session["id"]}, expires_delta=timedelta(seconds=-5)
        )
        assert _profile(client, expired).status_code == 401

    def test_token_without_a_session_is_rejected(self, client):
        """A correctly signed token is not enough — it must belong to a live session."""
        data = register_user(client, "nosid@example.com", "NoSid12345")
        assert _profile(client, create_access_token({"sub": data["id"]})).status_code == 401
        forged_session = "00000000-0000-0000-0000-000000000000"
        assert _profile(client, create_access_token({"sub": data["id"], "sid": forged_session})).status_code == 401
        assert client.post(
            f"{API}/auth/refresh",
            json={"refresh_token": create_refresh_token({"sub": data["id"], "sid": forged_session})},
        ).status_code == 401

    def test_token_for_another_users_session_is_rejected(self, client):
        alice = register_user(client, "a@example.com", "Alice1234")
        bob = register_user(client, "b@example.com", "Bobby1234")
        alice_session = client.get(f"{API}/auth/sessions", headers=bearer(alice["token"])).json()[0]
        mixed = create_access_token({"sub": bob["id"], "sid": alice_session["id"]})
        assert _profile(client, mixed).status_code == 401


class TestPasswordChangeRevokesSessions:
    def test_change_password_signs_out_every_device(self, client):
        register_user(client, "chg@example.com", "OldPass123")
        phone = login_user(client, "chg@example.com", "OldPass123")
        laptop = login_user(client, "chg@example.com", "OldPass123")

        resp = client.post(f"{API}/auth/change-password", json={
            "current_password": "OldPass123",
            "new_password": "NewPass123",
            "confirm_password": "NewPass123",
        }, headers=bearer(phone["token"]))
        assert resp.status_code == 200

        assert _profile(client, phone["token"]).status_code == 401
        assert _profile(client, laptop["token"]).status_code == 401
        assert client.post(f"{API}/auth/refresh", json={"refresh_token": laptop["refresh_token"]}).status_code == 401

        # Old password no longer works, new one does.
        old = client.post(f"{API}/auth/login", json={"email": "chg@example.com", "password": "OldPass123"})
        assert old.status_code == 401
        login_user(client, "chg@example.com", "NewPass123")

    def test_new_password_must_differ(self, client):
        data = register_user(client, "same@example.com", "SamePass123")
        resp = client.post(f"{API}/auth/change-password", json={
            "current_password": "SamePass123",
            "new_password": "SamePass123",
            "confirm_password": "SamePass123",
        }, headers=bearer(data["token"]))
        assert resp.status_code == 400

    def test_delete_account_ends_sessions_and_blocks_login(self, client):
        data = register_user(client, "gone@example.com", "Gone123456")
        assert client.delete(f"{API}/auth/profile", headers=bearer(data["token"])).status_code == 200

        assert _profile(client, data["token"]).status_code == 401
        resp = client.post(f"{API}/auth/login", json={"email": "gone@example.com", "password": "Gone123456"})
        assert resp.status_code == 401
        # The address stays reserved rather than silently reusable.
        again = client.post(f"{API}/auth/register", json={
            "email": "gone@example.com", "password": "Gone123456", "confirm_password": "Gone123456",
            "first_name": "Back", "last_name": "Again",
        })
        assert again.status_code == 400
