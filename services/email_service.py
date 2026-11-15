"""
Email Service
=============
Thin wrapper around smtplib for sending transactional emails
(verification codes, password-reset links).

If SMTP_HOST is not configured, the email is logged to the console
instead of being sent — this keeps local development unblocked without
ever falling back to putting secrets in an API response.
"""

import logging
import smtplib
from email.message import EmailMessage

from core.config import settings

logger = logging.getLogger("cloud_clipboard")


def send_email(to_email: str, subject: str, body: str) -> None:
    """
    Send a plain-text email, or log it to the console if SMTP is not configured.

    Never raises on a configuration/delivery failure for auth flows that must
    still return a generic "if that email exists..." response to the caller.
    """
    if not settings.SMTP_HOST:
        logger.warning(
            "[DEV EMAIL — SMTP not configured] To: %s | Subject: %s\n%s",
            to_email, subject, body,
        )
        return

    message = EmailMessage()
    message["From"] = f"{settings.SMTP_FROM_NAME} <{settings.SMTP_FROM_EMAIL}>"
    message["To"] = to_email
    message["Subject"] = subject
    message.set_content(body)

    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10) as server:
            if settings.SMTP_USE_TLS:
                server.starttls()
            if settings.SMTP_USERNAME:
                server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            server.send_message(message)
    except Exception as exc:
        # Never leak SMTP/network errors to the caller of an auth endpoint —
        # log server-side so delivery problems are still observable.
        logger.error("Failed to send email to %s: %s", to_email, exc)


def send_verification_email(to_email: str, code: str, expire_minutes: int) -> None:
    send_email(
        to_email,
        subject="Verify your Cloud Clipboard account",
        body=(
            f"Your verification code is: {code}\n\n"
            f"This code expires in {expire_minutes} minutes.\n"
            "If you did not create a Cloud Clipboard account, you can ignore this email."
        ),
    )


def send_password_reset_email(to_email: str, token: str, expire_minutes: int) -> None:
    send_email(
        to_email,
        subject="Reset your Cloud Clipboard password",
        body=(
            f"Your password reset code is: {token}\n\n"
            f"This code expires in {expire_minutes} minutes.\n"
            "If you did not request a password reset, you can ignore this email."
        ),
    )
