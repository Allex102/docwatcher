from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import JsonValue
from starlette.exceptions import HTTPException


class AppError(Exception):
    status_code = 500
    code = "internal_error"
    detail = "Internal server error"


class DatabaseUnavailable(AppError):
    status_code = 503
    code = "database_unavailable"
    detail = "Database unavailable"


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
        return error_response(request, exc.status_code, exc.code, exc.detail)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        response = error_response(request, exc.status_code, "http_error", exc.detail)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return error_response(request, 422, "validation_error", "Invalid request")
