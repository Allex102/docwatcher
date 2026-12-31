from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from docwatcher.documents.enums import VersionStatus


@dataclass(frozen=True)
class FileInfo:
    name: str
    size: int
    digest: str


@dataclass(frozen=True, slots=True)
class VersionData:
    document_id: UUID
    version: int
    filename: str
    size_bytes: int
    content_hash: str
    status: VersionStatus
    chunk_count: int
    error_code: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class DocumentSummary:
    id: UUID
    owner_id: UUID
    title: str
    created_at: datetime
    latest_version: VersionData | None


@dataclass(frozen=True, slots=True)
class DocumentDetails(DocumentSummary):
    versions: list[VersionData]
