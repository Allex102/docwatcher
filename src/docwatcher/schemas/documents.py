from datetime import datetime
from typing import TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from docwatcher.documents.enums import VersionStatus


class Version(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    document_id: UUID
    version: int
    filename: str
    size_bytes: int
    content_hash: str
    status: VersionStatus
    chunk_count: int
    error_code: str | None
    created_at: datetime


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    owner_id: UUID
    title: str
    created_at: datetime
    latest_version: Version | None


class Details(Summary):
    versions: list[Version]


class ReindexResult(TypedDict):
    queued: int
