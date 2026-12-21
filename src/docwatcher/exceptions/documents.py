from docwatcher.exceptions.base import AppError


class InvalidFile(AppError):
    status_code = 422
    code = "invalid_file"
    detail = "Expected a non-empty PDF, DOCX or UTF-8 TXT file"


class FileTooLarge(AppError):
    status_code = 413
    code = "file_too_large"
    detail = "Maximum file size is 20 MiB"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"
    detail = "Access denied"


class DocumentNotFound(AppError):
    status_code = 404
    code = "document_not_found"
    detail = "Document not found"


class IngestionConflict(AppError):
    status_code = 409
    code = "ingestion_conflict"
    detail = "Version is not ready for reprocessing"
