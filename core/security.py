import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta
from typing import Any, Dict, Optional

import bcrypt
from jose import JWTError, jwt

from core.config import settings
from core.datetime_utils import utcnow

# bcrypt only looks at the first 72 bytes of a password and newer releases
# raise on anything longer, so the limit is enforced at validation time.
BCRYPT_MAX_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    """Hash a password using bcrypt."""
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: Optional[str]) -> bool:
    """Verify a password against a bcrypt hash. Never raises."""
    if not hashed_password:
        return False
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# A real hash to compare against when the account does not exist, so a login
# attempt costs the same whether or not the email is registered.
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


def burn_password_check(plain_password: str) -> None:
    """Spend the same time as a real password check (timing-attack protection)."""
    verify_password(plain_password, _DUMMY_PASSWORD_HASH)


def _create_token(data: Dict[str, Any], token_type: str, expires_delta: timedelta) -> str:
    now = utcnow()
    to_encode = data.copy()
    to_encode.update({
        "exp": now + expires_delta,
        "iat": now,
        "jti": uuid.uuid4().hex,  # makes every issued token unique
        "type": token_type,
    })
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_access_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Create a short-lived JWT access token."""
    return _create_token(
        data, "access", expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )


def create_refresh_token(data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
    """Create a long-lived JWT refresh token."""
    return _create_token(
        data, "refresh", expires_delta or timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    )


def decode_token(token: str) -> Optional[Dict[str, Any]]:
    """Decode and verify a JWT. Returns the payload, or None if invalid/expired."""
    if not token or not isinstance(token, str) or token.count(".") != 2:
        return None
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError:
        return None


def hash_token(token: str) -> str:
    """SHA-256 of a high-entropy token, for storing it at rest."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def one_time_token_digest(purpose: str, token: str) -> str:
    """
    Digest stored for an emailed one-time code.

    The purpose is part of the stored value so a code issued for one flow
    (e.g. the 6-digit email-verification code) can never be replayed against
    another (e.g. password reset), and the raw code is never kept at rest.
    """
    return f"{purpose}:{hash_token(token)}"


def constant_time_equals(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def generate_verification_token() -> str:
    """Generate a secure random 6-digit code for email verification."""
    return str(secrets.randbelow(900000) + 100000)


def generate_password_reset_token() -> str:
    """Generate a secure random token for password reset."""
    return secrets.token_urlsafe(32)
