import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from traceback import extract_tb
from uuid import uuid4

from fastapi import Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from docwatcher.exceptions.base import AppError, error_response

logger = logging.getLogger("docwatcher.requests")


def configure_logging(level: str) -> None:
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())
    logger.propagate = False
    logger.setLevel(level)


async def log_request(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request_id = request.headers.get("X-Request-ID", "")
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", request_id):
        request_id = uuid4().hex
    request.state.request_id = request_id
    location = None
    start = perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001 - final HTTP error boundary
        # Keep raw exception text, SQL parameters and request data out of logs.
        frames = extract_tb(exc.__traceback__, limit=-1)

        if frames:
            frame = frames[0]
            location = f"{Path(frame.filename).name}:{frame.lineno}"

        location = f"{Path(frame.filename).name}:{frame.lineno}"
        request.state.error_type = type(exc).__name__
        response = error_response(request, 500, AppError.code, AppError.detail)

    response.headers["X-Request-ID"] = request_id
    settings = getattr(request.app.state, "settings", None)
    status = response.status_code

    if status >= 500:
        level = logging.ERROR
    elif request.url.path in {"/health", "/health/ready"} and status == 200:
        level = logging.DEBUG
    else:
        level = logging.INFO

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
                "route": getattr(request.scope.get("route"), "path", None),
                "status": status,
                "duration_ms": round((perf_counter() - start) * 1000, 3),
                "error_type": getattr(request.state, "error_type", None),
                "error_location": location,
            }
        ),
    )
    return response
