from .base import AppError


class Unauthorized(AppError):
    status_code = 401
    code = "http_error"
    detail = "Unauthorized"


class RefreshReplay(Unauthorized):
    code = "invalid_refresh"


class AuthUnavailable(AppError):
    status_code = 503
    code = "http_error"
    detail = "Service Unavailable"


class NotFound(AppError):
    status_code = 404
    code = "http_error"
    detail = "Not Found"


class Conflict(AppError):
    status_code = 409
    code = "http_error"
    detail = "Conflict"
