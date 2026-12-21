class AppError(Exception):
    """Only class-level, public error descriptors may reach clients."""

    status_code = 500
    code = "internal_error"
    detail = "Internal server error"


class DatabaseUnavailable(AppError):
    status_code = 503
    code = "database_unavailable"
    detail = "Database unavailable"


class StorageUnavailable(AppError):
    status_code = 503
    code = "storage_unavailable"
    detail = "Document storage unavailable"
