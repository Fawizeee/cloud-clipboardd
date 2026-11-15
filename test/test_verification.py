"""
Email Verification & Password Reset Tests
=========================================
These run with AUTO_ACTIVATE_USERS disabled — i.e. the production flow.
"""

from datetime import timedelta

from core.datetime_utils import utcnow
from db.models.user import User
from test.conftest import API, bearer, last_code, login_user, register_payload, register_user


def _register(client, email="new@example.com", password="Secure1234"):
    resp = client.post(f"{API}/auth/register", json=register_payload(email, password))
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestEmailVerification:
    def test_register_requires_verification_and_issues_no_tokens(self, client, outbox, require_verification):
        data = _register(client)
        assert data["is_verified"] is False
        assert data["token"] is None
        assert data["refresh_token"] is None
        assert len(outbox) == 1 and outbox[0][0] == "new@example.com"

    def test_code_is_not_stored_in_plain_text(self, client, outbox, db_session, require_verification):
        _register(client)
        code = last_code(outbox, "new@example.com")
        stored = db_session.query(User).one().verification_token
        assert code not in stored

    def test_login_blocked_until_verified(self, client, outbox, require_verification):
        _register(client)
        resp = client.post(f"{API}/auth/login", json={"email": "new@example.com", "password": "Secure1234"})
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "EMAIL_NOT_VERIFIED"

    def test_unverified_status_is_not_revealed_without_the_password(self, client, outbox, require_verification):
        _register(client)
        resp = client.post(f"{API}/auth/login", json={"email": "new@example.com", "password": "WrongPass1"})
        assert resp.status_code == 401

    def test_verify_then_login(self, client, outbox, require_verification):
        _register(client)
        code = last_code(outbox, "new@example.com")

        resp = client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": code})
        assert resp.status_code == 200, resp.text

        data = login_user(client, "new@example.com", "Secure1234")
        assert data["is_verified"] is True
        assert client.get(f"{API}/auth/profile", headers=bearer(data["token"])).status_code == 200

    def test_wrong_code_is_rejected(self, client, outbox, require_verification):
        _register(client)
        code = last_code(outbox, "new@example.com")
        wrong = "000000" if code != "000000" else "111111"
        resp = client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": wrong})
        assert resp.status_code == 400

    def test_unknown_email_gets_the_same_error_as_a_wrong_code(self, client, outbox, require_verification):
        _register(client)
        wrong = client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": "000000"})
        unknown = client.post(f"{API}/auth/verify", json={"email": "nobody@example.com", "code": "000000"})
        assert unknown.status_code == wrong.status_code == 400
        assert unknown.json()["detail"] == wrong.json()["detail"]

    def test_expired_code_is_rejected(self, client, outbox, db_session, require_verification):
        _register(client)
        code = last_code(outbox, "new@example.com")
        db_session.query(User).update({User.verification_token_expires_at: utcnow() - timedelta(minutes=1)})
        db_session.commit()

        resp = client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": code})
        assert resp.status_code == 400

    def test_code_is_single_use_and_verify_is_idempotent(self, client, outbox, require_verification):
        _register(client)
        code = last_code(outbox, "new@example.com")
        assert client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": code}).status_code == 200
        again = client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": code})
        assert again.status_code == 200
        assert "already verified" in again.json()["message"]

    def test_resend_issues_a_new_code_and_invalidates_the_old_one(self, client, outbox, require_verification):
        _register(client)
        old_code = last_code(outbox, "new@example.com")

        # Loop until the random code differs so the assertion below is meaningful.
        for _ in range(5):
            assert client.post(f"{API}/auth/resend-verify", json={"email": "new@example.com"}).status_code == 200
            new_code = last_code(outbox, "new@example.com")
            if new_code != old_code:
                break
        assert new_code != old_code

        assert client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": old_code}).status_code == 400
        assert client.post(f"{API}/auth/verify", json={"email": "new@example.com", "code": new_code}).status_code == 200

    def test_resend_for_unknown_email_sends_nothing(self, client, outbox, require_verification):
        resp = client.post(f"{API}/auth/resend-verify", json={"email": "nobody@example.com"})
        assert resp.status_code == 200
        assert outbox == []

    def test_email_is_case_insensitive(self, client, outbox, require_verification):
        _register(client, "Mixed.Case@Example.com")
        code = last_code(outbox, "mixed.case@example.com")
        verified = client.post(f"{API}/auth/verify", json={"email": "MIXED.case@example.COM", "code": code})
        assert verified.status_code == 200
        login_user(client, "mixed.CASE@example.com", "Secure1234")

        dupe = client.post(f"{API}/auth/register", json=register_payload("MIXED.CASE@EXAMPLE.COM", "Secure1234"))
        assert dupe.status_code == 400


class TestPasswordReset:
    def _request(self, client, email):
        resp = client.post(f"{API}/auth/password-reset/request", json={"email": email})
        assert resp.status_code == 200
        return resp.json()

    def test_full_reset_flow(self, client, outbox):
        old = register_user(client, "reset@example.com", "Before1234")
        self._request(client, "reset@example.com")
        token = last_code(outbox, "reset@example.com")

        resp = client.post(f"{API}/auth/password-reset/confirm", json={
            "token": token, "new_password": "After12345", "confirm_password": "After12345",
        })
        assert resp.status_code == 200, resp.text

        # Existing sessions are revoked, the old password is dead, the new one works.
        assert client.get(f"{API}/auth/profile", headers=bearer(old["token"])).status_code == 401
        assert client.post(
            f"{API}/auth/login", json={"email": "reset@example.com", "password": "Before1234"}
        ).status_code == 401
        login_user(client, "reset@example.com", "After12345")

    def test_token_is_single_use(self, client, outbox):
        register_user(client, "once@example.com", "Before1234")
        self._request(client, "once@example.com")
        token = last_code(outbox, "once@example.com")
        body = {"token": token, "new_password": "After12345", "confirm_password": "After12345"}

        assert client.post(f"{API}/auth/password-reset/confirm", json=body).status_code == 200
        assert client.post(f"{API}/auth/password-reset/confirm", json=body).status_code == 400

    def test_expired_token_is_rejected(self, client, outbox, db_session):
        register_user(client, "late@example.com", "Before1234")
        self._request(client, "late@example.com")
        token = last_code(outbox, "late@example.com")
        db_session.query(User).update({User.verification_token_expires_at: utcnow() - timedelta(minutes=1)})
        db_session.commit()

        resp = client.post(f"{API}/auth/password-reset/confirm", json={
            "token": token, "new_password": "After12345", "confirm_password": "After12345",
        })
        assert resp.status_code == 400

    def test_invalid_token_is_rejected(self, client):
        resp = client.post(f"{API}/auth/password-reset/confirm", json={
            "token": "nope", "new_password": "After12345", "confirm_password": "After12345",
        })
        assert resp.status_code == 400

    def test_weak_new_password_is_rejected(self, client, outbox):
        register_user(client, "weak@example.com", "Before1234")
        self._request(client, "weak@example.com")
        token = last_code(outbox, "weak@example.com")
        resp = client.post(f"{API}/auth/password-reset/confirm", json={
            "token": token, "new_password": "short", "confirm_password": "short",
        })
        assert resp.status_code == 422

    def test_unknown_email_gets_identical_response_and_no_email(self, client, outbox):
        register_user(client, "known@example.com", "Before1234")
        known = self._request(client, "known@example.com")
        unknown = self._request(client, "nobody@example.com")
        assert known == unknown
        assert [to for to, _s, _b in outbox] == ["known@example.com"]

    def test_verification_code_cannot_be_used_as_a_reset_token(self, client, outbox, require_verification):
        """A 6-digit verification code must never be able to reset a password."""
        _register(client, "victim@example.com", "Before1234")
        code = last_code(outbox, "victim@example.com")

        resp = client.post(f"{API}/auth/password-reset/confirm", json={
            "token": code, "new_password": "Hacked1234", "confirm_password": "Hacked1234",
        })
        assert resp.status_code == 400

    def test_reset_token_cannot_be_used_as_a_verification_code(self, client, outbox, require_verification):
        _register(client, "swap@example.com", "Before1234")
        self._request(client, "swap@example.com")
        token = last_code(outbox, "swap@example.com")
        resp = client.post(f"{API}/auth/verify", json={"email": "swap@example.com", "code": token})
        assert resp.status_code == 400

    def test_reset_unlocks_a_locked_account(self, client, outbox):
        register_user(client, "locked@example.com", "Before1234")
        for _ in range(5):
            client.post(f"{API}/auth/login", json={"email": "locked@example.com", "password": "WrongPass1"})
        assert client.post(
            f"{API}/auth/login", json={"email": "locked@example.com", "password": "Before1234"}
        ).status_code == 423

        self._request(client, "locked@example.com")
        token = last_code(outbox, "locked@example.com")
        client.post(f"{API}/auth/password-reset/confirm", json={
            "token": token, "new_password": "After12345", "confirm_password": "After12345",
        })
        login_user(client, "locked@example.com", "After12345")


class TestLockout:
    def test_lockout_expires(self, client, db_session):
        register_user(client, "wait@example.com", "Waiting123")
        for _ in range(5):
            client.post(f"{API}/auth/login", json={"email": "wait@example.com", "password": "WrongPass1"})

        db_session.query(User).update({User.locked_until: utcnow() - timedelta(seconds=1)})
        db_session.commit()

        login_user(client, "wait@example.com", "Waiting123")

    def test_successful_login_resets_the_counter(self, client, db_session):
        register_user(client, "count@example.com", "Counter123")
        for _ in range(3):
            client.post(f"{API}/auth/login", json={"email": "count@example.com", "password": "WrongPass1"})
        login_user(client, "count@example.com", "Counter123")
        assert db_session.query(User).one().login_attempts == "0"

    def test_overlong_password_is_rejected_cleanly(self, client):
        resp = client.post(f"{API}/auth/register", json=register_payload("long@example.com", "Aa1" + "x" * 100))
        assert resp.status_code == 422
