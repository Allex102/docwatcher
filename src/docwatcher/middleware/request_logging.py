import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from traceback import extract_tb
from uuid import uuid4

from fastapi import Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from docwatcher.exceptions.base import AppError
from docwatcher.exceptions.handler import error_response
from docwatcher.middleware.limits import RateLimited, client_address
from docwatcher.observability.metrics import observe_request

logger = logging.getLogger("docwatcher.requests")


@contextmanager
def configure_logging(level: str) -> Iterator[None]:
    previous_level, propagate = logger.level, logger.propagate
    handler = None
    if not logger.handlers:
        handler = logging.StreamHandler()
        logger.addHandler(handler)
    logger.propagate = False
    logger.setLevel(level)
    try:
        yield
    finally:
        logger.setLevel(previous_level)
        logger.propagate = propagate
        if handler is not None:
            logger.removeHandler(handler)
            handler.close()


async def log_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request_id = request.headers.get("X-Request-ID", "")
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", request_id):
        request_id = uuid4().hex
    request.state.request_id = request_id
    diagnostics: dict[str, object] = {}
    start = perf_counter()
    request.state.started_at = start
    try:
        limits = getattr(request.app.state, "limits", None)
        if limits and request.scope["path"].startswith("/api/v1/"):
            limits.check("api", client_address(request))
        response = await call_next(request)
    except RateLimited as limit:
        request.state.error_type = type(limit).__name__
        response = error_response(request, limit.status_code, limit.code, limit.detail)
        response.headers["Retry-After"] = str(limit.retry_after)
    except Exception as exc:  # noqa: BLE001 - final HTTP error boundary
        frames = extract_tb(exc.__traceback__, limit=-8)
        if frames:
            diagnostics["error_location"] = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}"
            diagnostics["stack"] = [
                f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}" for frame in frames
            ]
        if exc.__cause__ is not None:
            diagnostics["cause_type"] = type(exc.__cause__).__name__
        request.state.error_type = type(exc).__name__
        response = error_response(request, 500, AppError.code, AppError.detail)

    # Starlette лимитер может выбросить исключение за пределами хэндлера, перехватываем
    if response.status_code == 413 and response.headers.get("content-type", "").startswith(
        "text/plain"
    ):
        response = error_response(request, 413, "request_too_large", "Request body too large")

    response.headers["X-Request-ID"] = request_id
    if request.url.path.startswith("/api/v1/"):
        response.headers["Cache-Control"] = "private, no-store"
    status = response.status_code

    route = getattr(request.scope.get("route"), "path", None)
    observe_request(route, request.method, status, perf_counter() - start)
    if trace_id := getattr(request.state, "trace_id", None):
        response.headers["X-Trace-ID"] = trace_id
        diagnostics["trace_id"] = trace_id
    if status >= 500:
        level = logging.ERROR
    elif route in {"/health", "/health/ready"} and 200 <= status < 300:
        level = logging.DEBUG
    else:
        level = logging.INFO

    if not logger.isEnabledFor(level):
        return response

    settings = getattr(request.app.state, "settings", None)
    logger.log(
        level,
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "event": "http_request",
                "environment": settings.app_env if settings else None,
                "level": logging.getLevelName(level),
                "request_id": request_id,
                "method": request.method,
                "route": route,
                "status": status,
                "duration_ms": round((perf_counter() - start) * 1000, 3),
                "error_type": getattr(request.state, "error_type", None),
                **diagnostics,
            }
        ),
    )
    return response
