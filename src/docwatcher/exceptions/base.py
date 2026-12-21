class AppError(Exception):
    """Only class-level, public error descriptors may reach clients."""

    status_code = 500
    code = "internal_error"
    detail = "Internal server error"


class ExtractionError(Exception):
    """The original cannot be converted into usable text."""


class DatabaseUnavailable(AppError):
    status_code = 503
    code = "database_unavailable"
    detail = "Database unavailable"


class StorageUnavailable(AppError):
    status_code = 503
    code = "storage_unavailable"
    detail = "Document storage unavailable"


class BucketNotFound(StorageUnavailable):
    """S3 reported that the configured bucket does not exist."""
