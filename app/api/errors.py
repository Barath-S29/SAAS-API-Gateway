"""
One error shape for every failure, as the contract requires:
{"error": {"code": ..., "message": ..., "details": [...]}}.

Messages are fixed strings. Nothing the client sent, and nothing about our
internals, is ever copied into an error body.
"""
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str, headers: dict[str, str] | None = None):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers


def _body(code: str, message: str, details: list[dict[str, str]] | None = None) -> dict:
    error: dict = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {"error": error}


# Pydantic's own messages can quote the submitted value (the email parser
# does), so each error type maps to fixed text instead.
_ISSUES = {
    "missing": "field required",
    "string_too_short": "too short",
    "string_too_long": "too long",
    "string_type": "must be a string",
    "json_invalid": "invalid JSON",
    "uuid_parsing": "must be a valid UUID",
    "float_parsing": "must be a number",
    "greater_than_equal": "out of range",
    "less_than_equal": "out of range",
    "finite_number": "must be a finite number",
    "literal_error": "not an allowed value",
}


async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(_body(exc.code, exc.message), status_code=exc.status_code, headers=exc.headers)


async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    details = [
        {
            # loc is ("body", "password"); drop the "body" part, and ignore
            # numeric positions (JSON syntax errors report a character offset).
            "field": ".".join(p for p in err["loc"][1:] if isinstance(p, str)) or "body",
            "issue": _ISSUES.get(err["type"], "invalid value"),
        }
        for err in exc.errors()
    ]
    return JSONResponse(_body("validation_error", "Request validation failed", details), status_code=422)


_HTTP_ERRORS = {
    404: ("not_found", "Resource not found"),
    405: ("method_not_allowed", "Method not allowed"),
}


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code, message = _HTTP_ERRORS.get(exc.status_code, ("http_error", "Request failed"))
    return JSONResponse(_body(code, message), status_code=exc.status_code, headers=exc.headers)


async def overloaded_handler(request: Request, exc: Exception) -> JSONResponse:
    """Registered for every 'too busy right now' failure (hash queue full, DB pool
    exhausted, row lock timeout). The cause is deliberately not revealed."""
    return JSONResponse(
        _body("service_unavailable", "Service temporarily unavailable, retry shortly"),
        status_code=503,
        headers={"Retry-After": "1"},
    )


async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(_body("internal_error", "Internal server error"), status_code=500)
