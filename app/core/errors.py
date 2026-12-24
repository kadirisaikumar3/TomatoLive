from uuid import uuid4

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, UUID4
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException


class ErrorDetail(BaseModel, extra="forbid"):
    code: str
    message: str
    details: dict[str, object]
    request_id: UUID4


class ErrorResponse(BaseModel, extra="forbid"):
    error: ErrorDetail


def error_response(description: str) -> dict:
    """Describe the existing error handler's JSON and correlation header."""
    return {
        "model": ErrorResponse,
        "description": description,
        "headers": {
            "X-Request-ID": {
                "description": "Matches error.request_id in the response body.",
                "required": True,
                "schema": {"type": "string", "format": "uuid4"},
            }
        },
    }


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


class RequestID:
    """Forward ASGI sends directly so streaming timeouts cover server backpressure."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        identifier = str(uuid4())
        scope.setdefault("state", {})["request_id"] = identifier

        async def with_id(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = identifier
            await send(message)

        await self.app(scope, receive, with_id)


def install_errors(app: FastAPI):
    app.add_middleware(RequestID)

    def error(request, status, code, message, details=None, headers=None):
        request_id = request.state.request_id
        return JSONResponse(
            {"error": {"code": code, "message": message,
                       "details": details or {}, "request_id": request_id}},
            status_code=status, headers={**(headers or {}), "X-Request-ID": request_id},
        )

    @app.exception_handler(APIError)
    async def domain_error(request, exc):
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
        return error(request, exc.status, exc.code, exc.message, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        # Never reflect submitted values, arbitrary JSON keys or validator context.
        issues = [{"type": e["type"], "source": str(e["loc"][0]) if e["loc"] else "body"}
                  for e in exc.errors()[:10]]
        return error(request, 422, "VALIDATION_ERROR", "Invalid request.", {"issues": issues})

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return error(request, exc.status_code, f"HTTP_{exc.status_code}",
                     "Request failed.", headers=exc.headers)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request, exc):
        return error(request, 503, "DATABASE_UNAVAILABLE", "Database unavailable")

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        return error(request, 500, "INTERNAL_ERROR", "Internal server error.")
