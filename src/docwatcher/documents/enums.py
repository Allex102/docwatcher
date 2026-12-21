from enum import IntEnum, StrEnum


class ValidationSize(IntEnum):
    MAX_BYTES = 20 * 1024 * 1024
    MAX_BODY_SIZE = MAX_BYTES + 1024 * 1024


class VersionStatus(StrEnum):
    UPLOADED = "uploaded"
    PENDING = "pending"
    PROCESSING = "processing"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXED = "indexed"
    FAILED = "failed"
