"""Response envelope, error envelope, request ids and helpers shared by every route.

Success: {"data": ...} or {"data": [...], "next_cursor": ...}
Error:   {"error": {"code", "message", "request_id", "retryable", "details"?}}
"""

from __future__ import annotations

import logging
import re
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("teraops")

STATUS_BY_CODE = {
    "UNAUTHENTICATED": 401,
    "TOTP_REQUIRED": 401,
    "STEP_UP_REQUIRED": 403,
    "FORBIDDEN": 403,
    "CSRF_FAILED": 403,
    "RESOURCE_NOT_FOUND": 404,
    "METHOD_NOT_ALLOWED": 405,
    "CONFLICT": 409,
    "PAYLOAD_TOO_LARGE": 413,
    "VALIDATION_ERROR": 422,
    "RATE_LIMITED": 429,
    "INTERNAL_ERROR": 500,
    "BAD_GATEWAY": 502,
    "SERVICE_UNAVAILABLE": 503,
}

DEFAULT_MESSAGES = {
    "UNAUTHENTICATED": "Missing or invalid credentials",
    "TOTP_REQUIRED": "A valid two-factor code is required",
    "STEP_UP_REQUIRED": "Confirm this action with your password and a two-factor code",
    "FORBIDDEN": "Not allowed",
    "CSRF_FAILED": "Missing or invalid CSRF token",
    "RESOURCE_NOT_FOUND": "Resource not found",
    "METHOD_NOT_ALLOWED": "Method not allowed",
    "CONFLICT": "Request conflicts with the current state",
    "PAYLOAD_TOO_LARGE": "Payload too large",
    "VALIDATION_ERROR": "Invalid request",
    "RATE_LIMITED": "Too many attempts, try again later",
    "INTERNAL_ERROR": "Internal error",
    "BAD_GATEWAY": "Upstream service error",
    "SERVICE_UNAVAILABLE": "Service temporarily unavailable",
}

RETRYABLE = {"RATE_LIMITED", "SERVICE_UNAVAILABLE", "INTERNAL_ERROR", "BAD_GATEWAY"}

# Human-readable text for detail issues raised by our own code (pydantic errors carry their own message).
ISSUE_MESSAGES = {
    "unknown_field": "Unknown field",
    "invalid": "Invalid value",
    "too_weak": "Password is too weak",
    "invalid_tag": "Tags may use lowercase letters, digits, '.', '_' and '-' (up to 32 characters)",
    "out_of_range": "Value is out of range",
    "too_long": "Value is too long",
    "not_integer": "Must be a whole number",
    "unknown_gpu": "Unknown GPU",
    "not_allowed": "Not allowed on this device",
    "unknown_action": "Unknown action",
    "unknown_metric": "Unknown metric",
    "unknown_range": "Unknown time range",
}


def _clean_message(msg: str) -> str:
    # Pydantic prefixes custom validator messages with "Value error, ".
    for prefix in ("Value error, ", "Assertion failed, "):
        if msg.startswith(prefix):
            msg = msg[len(prefix):]
    return msg[:200]


def validation_details(errors: list[dict[str, Any]], default_field: str = "(body)") -> list[dict[str, str]]:
    """Turn pydantic errors into [{"field", "issue", "message"}], the field as a dotted path."""
    details = []
    for e in errors[:20]:
        loc = [str(p) for p in e.get("loc", ()) if p not in ("body", "query", "path")]
        details.append({
            "field": ".".join(loc)[:200] or default_field,
            "issue": str(e.get("type", "invalid"))[:100],
            "message": _clean_message(str(e.get("msg") or "Invalid value")),
        })
    return details


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str | None = None,
        details: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.status = STATUS_BY_CODE[code]
        self.message = message or DEFAULT_MESSAGES[code]
        self.details = details
        self.headers = headers or {}


def ok(data: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"data": data})


def page(items: list[Any], next_cursor: str | None = None) -> dict[str, Any]:
    return {"data": items, "next_cursor": next_cursor}


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime | None) -> str | None:
    """ISO 8601 UTC with a Z suffix and second precision."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(10)}"


_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def request_id_of(request: Request) -> str:
    return getattr(request.state, "request_id", "req_unknown")


def _error_response(request: Request, err: ApiError) -> JSONResponse:
    body: dict[str, Any] = {
        "code": err.code,
        "message": err.message,
        "request_id": request_id_of(request),
        "retryable": err.code in RETRYABLE,
    }
    if err.details:
        details = []
        for d in err.details[:50]:
            d = dict(d)
            d.setdefault("message", ISSUE_MESSAGES.get(d.get("issue", ""), "Invalid value"))
            details.append(d)
        body["details"] = details
        # A single field error is more useful than the generic text.
        if err.code == "VALIDATION_ERROR" and err.message == DEFAULT_MESSAGES["VALIDATION_ERROR"] and len(details) == 1:
            body["message"] = f"{details[0]['field']}: {details[0]['message']}"
    headers = dict(err.headers)
    if err.code == "RATE_LIMITED":
        headers.setdefault("Retry-After", "60")
    return JSONResponse(status_code=err.status, content={"error": body}, headers=headers)


def install(app: FastAPI) -> None:
    """Attach request ids and the error envelope to every response, including framework errors."""

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        incoming = request.headers.get("x-request-id", "")
        if _REQUEST_ID.match(incoming):
            rid = incoming if incoming.startswith("req_") else f"req_{incoming.replace('-', '')[:32]}"
        else:
            rid = f"req_{uuid.uuid4().hex}"
        request.state.request_id = rid
        try:
            response = await call_next(request)
        except Exception:  # pragma: no cover - last resort; handlers below cover routes
            log.exception("unhandled error request_id=%s", rid)
            response = _error_response(request, ApiError("INTERNAL_ERROR"))
        response.headers["X-Request-ID"] = rid
        return response

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError):
        return _error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        return _error_response(request, ApiError("VALIDATION_ERROR", details=validation_details(exc.errors())))

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException):
        code = {404: "RESOURCE_NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "PAYLOAD_TOO_LARGE"}.get(
            exc.status_code, "VALIDATION_ERROR" if exc.status_code < 500 else "INTERNAL_ERROR"
        )
        return _error_response(request, ApiError(code))

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        log.exception("unhandled error request_id=%s", request_id_of(request))
        return _error_response(request, ApiError("INTERNAL_ERROR"))
