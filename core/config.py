from typing import List

from pydantic import model_validator
from pydantic_settings import BaseSettings

# Values that must never be used as a signing key outside local development.
_PLACEHOLDER_SECRETS = {
    "CHANGE_ME_GENERATE_A_REAL_SECRET",
    "dev_secret_key_change_me_in_prod",
    "changeme",
    "secret",
}


class Settings(BaseSettings):
    # Application
    APP_ENV: str = "development"
    APP_NAME: str = "Cloud Clipboard API"
    APP_VERSION: str = "1.0.0"
    LOG_LEVEL: str = "INFO"

    # JWT — SECRET_KEY *must* be provided via env; no default.
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Database
    DATABASE_URL: str = ""
    DB: str = ""  # backwards compat alias
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

    # Redis (optional — falls back to in-memory if not set)
    REDIS_URL: str = ""

    # CORS — comma-separated origins
    CORS_ORIGINS: str = "*"

    # File Upload
    MAX_UPLOAD_SIZE_MB: int = 10

    # Largest clipboard item accepted, in bytes of UTF-8 content.
    MAX_CLIPBOARD_CONTENT_BYTES: int = 1_000_000

    # Rate limiting (requests per minute for auth endpoints)
    RATE_LIMIT_AUTH_RPM: int = 10

    # Security — account lockout
    MAX_LOGIN_ATTEMPTS: int = 5
    LOCKOUT_DURATION_MINUTES: int = 15

    # Security — password policy
    PASSWORD_MIN_LENGTH: int = 8

    # Dev convenience — auto-activate users without email verification.
    # MUST be false in production so email verification is actually enforced.
    AUTO_ACTIVATE_USERS: bool = False

    # Verification codes / password-reset tokens — time-to-live
    VERIFICATION_CODE_EXPIRE_MINUTES: int = 15
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 30

    # Outbound email (SMTP). Leave SMTP_HOST empty to fall back to logging
    # the email to the console instead of sending it (dev-only fallback —
    # never returns the code/token in the API response either way).
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_USE_TLS: bool = True
    SMTP_FROM_EMAIL: str = "no-reply@cloudclipboard.app"
    SMTP_FROM_NAME: str = "Cloud Clipboard"

    # Social sign-in. Comma-separated lists of the OAuth client IDs whose ID
    # tokens are accepted (the token's `aud` claim must be one of them).
    # Google: the Web client ID (what the mobile SDK puts in `aud`), plus the
    # iOS/Android client IDs if they are used directly.
    # Apple: the iOS bundle identifier (and a Services ID for web, if any).
    # Leave empty to turn that provider off.
    GOOGLE_CLIENT_IDS: str = ""
    APPLE_CLIENT_IDS: str = ""

    model_config = {"env_file": ".env", "extra": "ignore"}

    @property
    def google_client_ids(self) -> List[str]:
        return [c.strip() for c in self.GOOGLE_CLIENT_IDS.split(",") if c.strip()]

    @property
    def apple_client_ids(self) -> List[str]:
        return [c.strip() for c in self.APPLE_CLIENT_IDS.split(",") if c.strip()]

    @property
    def cors_origins_list(self) -> List[str]:
        """Parse CORS_ORIGINS string into a list."""
        if self.CORS_ORIGINS.strip() == "*":
            return ["*"]
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.lower() in ("production", "prod")

    @property
    def database_url(self) -> str:
        """The effective SQLAlchemy URL (DATABASE_URL, or the legacy DB alias)."""
        url = (self.DATABASE_URL or self.DB).strip()
        # Some hosts hand out the legacy "postgres://" scheme, which SQLAlchemy 2 rejects.
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        return url

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        if not self.database_url:
            raise ValueError("DATABASE_URL is not set")

        if not self.is_production:
            return self

        # Refuse to boot a production process with an unsafe configuration —
        # a loud startup failure is far better than a silently insecure API.
        problems: list[str] = []
        if self.SECRET_KEY in _PLACEHOLDER_SECRETS or len(self.SECRET_KEY) < 32:
            problems.append("SECRET_KEY must be a random value of at least 32 characters")
        if self.AUTO_ACTIVATE_USERS:
            problems.append("AUTO_ACTIVATE_USERS must be false (it disables email verification)")
        if self.cors_origins_list == ["*"]:
            problems.append("CORS_ORIGINS must be an explicit origin list, not '*'")
        if not self.SMTP_HOST:
            problems.append("SMTP_HOST must be set (otherwise verification codes are only logged)")
        if problems:
            raise ValueError("Unsafe production configuration: " + "; ".join(problems))
        return self


settings = Settings()
