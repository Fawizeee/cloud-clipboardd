"""
Social sign-in (Google, Apple)
==============================
The mobile app signs in with the provider's native SDK and sends us the
resulting OpenID Connect **ID token**. We never trust the profile data the
client sends alongside it: the email comes only from the verified token.

Verification: RS256 signature against the provider's published JWKS, plus
`iss`, `aud` (must be one of our configured client IDs) and `exp`.
"""
import json
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from jose import jwt
from jose.exceptions import JWTError

from core.config import settings


class SocialTokenError(Exception):
    """The ID token is missing, malformed, expired, or not meant for us."""


class ProviderNotConfigured(Exception):
    """No client IDs are configured for this provider."""


@dataclass(frozen=True)
class Provider:
    name: str
    jwks_url: str
    issuers: tuple
    client_ids: Callable[[], List[str]]


PROVIDERS: Dict[str, Provider] = {
    "google": Provider(
        name="google",
        jwks_url="https://www.googleapis.com/oauth2/v3/certs",
        issuers=("https://accounts.google.com", "accounts.google.com"),
        client_ids=lambda: settings.google_client_ids,
    ),
    "apple": Provider(
        name="apple",
        jwks_url="https://appleid.apple.com/auth/keys",
        issuers=("https://appleid.apple.com",),
        client_ids=lambda: settings.apple_client_ids,
    ),
}


@dataclass(frozen=True)
class SocialIdentity:
    provider: str
    subject: str
    email: str
    given_name: str = ""
    family_name: str = ""


# ── JWKS cache ────────────────────────────────────────────────────────────────

_JWKS_TTL_SECONDS = 6 * 60 * 60
_jwks_cache: Dict[str, tuple] = {}
_jwks_lock = threading.Lock()


def _fetch_jwks(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 (fixed https URLs)
        return json.loads(response.read().decode("utf-8"))


def _get_jwks(url: str, force_refresh: bool = False) -> dict:
    with _jwks_lock:
        cached = _jwks_cache.get(url)
        if cached and not force_refresh and time.monotonic() - cached[0] < _JWKS_TTL_SECONDS:
            return cached[1]
    keys = _fetch_jwks(url)
    with _jwks_lock:
        _jwks_cache[url] = (time.monotonic(), keys)
    return keys


def _key_for(jwks: dict, kid: Optional[str]) -> Optional[dict]:
    for key in jwks.get("keys", []):
        if key.get("kid") == kid:
            return key
    return None


# ── Verification ──────────────────────────────────────────────────────────────

def _is_true(value) -> bool:
    return value is True or (isinstance(value, str) and value.lower() == "true")


def verify_id_token(provider_name: str, id_token: str) -> SocialIdentity:
    provider = PROVIDERS.get(provider_name)
    if provider is None:
        raise SocialTokenError("Unsupported provider.")

    audiences = provider.client_ids()
    if not audiences:
        raise ProviderNotConfigured(f"{provider_name.title()} sign-in is not set up on this server.")

    try:
        header = jwt.get_unverified_header(id_token)
    except JWTError as exc:
        raise SocialTokenError("Malformed ID token.") from exc

    if header.get("alg") != "RS256":
        raise SocialTokenError("Unexpected token algorithm.")

    try:
        jwks = _get_jwks(provider.jwks_url)
        key = _key_for(jwks, header.get("kid"))
        if key is None:
            # Providers rotate keys; refetch once before giving up.
            key = _key_for(_get_jwks(provider.jwks_url, force_refresh=True), header.get("kid"))
    except OSError as exc:
        raise SocialTokenError("Could not reach the sign-in provider. Try again.") from exc
    if key is None:
        raise SocialTokenError("Unknown signing key.")

    claims = None
    for audience in audiences:
        try:
            claims = jwt.decode(
                id_token,
                key,
                algorithms=["RS256"],
                audience=audience,
                options={"verify_at_hash": False},
            )
            break
        except jwt.JWTClaimsError:
            continue  # wrong audience for this client ID; try the next
        except JWTError as exc:
            raise SocialTokenError("Invalid or expired ID token.") from exc
    if claims is None:
        raise SocialTokenError("ID token was not issued for this app.")

    if claims.get("iss") not in provider.issuers:
        raise SocialTokenError("ID token issuer is not trusted.")

    email = (claims.get("email") or "").strip().lower()
    if not email:
        raise SocialTokenError("The provider did not share an email address.")
    # Google always sends email_verified; Apple sends it as "true" (string)
    # and only issues tokens for emails it has verified.
    if provider_name == "google" and not _is_true(claims.get("email_verified")):
        raise SocialTokenError("This Google account's email is not verified.")
    if provider_name == "apple" and "email_verified" in claims and not _is_true(claims["email_verified"]):
        raise SocialTokenError("This Apple ID's email is not verified.")

    return SocialIdentity(
        provider=provider_name,
        subject=str(claims.get("sub", "")),
        email=email,
        given_name=(claims.get("given_name") or "").strip(),
        family_name=(claims.get("family_name") or "").strip(),
    )
