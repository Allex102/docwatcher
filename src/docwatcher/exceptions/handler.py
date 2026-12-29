from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import JsonValue
from starlette.exceptions import HTTPException

from docwatcher.middleware.limits import RateLimited

from .auth import Unauthorized
from .base import AppError


def error_response(
    request: Request,
    status: int,
    code: str,
    detail: str | JsonValue,
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "code": code,
            "detail": detail,
            "request_id": getattr(request.state, "request_id", None),
        },
    )


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        request.state.error_type = type(exc.__cause__ or exc).__name__
        public = type(exc)
        response = error_response(request, public.status_code, public.code, public.detail)
        if isinstance(exc, Unauthorized):
            response.headers["WWW-Authenticate"] = "Bearer"
        if isinstance(exc, RateLimited):
            response.headers["Retry-After"] = str(exc.retry_after)
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        # Exception details and arbitrary headers can contain upstream credentials.
        request.state.error_type = type(exc).__name__
        try:
            detail = HTTPStatus(exc.status_code).phrase
        except ValueError:
            detail = "HTTP error"
        response = error_response(request, exc.status_code, "http_error", detail)
        for key, value in (exc.headers or {}).items():
            if key.lower() in {"allow", "www-authenticate", "retry-after"}:
                response.headers[key] = value
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(request, 422, "validation_error", "Invalid request")
