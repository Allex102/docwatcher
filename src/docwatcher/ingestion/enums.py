from enum import IntEnum, StrEnum


class RetryPolicy(IntEnum):
    MAX_ATTEMPTS = 3


class KafkaTopics(StrEnum):
    TOPIC = "document.uploaded"
    DLQ = "document.ingestion.dlq"


class ChunkVars(IntEnum):
    MAX_PDF_PAGES = 5000
    MAX_EXTRACTED_CHARS = 20 * 1024 * 1024
    MAX_CHUNK_CHARS = 32 * 1024 * 1024
    MAX_CHUNKS = 30_000
