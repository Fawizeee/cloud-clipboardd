"""
Application Exceptions & Global Handlers
=========================================
Provides a unified exception hierarchy and FastAPI exception handlers
that guarantee every error response follows the same envelope:

    {
        "success": false,
        "error": {
            "code": "NOT_FOUND",
            "message": "Clipboard item not found",
            "request_id": "abc-123"
        },
        "detail": "Clipboard item not found"
    }

``detail`` mirrors ``error.message`` so clients written against FastAPI's
default error shape keep working.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("cloud_clipboard")


# ── Exception hierarchy ───────────────────────────────────────────────────────

class AppException(Exception):
    """Base application exception.  All custom errors should extend this."""

    def __init__(
        self,
        message: str = "An unexpected error occurred",
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
        error_code: str = "INTERNAL_ERROR",
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.details = details


class NotFoundException(AppException):
    def __init__(self, message: str = "Resource not found") -> None:
        super().__init__(message, status.HTTP_404_NOT_FOUND, "NOT_FOUND")


class ConflictException(AppException):
    def __init__(self, message: str = "Resource already exists") -> None:
        super().__init__(message, status.HTTP_409_CONFLICT, "CONFLICT")


class ForbiddenException(AppException):
    def __init__(self, message: str = "Forbidden") -> None:
        super().__init__(message, status.HTTP_403_FORBIDDEN, "FORBIDDEN")


class UnauthorizedException(AppException):
    def __init__(self, message: str = "Unauthorized") -> None:
        super().__init__(message, status.HTTP_401_UNAUTHORIZED, "UNAUTHORIZED")


class ValidationException(AppException):
    def __init__(self, message: str = "Validation error", details: Any = None) -> None:
        super().__init__(message, 422, "VALIDATION_ERROR", details)


class RateLimitException(AppException):
    def __init__(self, message: str = "Too many requests") -> None:
        super().__init__(message, status.HTTP_429_TOO_MANY_REQUESTS, "RATE_LIMITED")


class AccountLockedException(AppException):
    def __init__(self, message: str = "Account is temporarily locked") -> None:
        super().__init__(message, status.HTTP_423_LOCKED, "ACCOUNT_LOCKED")


class EmailNotVerifiedException(AppException):
    def __init__(self, message: str = "Please verify your email before logging in") -> None:
        super().__init__(message, status.HTTP_403_FORBIDDEN, "EMAIL_NOT_VERIFIED")


_STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    422: "VALIDATION_ERROR",
    423: "ACCOUNT_LOCKED",
    429: "RATE_LIMITED",
    501: "NOT_IMPLEMENTED",
    503: "SERVICE_UNAVAILABLE",
}


# ── Helper: build the error envelope ─────────────────────────────────────────

def _error_envelope(request: Request, code: str, message: str, details: Any = None) -> dict:
    request_id = getattr(request.state, "request_id", None)
    body: dict = {
        "success": False,
        "error": {
            "code": code,
            "message": message,
        },
    }
    if request_id:
        body["error"]["request_id"] = request_id
    if details:
        body["error"]["details"] = details
    body["detail"] = message
    return body


# ── Register handlers on the FastAPI app ─────────────────────────────────────

def register_exception_handlers(app: FastAPI) -> None:
    """Call once during app startup to install the global handlers."""

    @app.exception_handler(AppException)
    async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
        logger.warning(
            "AppException [%s] %s — %s", exc.error_code, exc.status_code, exc.message
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_envelope(request, exc.error_code, exc.message, exc.details),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "ERROR" if exc.status_code < 500 else "INTERNAL_ERROR")
        message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_envelope(request, code, message),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = []
        for err in exc.errors():
            loc = " → ".join(str(part) for part in err.get("loc", []))
            message = str(err.get("msg", "")).removeprefix("Value error, ")
            errors.append({"field": loc, "message": message})
        logger.info("Validation error on %s: %s", request.url.path, errors)
        summary = errors[0]["message"] if errors else "Request validation failed"
        return JSONResponse(
            status_code=422,
            content=_error_envelope(request, "VALIDATION_ERROR", summary, errors),
        )

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled exception: %s", exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_error_envelope(request, "INTERNAL_ERROR", "An unexpected error occurred"),
        )
